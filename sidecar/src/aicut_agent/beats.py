"""Music beat analysis (配乐卡点) and beat-aligned cut planning.

The analysis runs numpy in the local Whisper Python (ai/audio_worker.py); results are
cached per file. Planning is plain Python so it can be unit-tested offline.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .ai.audio import run_ffmpeg
from .config import Config, work_dir

WORKER = Path(__file__).with_name("ai") / "audio_worker.py"


async def run_worker(cfg: Config, command: str, timeout: float = 600, **request: Any) -> dict[str, Any]:
    python = cfg.get("asr", "local_python")
    if not python or not Path(python).exists():
        raise RuntimeError("需要本地 Whisper 的 Python（带 numpy）来分析音乐（AI 设置 > 语音识别）")
    out = Path(tempfile.gettempdir()) / f"aicut-audio-{uuid.uuid4().hex}.json"
    req = Path(tempfile.gettempdir()) / f"aicut-audio-req-{uuid.uuid4().hex}.json"
    req.write_text(json.dumps({"command": command, "output": str(out), **request}, ensure_ascii=False),
                   encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        python, "-X", "utf8", str(WORKER), str(req), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        raise
    finally:
        req.unlink(missing_ok=True)
    if not out.exists():
        raise RuntimeError(f"音频分析失败：{err.decode('utf-8', 'replace')[-400:]}")
    result = json.loads(out.read_text(encoding="utf-8"))
    out.unlink(missing_ok=True)
    if not result.get("ok"):
        msg = result.get("error", "")
        if "numpy" in msg and "No module" in msg:
            msg = "本地 Python 没有安装 numpy（pip install numpy）"
        raise RuntimeError(f"音频分析失败：{msg}")
    return result


def _cache_key(path: Path) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]


async def analyze(cfg: Config, path: Path) -> dict[str, Any]:
    """{tempo, duration, beats, strength, energy, onsets} for a music file (cached)."""
    path = Path(path)
    cache_dir = work_dir(cfg) / "beats"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / f"{_cache_key(path)}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="aicut-beats-") as tmp:
        wav = Path(tmp) / "music.wav"
        await run_ffmpeg(cfg, "-i", str(path), "-vn", "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(wav))
        result = await run_worker(cfg, "beats", wav=str(wav))
    result.pop("ok", None)
    result["path"] = str(path)
    cache.write_text(json.dumps(result), encoding="utf-8")
    return result


def plan_cuts(beats: list[float], strength: list[float], start: float, count: int,
              target: float, min_len: float | None = None, max_len: float | None = None) -> list[float]:
    """Picks count-1 cut times on beats for `count` shots of about `target` seconds each,
    starting at `start`. Shots stay within [min_len, max_len] (defaults 0.6x / 1.6x target)
    when the beats allow it; strong beats are preferred. Falls back to the even grid where
    there are no beats."""
    if count <= 1:
        return []
    lo = min_len if min_len is not None else 0.6 * target
    hi = max_len if max_len is not None else 1.6 * target
    cand = [(t, s) for t, s in zip(beats, strength or [1.0] * len(beats)) if t > start + lo * 0.5]
    ideal = [start + k * target for k in range(1, count)]
    if len(cand) < count - 1:
        return [round(x, 3) for x in ideal]
    inf = float("inf")
    n = len(cand)
    # cost[k][j]: best cost with cut k placed on candidate j
    cost = [[inf] * n for _ in range(count - 1)]
    back = [[-1] * n for _ in range(count - 1)]

    def local(k: int, j: int) -> float:
        t, s = cand[j]
        return abs(t - ideal[k]) / target + 0.35 * (1.0 - s)

    for j, (t, _) in enumerate(cand):
        if lo <= t - start <= hi:
            cost[0][j] = local(0, j)
    for k in range(1, count - 1):
        for j, (t, _) in enumerate(cand):
            if abs(t - ideal[k]) > 2.5 * target:
                continue
            best, arg = inf, -1
            for i in range(j - 1, -1, -1):
                gap = t - cand[i][0]
                if gap > hi:
                    break
                if gap < lo or cost[k - 1][i] == inf:
                    continue
                if cost[k - 1][i] < best:
                    best, arg = cost[k - 1][i], i
            if arg >= 0:
                cost[k][j] = best + local(k, j)
                back[k][j] = arg
    last = min(range(n), key=lambda j: cost[-1][j])
    if cost[-1][last] == inf:
        # constraints too tight for these beats: snap the even grid to the nearest beats
        out, prev = [], start
        for x in ideal:
            t = min((c for c, _ in cand if c > prev + 0.3), key=lambda c: abs(c - x), default=x)
            out.append(round(t, 3))
            prev = t
        return out
    cuts = []
    j = last
    for k in range(count - 2, -1, -1):
        cuts.append(round(cand[j][0], 3))
        j = back[k][j]
    return cuts[::-1]


def end_on_beat(beats: list[float], after: float, before: float) -> float:
    """A beat to end on in [after, before] (the last one), or `before`."""
    inside = [b for b in beats if after <= b <= before]
    return inside[-1] if inside else before


def shot_lengths(cuts: list[float], start: float, end: float, overlap: float) -> list[float]:
    """Clip lengths so that, after each transition (overlap seconds, made by moving the later
    clip left with ripple), the middle of every transition falls on its cut time and the last
    clip ends at `end`."""
    points = [start] + cuts + [end]
    n = len(points) - 1
    lengths = []
    for i in range(n):
        span = points[i + 1] - points[i]
        extra = (overlap / 2 if i > 0 else 0.0) + (overlap / 2 if i < n - 1 else 0.0)
        lengths.append(round(span + extra, 3))
    return lengths
