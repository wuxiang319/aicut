"""ffmpeg helpers for the commentary builder: probe, loudness, frame grabs."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import subprocess
from pathlib import Path

from ..ai.audio import find_ffmpeg
from ..config import Config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
log = logging.getLogger("aicut.media")


async def _reap(proc: asyncio.subprocess.Process) -> None:
    """Collect a killed process without waiting long: a wedged event loop once missed the exit
    notification and the whole task hung on a dead ffmpeg nobody reaped."""
    try:
        await asyncio.wait_for(proc.wait(), 10)
    except Exception:  # noqa: BLE001 - nothing left to do; the OS reaps it when we exit
        pass


async def _run(exe: str, args: list[str], env: dict[str, str], timeout: float = 900.0) -> tuple[int, str, str]:
    """Runs a subprocess and returns (returncode, stdout, stderr); a call that is still running after
    `timeout` seconds is killed and reported as a failure (rc 1, 'timeout') instead of hanging the task
    forever. 900 s by default: shot detection and loudness legitimately scan a whole film."""
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env,
                                                creationflags=NO_WINDOW)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await _reap(proc)
        log.warning("ffmpeg still running after %.0f s, killed: %s %s", timeout, exe,
                    " ".join(args[:8])[:160])
        return 1, "", "timeout"
    except asyncio.CancelledError:
        proc.kill()
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _ffprobe(cfg: Config) -> tuple[str, dict[str, str]]:
    exe, env = find_ffmpeg(cfg)
    probe = Path(exe).with_name("ffprobe" + Path(exe).suffix)
    return (str(probe) if probe.exists() else "ffprobe"), env


async def probe(cfg: Config, path: Path) -> dict:
    exe, env = _ffprobe(cfg)
    rc, out, err = await _run(exe, ["-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                    str(path)], env)
    if rc != 0:
        raise RuntimeError(f"无法读取视频信息：{err.strip()[-300:]}")
    data = json.loads(out)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {"duration": float(data.get("format", {}).get("duration") or 0),
            "width": int(video["width"]) if video else 0, "height": int(video["height"]) if video else 0,
            "has_audio": audio is not None}


async def loudness(cfg: Config, path: Path, start: float = 0.0, dur: float | None = None) -> float | None:
    """Integrated loudness (LUFS) of a file section, None for silence."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-nostats"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    if dur:
        args += ["-t", f"{dur:.3f}"]
    # older ffmpeg builds do not know framelog=quiet and then print a summary of zeros: that is a failure, not 0 LUFS
    for flt in ("ebur128=framelog=quiet", "ebur128"):
        rc, _, err = await _run(exe, args + ["-i", str(path), "-vn", "-af", flt, "-f", "null", "-"], env)
        if rc == 0:
            break
    else:
        return None
    m = re.findall(r"I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", err[err.rfind("Summary"):])
    if not m:
        return None
    value = float(m[-1])
    return None if value < -60 or value == 0.0 else value


