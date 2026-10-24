"""Detects subtitles burned into the source picture (hard subs).

Idea: burned-in subtitles are high-contrast text that sits in the same rows of the
frame whenever someone speaks. Sample frames while dialogue is spoken and while it
is silent, mark rows that look like text (dense strong horizontal edges), and keep
the band of rows that is "text" far more often during speech than in silence.
Pure Python on small grayscale frames (no numpy needed).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..config import Config
from .media import gray_frame

W = 480                 # analysis width (pixels)
EDGE = 64               # luma step that counts as a strong edge
TEXT_ROW = 0.06         # share of a row's pixels that are strong edges -> "text-like" row
MIN_SPEECH_HIT = 0.40   # a subtitle row is text-like in at least this share of speech frames
MIN_CONTRAST = 0.25     # ... and that much more often than in silent frames
MIN_H, MAX_H = 0.025, 0.25


def _text_rows(frame: bytes, h: int, top: int) -> list[bool]:
    out = []
    for r in range(top, h):
        row = frame[r * W:(r + 1) * W]
        edges = sum(1 for a, b in zip(row, row[1:]) if abs(a - b) >= EDGE)
        out.append(edges / W >= TEXT_ROW)
    return out


def _spread(times: list[float], n: int) -> list[float]:
    if len(times) <= n:
        return times
    step = len(times) / n
    return [times[int(i * step)] for i in range(n)]


async def detect(cfg: Config, src: Path, segments: list[dict[str, Any]], width: int, height: int,
                 start: float, cutoff: float) -> dict[str, Any]:
    """Returns {"band": [y0, y1] (fractions of the height) or None, "confidence", ...}."""
    if width <= 0 or height <= 0:
        return {"band": None, "reason": "no video"}
    h = max(2, int(round(W * height / width / 2)) * 2)
    top = int(h * 0.40)  # subtitles live in the lower part of the frame
    segs = [s for s in segments if s["start"] >= start and s["end"] <= cutoff]
    speech = [(s["start"] + s["end"]) / 2 for s in segs if s["end"] - s["start"] >= 1.0]
    silence = []
    for a, b in zip(segs, segs[1:]):
        if b["start"] - a["end"] >= 2.5:
            silence.append((a["end"] + b["start"]) / 2)
    speech, silence = _spread(speech, 36), _spread(silence, 18)
    if len(speech) < 8:
        return {"band": None, "reason": "too little dialogue to sample"}

    sem = asyncio.Semaphore(6)

    async def grab(t: float) -> list[bool] | None:
        async with sem:
            frame = await gray_frame(cfg, src, t, W, h)
        return _text_rows(frame, h, top) if frame else None

    rows_s = [r for r in await asyncio.gather(*(grab(t) for t in speech)) if r]
    rows_q = [r for r in await asyncio.gather(*(grab(t) for t in silence)) if r]
    if len(rows_s) < 8:
        return {"band": None, "reason": "could not read frames"}
    n = h - top
    fs = [sum(r[i] for r in rows_s) / len(rows_s) for i in range(n)]
    fq = [sum(r[i] for r in rows_q) / len(rows_q) for i in range(n)] if len(rows_q) >= 5 else None
    cand = [fs[i] >= (MIN_SPEECH_HIT if fq else 0.55) and (fq is None or fs[i] - fq[i] >= MIN_CONTRAST)
            for i in range(n)]

    # contiguous runs of candidate rows (gaps of up to 2 rows are bridged)
    runs: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if not cand[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and (cand[j + 1] or (j + 2 < n and cand[j + 2]) or (j + 3 < n and cand[j + 3])):
            j += 1
        runs.append((i, j))
        i = j + 1
    if not runs:
        return {"band": None, "reason": "no subtitle-like band", "speech_frames": len(rows_s),
                "silence_frames": len(rows_q)}
    a, b = max(runs, key=lambda r: sum(fs[r[0]:r[1] + 1]))
    while b > a and not cand[b]:
        b -= 1
    y0, y1 = (top + a) / h, (top + b + 1) / h
    conf = sum(fs[a:b + 1]) / (b - a + 1)
    info = {"speech_frames": len(rows_s), "silence_frames": len(rows_q), "confidence": round(conf, 2),
            "raw_band": [round(y0, 3), round(y1, 3)]}
    if not MIN_H <= y1 - y0 <= MAX_H:
        return {"band": None, "reason": f"band height {y1 - y0:.3f} out of range", **info}
    pad = max(2 / h, 0.015)
    return {"band": [round(max(0.0, y0 - pad), 3), round(min(1.0, y1 + pad), 3)], **info}
