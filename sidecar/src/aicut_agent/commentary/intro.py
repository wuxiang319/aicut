"""Finds the parts of an episode's opening that repeat the previous episode: the opening song
(it plays in both, near the start) and the episode's own "previously on" (clips of the previous
episode). Works on the sound only (ai/audio_worker.py: chroma + band-energy similarity)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from ..ai.audio import run_ffmpeg
from ..beats import run_worker
from ..config import Config

MIN_OPENING = 15.0   # an opening song shorter than this is not treated as one
MERGE_GAP = 6.0      # recap clips closer than this form one range
MIN_RECAP = 8.0      # total length for a "previously on" range
MIN_SCORE = 0.7      # mean similarity along a match (the same recording scores ~0.95)


def classify(segments: list[dict[str, Any]], window: float) -> list[tuple[float, float, str]]:
    """segments: matches {a_start, a_end, b_start, b_end, score} of the current episode's opening
    (a) in the previous episode (b). Returns [(start, end, 'opening'|'recap')] on the current
    episode's clock, sorted. A long match that also sits in the previous episode's opening is
    the opening song; the rest are recap clips, merged when close together."""
    opening, recap = [], []
    for s in segments:
        if s.get("score", 1.0) < MIN_SCORE:
            continue  # a loose resemblance (similar instruments), not the same recording
        length = s["a_end"] - s["a_start"]
        if length >= MIN_OPENING and s["b_start"] < window and abs(s["b_start"] - s["a_start"]) < window:
            opening.append((s["a_start"], s["a_end"]))
        else:
            recap.append((s["a_start"], s["a_end"]))
    out: list[tuple[float, float, str]] = []
    for a, b in _merge(opening, 2.0):
        out.append((a, b, "opening"))
    for a, b in _merge(recap, MERGE_GAP):
        if b - a >= MIN_RECAP and not any(a < y and b > x for x, y, _ in out):
            out.append((a, b, "recap"))
    out.sort()
    return [(round(a, 1), round(b, 1), k) for a, b, k in out]


def _merge(ranges: list[tuple[float, float]], gap: float) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for a, b in sorted(ranges):
        if merged and a - merged[-1][1] <= gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


async def detect_repeats(cfg: Config, current: Path, previous: Path, window: float = 480.0,
                         prev_max: float = 4500.0) -> dict[str, Any]:
    """{ranges: [[start, end, kind]], segments: raw matches}. Compares the first `window` seconds
    of `current` with the whole previous episode (at most `prev_max` seconds)."""
    with tempfile.TemporaryDirectory(prefix="aicut-intro-") as tmp:
        a, b = Path(tmp) / "cur.wav", Path(tmp) / "prev.wav"
        await run_ffmpeg(cfg, "-t", f"{window:.0f}", "-i", str(current), "-vn", "-ac", "1", "-ar", "11025",
                         "-c:a", "pcm_s16le", str(a))
        await run_ffmpeg(cfg, "-t", f"{prev_max:.0f}", "-i", str(previous), "-vn", "-ac", "1", "-ar", "11025",
                         "-c:a", "pcm_s16le", str(b))
        res = await run_worker(cfg, "match", timeout=900, a=str(a), b=str(b), hop=0.5, min_len=3.0, threshold=0.8)
    ranges = classify(res["segments"], window)
    return {"ranges": [list(r) for r in ranges], "segments": res["segments"], "window": window}


def describe(ranges: list[list]) -> str:
    def hms(t: float) -> str:
        return f"{int(t // 60)}:{int(t % 60):02d}"
    names = {"opening": "片头曲", "recap": "前情提要"}
    return "、".join(f"{names.get(k, k)} {hms(a)}-{hms(b)}" for a, b, k in ranges)