async def peak_db(cfg: Config, path: Path, start: float = 0.0, dur: float | None = None) -> float | None:
    """Loudest sample (dBFS) of a file section, None when it cannot be measured."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-nostats"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    if dur:
        args += ["-t", f"{dur:.3f}"]
    rc, _, err = await _run(exe, args + ["-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"], env)
    m = re.findall(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", err)
    return float(m[-1]) if rc == 0 and m else None


async def _pipe(cfg: Config, args: list[str], timeout: float = 180.0) -> bytes | None:
    """Runs a subprocess and returns its stdout; killed and counted as a failure after `timeout`
    seconds (frame grabs take seconds - 180 s is failure, not slowness)."""
    exe, env = find_ffmpeg(cfg)
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, env=env,
                                                creationflags=NO_WINDOW)
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await _reap(proc)
        log.warning("ffmpeg still running after %.0f s, killed: %s %s", timeout, exe,
                    " ".join(args[:8])[:160])
        return None
    except asyncio.CancelledError:
        proc.kill()
        raise
    return data if proc.returncode == 0 and data else None


async def grid_jpeg(cfg: Config, path: Path, start: float, dur: float, step: float = 1.0, cols: int = 6,
                    width: int = 288, lift: float = 1.0) -> str | None:
    """Frames from start to start + dur, one every `step` seconds, tiled left to right and top to bottom into one JPEG
    data: URL (the order is the order in time)."""
    n = max(1, int(dur / step))
    rows = -(-n // cols)
    args = ["-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", str(path),
            "-vf", f"fps=1/{step:g},scale={width}:-2" + (f",eq=gamma={lift:g}" if lift != 1.0 else "")
            + f",tile={cols}x{rows}", "-frames:v", "1", "-q:v", "6",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    data = await _pipe(cfg, args)
    return "data:image/jpeg;base64," + base64.b64encode(data).decode() if data else None


async def gray_frame(cfg: Config, path: Path, at: float, width: int, height: int) -> bytes | None:
    """One frame as 8-bit luma, exactly width*height bytes (row-major)."""
    data = await _pipe(cfg, ["-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(path),
                             "-frames:v", "1", "-vf", f"scale={width}:{height}", "-pix_fmt", "gray",
                             "-f", "rawvideo", "-"])
    return data if data and len(data) == width * height else None


async def strip_jpeg(cfg: Config, path: Path, times: list[float], width: int = 256, lift: float = 1.0) -> str | None:
    """Frames at several times side by side (left to right) as one JPEG data: URL."""
    args = ["-hide_banner", "-loglevel", "error"]
    for t in times:
        args += ["-ss", f"{max(0.0, t):.3f}", "-i", str(path)]
    eq = f",eq=gamma={lift:g}" if lift != 1.0 else ""  # night scenes lit by one coloured lamp are nearly black
    chains = "".join(f"[{i}:v]scale={width}:-2,setsar=1{eq}[v{i}];" for i in range(len(times)))
    # hstack needs at least two inputs: a single frame (a window that is one long take) came back empty, and the
    # window was never described - which lost, among others, the moment a body was dragged into a car
    stack = ("".join(f"[v{i}]" for i in range(len(times))) + f"hstack=inputs={len(times)}") if len(times) > 1 \
        else "[v0]null"
    args += ["-filter_complex", chains + stack, "-frames:v", "1", "-q:v", "6",
             "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    data = await _pipe(cfg, args)
    return "data:image/jpeg;base64," + base64.b64encode(data).decode() if data else None


async def shot_cuts(cfg: Config, path: Path, threshold: float = 0.28, start: float = 0.0) -> list[float]:
    """Hard cuts (seconds of the first frame of each new shot), via ffmpeg scene scoring.
    With start > 0 only the rest of the file from there is scanned."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-nostats", "-threads", "0"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(path), "-an", "-sn",
             "-vf", f"scale=160:90,select='gt(scene\\,{threshold})',showinfo", "-f", "null", "-"]
    rc, _, err = await _run(exe, args, env)
    if rc != 0:
        raise RuntimeError(f"镜头切点检测失败：{err.strip()[-300:]}")
    return [float(m) + start for m in re.findall(r"pts_time:\s*([0-9.]+)", err)]


async def black_runs(cfg: Config, path: Path, start: float = 0.0, min_dur: float = 1.0) -> list[tuple[float, float]]:
    """Stretches of (almost) black picture of at least `min_dur` seconds, as (start, end) in seconds of the file, from
    `start` to the end of it. The end credits of a film or episode sit on black: where such a stretch begins is where the
    story stops, whatever a vision model says about the frames (it called credit cards 'story' in one run and 'credits' in
    the next). Cards of text on black count as black (98% of the picture is enough)."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-nostats", "-loglevel", "info"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(path), "-an", "-sn",
             "-vf", f"scale=160:90,blackdetect=d={min_dur:g}:pic_th=0.98:pix_th=0.10", "-f", "null", "-"]
    rc, _, err = await _run(exe, args, env)
    if rc != 0:
        raise RuntimeError(f"黑场检测失败：{err.strip()[-300:]}")
    return [(float(a) + start, float(b) + start)
            for a, b in re.findall(r"black_start:\s*([0-9.]+)\s+black_end:\s*([0-9.]+)", err)]


async def extract_wav(cfg: Config, path: Path, start: float, dur: float, out: Path, rate: int = 16000) -> bool:
    """Mono 16-bit PCM section of a file's audio."""
    exe, env = find_ffmpeg(cfg)
    rc, _, _ = await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, start):.3f}",
                                "-t", f"{dur:.3f}", "-i", str(path), "-vn", "-ac", "1", "-ar", str(rate),
                                "-c:a", "pcm_s16le", str(out)], env)
    return rc == 0 and out.exists()


async def frame_jpeg(cfg: Config, path: Path, at: float, width: int = 448) -> str | None:
    """Grabs one frame as a data: URL (JPEG)."""
    args = ["-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    data = await _pipe(cfg, args)
    return "data:image/jpeg;base64," + base64.b64encode(data).decode() if data else None
