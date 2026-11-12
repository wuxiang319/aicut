"""Local voice conversion of the TTS lines (Seed-VC), in the background.

AI 设置 > 配音 > 配音后用本地声纹换声. Azure / Edge speak the line; this module turns the voice into the user's own, from a
reference recording, keeping the length of every line (so the timeline laid out from the original lines stays valid).

How it fits the pipelines (commentary/pipeline.py, commentary/theme.py, commentary/revoice.py):

* every line is `submit()`ted as soon as its TTS file exists; a worker process in the voicevc environment (ai/vc_worker.py)
  converts them one at a time while the pipeline goes on with the visual review and the read-back, which use the ORIGINAL
  files (what Azure said is what the read-back must check);
* `pause()` before something else needs the GPU (the Whisper read-back: two jobs on this laptop GPU together were up to
  8 times slower than one after the other), `resume()` after;
* `drain()` before the timeline is built, then `converted(src)` gives the file to put on the timeline (None = the line
  keeps its original voice: the conversion failed, nothing is lost);
* the results are cached next to the TTS files by (line, reference file, steps, pitch limit): a second run converts nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from ..config import Config

log = logging.getLogger("aicut.voiceconv")

WORKER = Path(__file__).with_name("vc_worker.py")
TAG = "@@VC "
AUDIO = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac"}
REQUEST_TIMEOUT = 900.0   # s for one line (the model load of the first one included); beyond that the worker is stuck
IDLE_EXIT = 1500          # s; the worker leaves by itself when nobody asks (a cancelled task cannot clean up)
BATCH_SEC = 16.0          # s of audio that are converted together at most (4 lines of 4 s)


def enabled(cfg: Config) -> bool:
    return bool(cfg.get("tts", "voice_convert"))


class Forced:
    """The settings with the voice conversion switched ON and some of its values replaced (for a request that asks for it
    explicitly: the MCP tool change_commentary_voice works whatever the switch in AI 设置 says)."""

    def __init__(self, base: Config, **values: Any):
        self.base = base
        self.values = {("tts", "voice_convert"): True}
        self.values.update({("tts", k): v for k, v in values.items() if v not in (None, "")})

    def get(self, section: str, key: str) -> Any:
        if (section, key) in self.values:
            return self.values[(section, key)]
        return self.base.get(section, key)


def reference_file(cfg: Config) -> Path | None:
    """The reference recording of the settings (a folder = its first audio file), None when there is none."""
    raw = str(cfg.get("tts", "vc_reference") or "").strip().strip('"')
    if not raw:
        return None
    p = Path(os.path.expandvars(raw))
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.suffix.lower() in AUDIO)
        return files[0] if files else None
    return p if p.is_file() else None


def _decoded_reference(cfg: Config, ref: Path, folder: Path) -> Path:
    """The reference as a mono 44.1 kHz WAV next to the converted lines. A WAV is used as it is; anything else (m4a / mp3 /
    mp4 audio from a phone or the recorder) is decoded with ffmpeg once - the worker's own fallback depends on the PATH of
    the voicevc environment."""
    if ref.suffix.lower() == ".wav":
        return ref
    from .audio import find_ffmpeg

    out = folder / "reference.wav"
    if out.exists() and out.stat().st_mtime >= ref.stat().st_mtime and out.stat().st_size > 0:
        return out
    exe, env = find_ffmpeg(cfg)
    tmp = out.with_suffix(".part.wav")
    p = subprocess.run([exe, "-y", "-v", "error", "-i", str(ref), "-vn", "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
                        str(tmp)], capture_output=True, env=env, timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode != 0 or not tmp.exists():
        raise RuntimeError("ffmpeg 解码失败：" + p.stderr.decode("utf-8", "replace")[-200:].strip())
    tmp.replace(out)
    return out


def _number(cfg: Config, key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(cfg.get("tts", key))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


class VoiceConverter:
    def __init__(self, cfg: Config, folder: Path, ref: Path, steps: int, max_shift: float, ref_sec: float = 8.0):
        from ..muse import voice as muse_voice

        self.cfg, self.dir, self.ref, self.steps, self.max_shift = cfg, folder, ref, steps, max_shift
        self.ref_sec = ref_sec
        self.ref_wav = ref      # what the worker reads: the reference as a WAV (see _decoded_reference)
        self._python, self._seed_vc = muse_voice.python(cfg), muse_voice.seed_vc_dir()
        st = ref.stat()
        self.sig = hashlib.sha1(f"{ref.resolve()}|{st.st_size}|{st.st_mtime_ns}|{steps}|{max_shift}|{ref_sec}|fp32|f0|2"
                                .encode("utf-8")).hexdigest()[:10]
        self._carry: list[tuple[Path, Path, asyncio.Future]] = []   # a line that did not fit the batch: first of the next
        self._jobs: dict[str, asyncio.Future] = {}
        self._queue: asyncio.Queue = asyncio.Queue()
        self._gate = asyncio.Event()
        self._gate.set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._pumper: asyncio.Task | None = None
        self._wait: tuple[int, asyncio.Future] | None = None
        self._next_id = 0
        self._dead = ""
        self.stats_: dict[str, Any] = {"converted": 0, "cached": 0, "failed": 0, "busy_sec": 0.0, "errors": []}

    # -- creation ------------------------------------------------------------------------------------------------

    @classmethod
    def create(cls, cfg: Config, work: Path) -> tuple["VoiceConverter | None", str]:
        """(converter, "") when the setting is on and everything is there; (None, "") when it is off; (None, why) when it is
        on but cannot run (the job then goes on with the original voice and says so)."""
        if not enabled(cfg):
            return None, ""
        from ..muse import voice as muse_voice

        ref = reference_file(cfg)
        if ref is None:
            return None, "换声已开启，但没有找到声纹录音（AI 设置 > 配音 > 声纹录音），这次用原配音"
        ok, why = muse_voice.available(cfg)
        if not ok:
            return None, f"换声已开启，但 {why}，这次用原配音"
        folder = work / "tts_vc"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            ref_wav = _decoded_reference(cfg, ref, folder)
        except (RuntimeError, OSError) as e:
            return None, f"换声已开启，但声纹录音读不了（{ref.name}）：{e}，这次用原配音"
        steps = int(_number(cfg, "vc_steps", 10, 4, 50))
        shift = _number(cfg, "vc_max_shift", 4.0, 0.0, 24.0)
        ref_sec = _number(cfg, "vc_ref_sec", 8.0, 3.0, 25.0)
        vc = cls(cfg, folder, ref, steps, shift, ref_sec)
        vc.ref_wav = ref_wav
        return vc, ""

    # -- the worker process -------------------------------------------------------------------------------------

    def _dst(self, src: Path) -> Path:
        return self.dir / f"{src.stem}.{self.sig}.wav"

    async def _start(self) -> bool:
        if self._proc is not None and self._proc.returncode is None:
            return True
        if self._dead:
            return False
        env = dict(os.environ)
        env.update(SEED_VC_DIR=str(self._seed_vc), PYTHONIOENCODING="utf-8")
        logf = open(self.dir / "worker.log", "ab")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(self._python), "-X", "utf8", str(WORKER), "--ref", str(self.ref_wav), "--ref-sec", str(self.ref_sec),
                "--steps", str(self.steps), "--max-shift", str(self.max_shift), "--idle-exit", str(IDLE_EXIT),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=logf, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self._fail_all(f"换声进程启动失败：{e}")
            return False
        finally:
            logf.close()
        self._reader = asyncio.create_task(self._read(self._proc))
        return True

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line.startswith(TAG):
                    continue
                parts = line[len(TAG):].split(" ", 2)
                kind = parts[0]
                if kind == "FATAL":
                    self._fail_all("换声进程加载失败：" + (parts[1] + (" " + parts[2] if len(parts) > 2 else ""))[:300])
                elif kind == "DONE" and len(parts) >= 3 and self._wait and str(self._wait[0]) == parts[1]:
                    fut = self._wait[1]
                    if not fut.done():
                        try:
                            fut.set_result(json.loads(parts[2]))
                        except ValueError:
                            fut.set_result({"ok": [], "err": ["unreadable answer of the worker"], "sec": 0})
        finally:
            await proc.wait()
            # exit code 0 = it left because nobody asked for a long time: the next line starts a new one
            if not self._dead and not self._closing and proc.returncode != 0:
                self._fail_all(f"换声进程意外退出（代码 {proc.returncode}），详见 {self.dir / 'worker.log'}")

    _closing = False

    def _fail_all(self, why: str) -> None:
        """The worker is gone: every line that is waiting keeps its original voice."""
        if not self._dead:
            self._dead = why
            self.stats_["errors"].append(why)
        if self._wait and not self._wait[1].done():
            self._wait[1].set_result({"ok": [], "err": [why], "sec": 0})
        for fut in self._jobs.values():
            if not fut.done():
                fut.set_result(None)

    async def _next_batch(self) -> list[tuple[Path, Path, asyncio.Future]] | None:
        """The next lines to convert together (None = the end). Lines are put together while they are waiting anyway: the
        reference is read once per go, which makes a batch of 4 lines about 1.5 times cheaper per second of audio than 4 single
        goes. Never more than BATCH_SEC of audio (a longer go is split by Seed-VC itself and loses the advantage)."""
        first = self._carry.pop(0) if self._carry else await self._queue.get()
        while first is not None and first[2].done():
            first = self._carry.pop(0) if self._carry else await self._queue.get()
        if first is None:
            return None
        await self._gate.wait()
        batch = [first]
        total = self._seconds(first[0])
        while total < BATCH_SEC:
            try:
                nxt = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if nxt is None:
                self._queue.put_nowait(None)
                break
            if nxt[2].done():
                continue
            d = self._seconds(nxt[0])
            if total + d > BATCH_SEC * 1.25:
                self._carry.append(nxt)
                break
            batch.append(nxt)
            total += d
        return [b for b in batch if not b[2].done()]

    @staticmethod
    def _seconds(path: Path) -> float:
        from .audio import wav_duration

        try:
            return float(wav_duration(path))
        except Exception:  # noqa: BLE001
            return 4.0

    async def _pump(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            batch = await self._next_batch()
            if batch is None:
                return
            if not batch:
                continue
            self._idle.clear()      # from here on (the model load included) the GPU is ours: pause() waits for it
            t = time.time()
            ans: dict[str, Any] = {"ok": [], "err": [self._dead or "换声进程没有启动"], "sec": 0}
            try:
                if not self._dead and await self._start():
                    self._next_id += 1
                    rid = self._next_id
                    resp: asyncio.Future = loop.create_future()
                    self._wait = (rid, resp)
                    assert self._proc is not None and self._proc.stdin is not None
                    req = {"id": rid, "items": [{"src": str(s), "dst": str(d)} for s, d, _f in batch]}
                    self._proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                    await self._proc.stdin.drain()
                    ans = await asyncio.wait_for(resp, REQUEST_TIMEOUT)
            except asyncio.TimeoutError:
                ans = {"ok": [], "err": ["换声超时"], "sec": 0}
                self._fail_all("换声超时，进程已停止")
                if self._proc and self._proc.returncode is None:
                    self._proc.kill()
            except (OSError, AssertionError) as e:
                ans = {"ok": [], "err": [str(e)], "sec": 0}
                self._fail_all(f"换声进程不可用：{e}")
            finally:
                self._wait = None
                self._idle.set()
            oks, errs = list(ans.get("ok") or []), list(ans.get("err") or [])
            for k, (src, dst, fut) in enumerate(batch):
                if k < len(oks) and oks[k] and dst.exists():
                    self.stats_["converted"] += 1
                    if not fut.done():
                        fut.set_result(dst)
                else:
                    info = errs[k] if k < len(errs) else (errs[0] if errs else "")
                    self.stats_["failed"] += 1
                    if len(self.stats_["errors"]) < 5 and info:
                        self.stats_["errors"].append(f"{src.name}: {info}"[:300])
                    log.warning("voice conversion of %s failed: %s", src.name, info)
                    if not fut.done():
                        fut.set_result(None)
            self.stats_["busy_sec"] += time.time() - t
            self.stats_["batches"] = self.stats_.get("batches", 0) + 1
    # -- the pipeline's side ------------------------------------------------------------------------------------

    def submit(self, src: Path) -> asyncio.Future:
        """Queues a TTS file; the future gives the converted file or None (keep the original). The same file twice is one job."""
        key = str(src)
        fut = self._jobs.get(key)
        if fut is not None and not fut.cancelled():
            return fut
        fut = asyncio.get_running_loop().create_future()
        self._jobs[key] = fut
        dst = self._dst(src)
        if dst.exists() and dst.stat().st_size > 0:
            self.stats_["cached"] += 1
            fut.set_result(dst)
            return fut
        if self._dead:
            fut.set_result(None)
            return fut
        if self._pumper is None:
            self._pumper = asyncio.create_task(self._pump())
        self._queue.put_nowait((src, dst, fut))
        return fut

    def discard(self, src: Path) -> None:
        """The line was written again: its old file is not needed (dropped from the queue when it has not started)."""
        fut = self._jobs.pop(str(src), None)
        if fut is not None and not fut.done():
            fut.cancel()

    def converted(self, src: Path) -> Path | None:
        fut = self._jobs.get(str(src))
        if fut is None or not fut.done() or fut.cancelled():
            return None
        return fut.result()

    async def convert(self, src: Path) -> Path | None:
        return await self.submit(src)

    async def pause(self) -> None:
        """No new line is started; waits for the one being converted. Call before another job needs the GPU."""
        self._gate.clear()
        await self._idle.wait()

    def resume(self) -> None:
        self._gate.set()

    def pending(self) -> int:
        return sum(1 for f in self._jobs.values() if not f.done())

    async def drain(self, progress: Callable[[int, int], None] | None = None) -> None:
        """Waits until every submitted line is converted (or failed)."""
        self.resume()
        total = len(self._jobs)
        while True:
            waiting = [f for f in self._jobs.values() if not f.done()]
            if not waiting:
                return
            if progress:
                progress(total - len(waiting), total)
            await asyncio.wait(waiting, timeout=2.0, return_when=asyncio.FIRST_COMPLETED)

    async def close(self) -> None:
        self._closing = True
        if self._pumper is not None:
            self._queue.put_nowait(None)
        proc = self._proc
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 15)
            except (asyncio.TimeoutError, OSError):
                proc.kill()
        for t in (self._reader, self._pumper):
            if t is not None and not t.done():
                t.cancel()

    def stats(self) -> dict[str, Any]:
        s = dict(self.stats_)
        s.update(enabled=True, reference=str(self.ref), steps=self.steps, max_shift=self.max_shift,
                 lines=len(self._jobs), busy_sec=round(s["busy_sec"], 1))
        if self._dead:
            s["stopped"] = self._dead
        return s
