"""Video model (Nemotron 3.5 Super VL) for the pictures the still-frame readings get wrong.

Off by default (setting 一键解说 > 用视频模型看画面, or the parameter video_model). With it off nothing in this module
runs and the flow is exactly the old one: stills (a strip of frames per window) read by the vision model. With it on:

* wordless sequences of 45 s and more (a fight, a hanging, a chase) are read as one continuous clip instead of one
  frame per second (visuals.read_sequences);
* the windows marked "sudden" outside such sequences get a second look at the clip, merged with the first description
  (visuals.second_look);
* the chain of events looks at the clip between two events that do not follow from each other (story.bridge_gaps);
* a line that claims a death or a blow is checked against the clip (pipeline, state mutation check).

What was measured on the first film (see the tests that motivated this): only continuous video is better than the
old frames; the same model reading stills was worse. A clip is cut at 360p, 2 fps, no sound: the endpoint resamples
every clip to a fixed number of frames whatever its fps and size, so more costs time and gains nothing. The clip has the
film's clock burned into its corner because the model reads times from the picture far better than it estimates them,
but its times are still approximate (about +-10 s): they are only used to tell which window an event belongs to, never to
place a line. The model cannot hear, and its thinking cannot be switched off through the gateway, so a call takes 10-25 s:
calls run in parallel, and any failure falls back to the old reading of that item (three failures in a row switch the
video model off for the rest of the run)."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from ..ai.audio import find_ffmpeg
from ..config import Config
from .media import _run

log = logging.getLogger("aicut.commentary.video")

CLIP_MAX = 105.0        # s: the video model takes 2 minutes at most
CLIP_HEIGHT = 360
CLIP_FPS = 2
MIN_CLIP_BYTES = 2000   # a clip with frames in it is never this small (an empty mp4 is 262 bytes)
FAIL_LIMIT = 3          # consecutive failed calls after which the video model is not used any more in this run
FONTS = (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\msyh.ttc",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Helvetica.ttc",
         "/Library/Fonts/Arial.ttf")


class VideoError(RuntimeError):
    pass


def clock(t: float) -> str:
    """The film's clock as it is burned into the clip: hh:mm:ss."""
    t = max(0.0, float(t))
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"


def enabled(cfg: Config, param: Any = None) -> bool:
    """The parameter of the run wins; None = the setting."""
    if param is not None:
        return bool(param)
    try:
        return bool(cfg.get("commentary", "video_model"))
    except (KeyError, StopIteration):
        return False


def _font() -> str | None:
    return next((f for f in FONTS if os.path.isfile(f)), None)


def _clock_filter(start: float) -> str:
    font = _font()
    if not font:
        return ""
    ff = font.replace("\\", "/").replace(":", "\\:")
    return (f",drawtext=fontfile='{ff}':text='%{{pts\\:hms\\:{start:.2f}}}':x=8:y=8:fontsize=26:"
            "fontcolor=white:box=1:boxcolor=black@0.7")


async def clip(cfg: Config, src: Path, start: float, dur: float) -> str:
    """[start, start + dur] of the film as a small mp4 data: URL (360p, 2 fps, no sound, the film's clock in the corner)."""
    dur = min(max(1.0, dur), CLIP_MAX)
    start = max(0.0, start)
    exe, env = find_ffmpeg(cfg)
    fd, name = tempfile.mkstemp(suffix=".mp4", prefix="aicut_clip_")
    os.close(fd)
    tmp = Path(name)
    try:
        vf = f"scale=-2:{CLIP_HEIGHT},fps={CLIP_FPS}" + _clock_filter(start)
        args = ["-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
                "-an", "-sn", "-vf", vf, "-c:v", "libx264", "-crf", "30", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                str(tmp)]
        rc, _, err = await _run(exe, args, env)
        if rc != 0 and "drawtext" in vf:  # no usable drawtext in this ffmpeg: the clip without the clock
            args[args.index("-vf") + 1] = f"scale=-2:{CLIP_HEIGHT},fps={CLIP_FPS}"
            rc, _, err = await _run(exe, args, env)
        data = tmp.read_bytes() if rc == 0 and tmp.exists() else b""
        if len(data) < MIN_CLIP_BYTES:  # ffmpeg exits 0 with an empty mp4 when the start is past the end of the file
            raise VideoError(f"剪不出视频片段（{len(data)} 字节）：{err.strip()[-200:]}")
        return "data:video/mp4;base64," + base64.b64encode(data).decode()
    finally:
        tmp.unlink(missing_ok=True)


class Seer:
    """The video model for one run: cuts the clips, asks, counts, and gives up after FAIL_LIMIT failures in a row."""

    def __init__(self, cfg: Config, writer, src: Path):
        self.cfg, self.writer, self.src = cfg, writer, src
        try:
            n = int(cfg.get("commentary", "video_concurrency") or 6)
        except (KeyError, StopIteration, ValueError, TypeError):
            n = 6
        self.sem = asyncio.Semaphore(max(1, min(16, n)))
        self.model = getattr(writer, "video_model", "")
        self.calls = self.failed = self.used = 0
        self.fallbacks: dict[str, int] = {}
        self._streak = 0
        self.disabled = False
        self.last_error = ""

    @property
    def usable(self) -> bool:
        return not self.disabled

    async def run(self, kind: str, start: float, dur: float, ask):
        """ask(clip_url) -> result. Runs under the concurrency limit. A failure raises (the caller falls back to the old
        reading, and says so with fell_back())."""
        async with self.sem:
            if self.disabled:
                raise VideoError("视频模型已关闭（连续失败）")
            self.calls += 1
            try:
                url = await clip(self.cfg, self.src, start, dur)
                res = await ask(url)
            except Exception as e:  # noqa: BLE001
                self.failed += 1
                self._streak += 1
                self.last_error = str(e)[:200]
                log.warning("video model (%s %.0f-%.0f): %s", kind, start, start + dur, e)
                if self._streak >= FAIL_LIMIT:
                    self.disabled = True
                    log.warning("video model switched off for this run after %d failures in a row", FAIL_LIMIT)
                raise
            self._streak = 0
            self.used += 1
            return res

    def fell_back(self, kind: str) -> None:
        self.fallbacks[kind] = self.fallbacks.get(kind, 0) + 1

    def report(self) -> dict[str, Any]:
        return {"model": self.model, "calls": self.calls, "ok": self.used, "failed": self.failed,
                "fallbacks": dict(self.fallbacks), "disabled": self.disabled, "last_error": self.last_error}
