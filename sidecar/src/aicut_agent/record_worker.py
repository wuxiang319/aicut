"""The recording process: ``python -m aicut_agent.record_worker <session folder>``.

Runs detached from the AI service and AICut (see recorder.py). Captures the microphone and the system
sound with WASAPI (PyAudioWPatch) into WAV parts and the screen with ffmpeg gdigrab, then builds the
deliverable and the per-source WAVs for the transcription.
"""

from __future__ import annotations

import array
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import wave
from pathlib import Path
from typing import Any

from . import recorder as R

NO_WINDOW = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
CHUNK = 1024


def read_peak(data: bytes) -> int:
    a = array.array("h")
    a.frombytes(data[: len(data) // 2 * 2])
    return max(map(abs, a)) if a else 0


class Part:
    def __init__(self, path: Path, rate: int, channels: int, device: str):
        self.path, self.rate, self.channels, self.device = path, rate, channels, device
        self.t0 = time.monotonic()
        self.frames = 0
        self.wf = wave.open(str(path), "wb")
        self.wf.setnchannels(channels)
        self.wf.setsampwidth(2)
        self.wf.setframerate(rate)

    def pad(self, frames: int) -> None:
        silence = b"\x00" * (self.channels * 2 * 4096)
        left = frames
        while left > 0:
            n = min(left, 4096)
            self.wf.writeframesraw(silence[: n * self.channels * 2])
            left -= n
        self.frames += frames

    def patch_header(self) -> None:
        try:  # keeps the file readable if the process dies (wave only writes the header on close)
            self.wf._patchheader()  # type: ignore[attr-defined]
            self.wf._file.flush()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self.wf.close()
        except Exception:  # noqa: BLE001
            pass


class AudioTrack:
    """One source (microphone or system sound): a list of WAV parts, a new one when the device changes."""

    def __init__(self, kind: str, pa_mod: Any, pa: Any, wanted: str | None, raw: Path):
        self.kind, self.pa_mod, self.pa, self.wanted, self.raw = kind, pa_mod, pa, wanted, raw
        self.parts: list[Part] = []
        self.stream: Any = None
        self.lock = threading.Lock()
        self.peak = 0
        self.last_data = 0.0
        self.error = ""
        self.heard = False

    # device lookup ----------------------------------------------------------------------------
    def _resolve(self) -> dict[str, Any]:
        pa, mod = self.pa, self.pa_mod
        if self.kind == "system":
            if self.wanted and self.wanted != "default":
                for d in pa.get_loopback_device_info_generator():
                    if d["name"] == self.wanted:
                        return d
            return pa.get_default_wasapi_loopback()
        wasapi = pa.get_host_api_info_by_type(mod.paWASAPI)
        if self.wanted and self.wanted != "default":
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d["hostApi"] == wasapi["index"] and d["maxInputChannels"] > 0 and d["name"] == self.wanted \
                        and not d.get("isLoopbackDevice"):
                    return d
        return pa.get_device_info_by_index(wasapi["defaultInputDevice"])

    def open(self, session_zero: float | None) -> None:
        dev = self._resolve()
        rate, ch = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
        if self.kind == "mic":
            ch = min(2, ch)
        part = Part(self.raw / f"{self.kind}-{len(self.parts) + 1}.wav", rate, ch, dev["name"])
        with self.lock:
            self.parts.append(part)
        try:
            self.stream = self.pa.open(format=self.pa_mod.paInt16, channels=ch, rate=rate, input=True,
                                       input_device_index=dev["index"], frames_per_buffer=CHUNK,
                                       stream_callback=self._callback)
        except Exception:
            with self.lock:
                self.parts.pop()
            part.close()
            raise
        part.t0 = time.monotonic()  # the first sample is captured from now on
        self.last_data = part.t0
        self.stream.start_stream()

    def _callback(self, data, frame_count, _time_info, _status):
        now = time.monotonic()
        with self.lock:
            if not self.parts or self.parts[-1].wf is None:
                return (None, self.pa_mod.paContinue)
            part = self.parts[-1]
            expected = int((now - part.t0) * part.rate)
            pad = R.silence_to_pad(expected, part.frames, frame_count, int(part.rate * 0.05))
            if pad:
                part.pad(pad)
            part.wf.writeframesraw(data)
            part.frames += frame_count
            self.peak = max(self.peak, read_peak(data))
            self.last_data = now
        return (None, self.pa_mod.paContinue)

    # called from the main loop -------------------------------------------------------------------
    def tick(self, now: float) -> None:
        """Keeps the file in step with the wall clock while no data arrives, refreshes WAV headers."""
        with self.lock:
            if not self.parts:
                return
            part = self.parts[-1]
            expected = int((now - part.t0) * part.rate)
            if expected - part.frames > part.rate * 0.5:
                part.pad(expected - part.frames - int(part.rate * 0.1))
            if now - self.last_data > 0.6:
                self.peak = 0

    def level_db(self) -> float:
        with self.lock:
            peak, self.peak = self.peak, 0
        db = R.peak_db(peak)
        if db > -80:
            self.heard = True
        return db

    def follow_default(self) -> None:
        """When the Windows default device changes (headset plugged in...), continue in a new part."""
        if self.wanted not in (None, "", "default") or not self.parts:
            return
        try:
            dev = self._resolve()
        except Exception:  # noqa: BLE001 - no device right now
            return
        if dev["name"] == self.parts[-1].device:
            return
        self.stop_stream()
        self.open(None)

    def stop_stream(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:  # noqa: BLE001
                pass
            self.stream = None

    def close(self) -> None:
        self.stop_stream()
        with self.lock:
            for p in self.parts:
                p.close()
                p.wf = None  # type: ignore[assignment]

    def patch_headers(self) -> None:
        with self.lock:
            for p in self.parts[-1:]:
                p.patch_header()


class Worker:
    def __init__(self, session: Path):
        self.session = session
        self.conf = json.loads((session / "config.json").read_text(encoding="utf-8"))
        self.raw = session / "raw"
        self.raw.mkdir(exist_ok=True)
        self.log_file = open(session / "worker.log", "a", encoding="utf-8", buffering=1)
        self.state = "starting"
        self.warnings: list[str] = []
        self.pauses: list[list[float]] = []  # [start, end|None] relative to the timeline zero
        self.paused_at: float | None = None
        self.zero = 0.0
        self.tracks: dict[str, AudioTrack] = {}
        self.vproc: subprocess.Popen | None = None
        self.video_started = threading.Event()
        self.video_t0 = 0.0
        self.video_secs = 0.0
        self.levels = {"mic": -90.0, "system": -90.0}
        self.outputs: dict[str, Any] = {}
        self.error = ""
        self.finalizing_step = ""
        self.env = dict(os.environ)
        self.env["PATH"] = self.conf.get("path") or self.env.get("PATH", "")
        self.env["__COMPAT_LAYER"] = "HIGHDPIAWARE"  # gdigrab: physical pixels, not the scaled desktop

    # logging / status ------------------------------------------------------------------------
    def log(self, msg: str) -> None:
        self.log_file.write(f"{time.strftime('%H:%M:%S')} {msg}\n")

    def elapsed(self) -> float:
        if not self.zero:
            return 0.0
        now = time.monotonic()
        paused = sum((p[1] if p[1] is not None else now - self.zero) - p[0] for p in self.pauses)
        return max(0.0, now - self.zero - paused)

    def write_status(self) -> None:
        st = {"state": self.state, "mode": self.conf["mode"], "title": self.conf["title"],
              "elapsed": round(self.elapsed(), 1), "levels": self.levels, "warnings": self.warnings,
              "folder": str(self.session), "pid": os.getpid(), "step": self.finalizing_step,
              "outputs": self.outputs, "error": self.error,
              "sources": {k: t.parts[-1].device for k, t in self.tracks.items() if t.parts}}
        tmp = self.session / "status.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        # Windows refuses to replace a file that a reader (the AICut bar polls it twice a second) has
        # open at that moment: retry; an intermediate status that cannot be written is just skipped.
        final = st["state"] in ("done", "error")
        for attempt in range(60 if final else 8):
            try:
                os.replace(tmp, self.session / "status.json")
                return
            except PermissionError:
                time.sleep(0.03)
        if final:
            raise PermissionError("status.json is locked")

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)
            self.log("WARN " + msg)

    # video -------------------------------------------------------------------------------------
    def video_args(self, encoder: str) -> list[str]:
        c = self.conf
        mon = c.get("monitor") or {}
        fps = int(c["fps"])
        args = [c["ffmpeg"], "-hide_banner", "-y", "-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1"]
        if mon:
            args += ["-offset_x", str(mon["x"]), "-offset_y", str(mon["y"]), "-video_size",
                     f"{mon['width']}x{mon['height']}"]
        args += ["-i", "desktop"]
        mw = int(c.get("max_width") or 0)
        vf = (f"scale=w=trunc(min({mw}\\,iw)/2)*2:h=-2" if mw else "scale=w=trunc(iw/2)*2:h=trunc(ih/2)*2")
        args += ["-vf", vf]
        if encoder == "nvenc":
            # "fast" is accepted by old and new ffmpeg builds ("p4" needs a newer one)
            args += ["-c:v", "h264_nvenc", "-preset", "fast", "-rc", "vbr", "-cq", "30", "-b:v", "0"]
        else:
            args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28"]
        args += ["-pix_fmt", "yuv420p", "-g", str(fps * 2), "-progress", "pipe:1", "-nostats",
                 str(self.raw / "screen.mkv")]
        return args

    def pick_encoder(self) -> str:
        """NVENC when this ffmpeg + GPU can use it (tried on a tiny test clip), else x264."""
        try:
            r = subprocess.run([self.conf["ffmpeg"], "-hide_banner", "-v", "error", "-f", "lavfi", "-i",
                                "color=c=black:s=320x240:d=0.2", "-c:v", "h264_nvenc", "-preset", "fast",
                                "-f", "null", "-"], capture_output=True, env=self.env, timeout=20,
                               creationflags=NO_WINDOW)
            return "nvenc" if r.returncode == 0 else "x264"
        except Exception:  # noqa: BLE001
            return "x264"

    def start_video(self) -> None:
        encoder = self.pick_encoder()
        self.video_started.clear()
        self.vproc = subprocess.Popen(self.video_args(encoder), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, env=self.env, creationflags=NO_WINDOW)
        threading.Thread(target=self._video_stderr, daemon=True).start()
        threading.Thread(target=self._video_stdout, daemon=True).start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.vproc.poll() is None and not self.video_started.is_set():
            time.sleep(0.02)
        if self.vproc.poll() is not None or not self.video_started.is_set():
            if self.vproc.poll() is None:
                self.vproc.kill()
            raise R.RecorderError("屏幕录制没有启动（ffmpeg 报错，详情见文件夹里的 worker.log）")
        self.log(f"video encoder: {encoder}")

    def _video_stderr(self) -> None:
        assert self.vproc and self.vproc.stderr
        for raw in self.vproc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            self.log("ffmpeg: " + line)
            if line.startswith("Input #0") and not self.video_started.is_set():
                self.video_t0 = time.monotonic()
                self.video_started.set()

    def _video_stdout(self) -> None:
        assert self.vproc and self.vproc.stdout
        for raw in self.vproc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    self.video_secs = int(line.split("=")[1]) / 1_000_000
                except ValueError:
                    pass

    def stop_video(self) -> None:
        if not self.vproc:
            return
        try:
            if self.vproc.poll() is None and self.vproc.stdin:
                self.vproc.stdin.write(b"q\n")
                self.vproc.stdin.flush()
            self.vproc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            self.vproc.kill()

    # main loop ---------------------------------------------------------------------------------
    def read_commands(self) -> list[str]:
        cmds = []
        for f in sorted(self.session.glob("cmd-*.txt")):
            try:
                cmds.append(f.read_text(encoding="utf-8").strip())
                f.unlink()
            except OSError:
                pass
        return cmds

    def record(self) -> None:
        c = self.conf
        screen = c["mode"] == "screen"
        pa_mod = None
        pa = None
        if c.get("mic") or c.get("system"):
            import pyaudiowpatch as pa_mod  # type: ignore[no-redef]

            pa = pa_mod.PyAudio()
        if screen:
            self.start_video()
            self.zero = self.video_t0
        for kind, wanted in (("mic", c.get("mic")), ("system", "default" if c.get("system") else None)):
            if not wanted:
                continue
            t = AudioTrack(kind, pa_mod, pa, wanted, self.raw)
            try:
                t.open(self.zero or None)
                self.tracks[kind] = t
            except Exception as e:  # noqa: BLE001
                self.warn(f"{'麦克风' if kind == 'mic' else '系统声音'}打不开：{str(e)[:150]}")
        if not self.tracks and not screen:
            raise R.RecorderError("麦克风和系统声音都打不开：" + "；".join(self.warnings))
        if not screen:
            self.zero = min(t.parts[0].t0 for t in self.tracks.values())
        self.state = "recording"
        t_start = time.monotonic()
        last_status = last_follow = last_patch = 0.0
        stop = False
        self.write_status()
        while not stop:
            now = time.monotonic()
            for cmd in self.read_commands():
                if cmd == "pause" and self.paused_at is None:
                    self.paused_at = now - self.zero
                    self.pauses.append([self.paused_at, None])
                    self.state = "paused"
                elif cmd == "resume" and self.paused_at is not None:
                    self.pauses[-1][1] = now - self.zero
                    self.paused_at = None
                    self.state = "recording"
                elif cmd == "stop":
                    stop = True
            for t in self.tracks.values():
                t.tick(now)
            if now - last_status >= 0.4:
                for k in ("mic", "system"):
                    self.levels[k] = self.tracks[k].level_db() if k in self.tracks else -90.0
                if "mic" in self.tracks and not self.tracks["mic"].heard and now - t_start > 10:
                    self.warn("麦克风 10 秒内一点声音都没有：检查是否静音，或 Windows 设置 > 隐私 > 麦克风 里允许桌面应用使用")
                self.write_status()
                last_status = now
            if now - last_follow >= 2.0:
                for t in self.tracks.values():
                    try:
                        t.follow_default()
                    except Exception as e:  # noqa: BLE001
                        self.warn(f"切换音频设备失败：{str(e)[:100]}")
                last_follow = now
            if now - last_patch >= 5.0:
                for t in self.tracks.values():
                    t.patch_headers()
                last_patch = now
                free = shutil.disk_usage(self.session).free
                if free < R.LOW_DISK_BYTES:
                    self.warn("磁盘空间不足，已自动停止录制")
                    stop = True
                if (now - self.zero) / 3600 >= float(c.get("max_hours") or R.MAX_HOURS):
                    self.warn(f"已录满 {c.get('max_hours')} 小时，自动停止")
                    stop = True
            if screen and self.vproc and self.vproc.poll() is not None:
                self.warn("屏幕录制进程意外退出，之后只录声音")
                screen = False
            time.sleep(0.05)
        t_stop = time.monotonic()
        if self.paused_at is not None:
            self.pauses[-1][1] = t_stop - self.zero
        self.state = "finalizing"
        self.finalizing_step = "停止采集"
        self.write_status()
        for t in self.tracks.values():
            t.close()
        if pa is not None:
            pa.terminate()
        if self.vproc:
            self.stop_video()
        self.finalize(t_stop - self.zero)

    # finalize ----------------------------------------------------------------------------------
    def run_ffmpeg(self, args: list[str], label: str) -> None:
        self.log("ffmpeg " + label + ": " + " ".join(args[:8]) + " ...")
        r = subprocess.run([self.conf["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", *args],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=self.env,
                           creationflags=NO_WINDOW)
        if r.returncode != 0:
            raise R.RecorderError(f"{label}失败：{r.stderr.strip()[-400:]}")

    def probe_duration(self, path: Path) -> float:
        ffprobe = Path(self.conf["ffmpeg"]).with_name("ffprobe" + Path(self.conf["ffmpeg"]).suffix)
        r = subprocess.run([str(ffprobe) if ffprobe.exists() else "ffprobe", "-v", "error", "-show_entries",
                            "format=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                           env=self.env, creationflags=NO_WINDOW)
        try:
            return float(r.stdout.strip())
        except ValueError:
            return 0.0

    def finalize(self, wall_total: float) -> None:
        c = self.conf
        screen_file = self.raw / "screen.mkv"
        has_video = c["mode"] == "screen" and screen_file.exists() and screen_file.stat().st_size > 1000
        total = self.probe_duration(screen_file) if has_video else wall_total
        total = total or wall_total
        pauses = R.clean_pauses([(a, b if b is not None else total) for a, b in self.pauses], total)
        kept = R.kept_duration(total, pauses)
        title = R.slug(c["title"]) or "录制"
        track_parts: dict[str, list[dict[str, Any]]] = {}
        inputs: list[str] = []
        n_in = 1 if has_video else 0
        for kind, t in self.tracks.items():
            parts = []
            for p in t.parts:
                if p.frames < p.rate * 0.2:
                    continue
                parts.append({"path": p.path, "offset": p.t0 - self.zero})
            track_parts[kind] = parts
        out: dict[str, Any] = {"folder": str(self.session), "duration": round(kept, 1), "pauses": pauses}

        # 1. one 16 kHz mono WAV per source for the transcription (same timeline as the deliverable)
        tracks_out = {}
        for kind, parts in track_parts.items():
            if not parts:
                continue
            self.finalizing_step = "整理转写用的音频"
            self.write_status()
            ins: list[str] = []
            for p in parts:
                ins += ["-i", str(p["path"])]
            graph, label = R.audio_graph([[{"index": i, "offset": p["offset"]} for i, p in enumerate(parts)]], total,
                                         pauses, 0, 16000, "mono", tag=kind[0])
            dst = self.session / f"{kind}_16k.wav"
            self.run_ffmpeg([*ins, "-filter_complex", graph, "-map", label, "-ar", "16000", "-ac", "1",
                             "-c:a", "pcm_s16le", str(dst)], f"{kind} 音频")
            tracks_out[kind] = dst.name
        out["tracks"] = tracks_out

        # 2. the deliverable
        self.finalizing_step = "合成成片" if has_video else "合成录音"
        self.write_status()
        ins = []
        if has_video:
            ins += ["-i", str(screen_file)]
        index = 0
        mix_tracks = []
        for kind, parts in track_parts.items():
            if not parts:
                continue
            lst = []
            for p in parts:
                ins += ["-i", str(p["path"])]
                lst.append({"index": index, "offset": p["offset"]})
                index += 1
            mix_tracks.append(lst)
        if not mix_tracks and not has_video:
            raise R.RecorderError("没有录到任何声音")
        fmt = c.get("audio_format") or "m4a"
        graph = ""
        label = ""
        if mix_tracks:
            graph, label = R.audio_graph(mix_tracks, total, pauses, n_in, 48000, "stereo", tag="m")
        if has_video:
            final = self.session / f"{title}.mp4"
            if pauses:
                v = f"[0:v]select='{R.cut_expr(pauses)}',setpts=N/FRAME_RATE/TB[vout]"
                graph = (graph + ";" if graph else "") + v
                maps = ["-map", "[vout]"]
            else:
                maps = ["-map", "0:v"]
            acodec = ["-map", label, "-c:a", "aac", "-b:a", "160k"] if label else []
            encoders = ([["-c:v", "h264_nvenc", "-preset", "fast", "-rc", "vbr", "-cq", "26", "-b:v", "0",
                          "-pix_fmt", "yuv420p"],
                         ["-c:v", "libx264", "-preset", "fast", "-crf", "24", "-pix_fmt", "yuv420p"]]
                        if pauses else [["-c:v", "copy"]])
            for n, vcodec in enumerate(encoders):
                args = [*ins, *(["-filter_complex", graph] if graph else []), *maps, *vcodec, *acodec,
                        "-movflags", "+faststart", str(final)]
                try:
                    self.run_ffmpeg(args, "合成视频")
                    break
                except R.RecorderError:
                    if n == len(encoders) - 1:
                        raise
        else:
            final = self.session / f"{title}.{fmt}"
            codec = {"m4a": ["-c:a", "aac", "-b:a", "128k"], "mp3": ["-c:a", "libmp3lame", "-q:a", "4"],
                     "wav": ["-c:a", "pcm_s16le"]}.get(fmt, ["-c:a", "aac", "-b:a", "128k"])
            self.run_ffmpeg([*ins, "-filter_complex", graph, "-map", label, *codec, str(final)], "合成录音")
        out["media"] = str(final)
        out["media_name"] = final.name
        (self.session / "meta.json").write_text(json.dumps({**out, "mode": c["mode"], "title": c["title"],
                                                           "started": self.session.name[:15],
                                                           "sources": {k: t.parts[-1].device for k, t in self.tracks.items() if t.parts},
                                                           "warnings": self.warnings}, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
        shutil.rmtree(self.raw, ignore_errors=True)
        self.outputs = out
        self.state = "done"
        self.finalizing_step = ""
        self.write_status()

    def run(self) -> None:
        try:
            self.record()
        except Exception as e:  # noqa: BLE001
            self.log(traceback.format_exc())
            self.error = str(e) or type(e).__name__
            self.state = "error"
            self.outputs = {"folder": str(self.session)}
            for t in self.tracks.values():
                t.close()
            if self.vproc and self.vproc.poll() is None:
                self.stop_video()
            self.write_status()


def main() -> None:
    session = Path(sys.argv[1])
    Worker(session).run()


if __name__ == "__main__":
    main()
