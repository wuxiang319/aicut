"""Series support: the previous episode's ending (for the "前情承接" opening) and
excluded ranges (opening song, the episode's own "previously on", …)."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from ..ai.asr import transcribe_local
from ..config import Config
from .media import extract_wav, probe, shot_cuts
from .scenes import Scene, Token, build_scenes, build_tokens

TAIL_SECONDS = 8 * 60   # how much of the previous episode's end is transcribed


def parse_clock(text: str) -> float:
    """"1:23:45" / "83:20" / "95.5" -> seconds."""
    parts = text.strip().split(":")
    value = 0.0
    for p in parts:
        value = value * 60 + float(p)
    return value


def parse_ranges(text: str | list | None) -> list[tuple[float, float]]:
    """"0:00-1:30, 2:10-2:40" (or [[a, b], …]) -> sorted, merged [(start, end)] in seconds."""
    if not text:
        return []
    items: list[tuple[float, float]] = []
    if isinstance(text, list):
        items = [(float(a), float(b)) for a, b in text]
    else:
        for part in re.split(r"[,，;；\s]+", text.strip()):
            if not part:
                continue
            m = re.fullmatch(r"([\d:.]+)\s*[-~—到至]\s*([\d:.]+)", part)
            if not m:
                raise ValueError(f"看不懂排除区间“{part}”，格式例如 0:00-1:30")
            items.append((parse_clock(m.group(1)), parse_clock(m.group(2))))
    items = sorted((a, b) for a, b in items if b > a)
    merged: list[tuple[float, float]] = []
    for a, b in items:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def drop_excluded(segments: list[dict[str, Any]], ranges: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Dialogue that overlaps an excluded range is never used as an anchor."""
    return [s for s in segments if not any(s["start"] < b and s["end"] > a for a, b in ranges)]


def skip_excluded(t0: float, length: float, ranges: list[tuple[float, float]]) -> float:
    """Moves a window forward until it does not overlap an excluded range."""
    moved = True
    while moved:
        moved = False
        for a, b in ranges:
            if t0 < b and t0 + length > a:
                t0, moved = b + 0.05, True
    return t0


class PrevEpisode:
    """The last minutes of the previous episode: dialogue, scenes ("P001"…) and shot cuts."""

    def __init__(self, path: Path, segments: list[dict[str, Any]], cutoff: float, cuts: list[float]):
        self.path = path
        self.segments = segments
        self.cutoff = cutoff
        self.cuts = cuts
        self.tokens: list[Token] = build_tokens(segments)
        self.scenes: list[Scene] = build_scenes(segments, self.tokens, cutoff=cutoff, cuts=cuts or None,
                                                soft_len=30.0)
        for k, sc in enumerate(self.scenes):
            sc.id = f"P{k + 1:03d}"


async def load_prev(cfg: Config, path: Path, model: str | None, language: str | None,
                    progress) -> PrevEpisode:
    """Transcribes (cached) only the tail of the previous episode, and detects its cuts."""
    meta = await probe(cfg, path)
    duration = meta["duration"]
    start = max(0.0, duration - TAIL_SECONDS)
    work = path.parent / f"{path.stem}.aicut解说"
    work.mkdir(parents=True, exist_ok=True)
    st = path.stat()
    key = {"path": str(path), "size": st.st_size, "mtime": int(st.st_mtime), "start": round(start, 1),
           "model": model, "language": language}
    cache = work / "tail-transcript.json"
    data = None
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("_key") != key:
                data = None
        except ValueError:
            data = None
    if data is None:
        progress("转写上一集结尾…")
        with tempfile.TemporaryDirectory(prefix="aicut-prev-") as tmp:
            wav = Path(tmp) / "tail.wav"
            if not await extract_wav(cfg, path, start, duration - start, wav):
                raise RuntimeError(f"读不出上一集的音频：{path}")
            tr = await transcribe_local(cfg, wav, None if language in (None, "auto") else language,
                                        lambda *_: None, word_timestamps=True, model=model)
        segs = []
        for s in tr.get("segments") or []:
            seg = {**s, "start": s["start"] + start, "end": s["end"] + start}
            if s.get("words"):
                seg["words"] = [{**w, "s": w["s"] + start, "e": w["e"] + start} for w in s["words"]]
            segs.append(seg)
        progress("检测上一集结尾的镜头切点…")
        cuts = await shot_cuts(cfg, path, start=start)
        data = {"_key": key, "segments": segs, "cuts": cuts}
        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    segs = data["segments"]
    if not segs:
        raise RuntimeError("上一集结尾没有识别到台词，无法做前情承接")
    cutoff = min(duration, segs[-1]["end"] + 1.0)
    return PrevEpisode(path, segs, cutoff, sorted(data.get("cuts") or []))
