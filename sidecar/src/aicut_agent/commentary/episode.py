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
from .scenes import Scene, Token, build_scenes, build_tokens, hms, scene_text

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
    """The last minutes of the previous episode: dialogue, scenes ("P001"…) and shot cuts; and what that episode's own run
    found there (its picture descriptions and its chain of events, with the names), when it has been made."""

    def __init__(self, path: Path, segments: list[dict[str, Any]], cutoff: float, cuts: list[float],
                 visuals: list[dict[str, Any]] | None = None, events: list[dict[str, Any]] | None = None):
        self.path = path
        self.segments = segments
        self.cutoff = cutoff
        self.cuts = cuts
        self.tokens: list[Token] = build_tokens(segments)
        self.scenes: list[Scene] = build_scenes(segments, self.tokens, cutoff=cutoff, cuts=cuts or None,
                                                soft_len=30.0)
        for k, sc in enumerate(self.scenes):
            sc.id = f"P{k + 1:03d}"
        self.visuals = visuals or []
        self.events = events or []

    def text(self) -> str:
        """The previous episode's ending for the recap writer: its dialogue with the picture descriptions in between (ids
        "PV012": they are not anchors), then its events there."""
        from .visuals import for_scenes

        vis = for_scenes(self.visuals, self.scenes) if self.visuals and self.scenes else {}
        out = scene_text(self.scenes, self.segments, visuals=vis)
        if self.events:
            out += "\n\n上一集这段结尾整理好的剧情（人名准确，以此为准）：\n" + "\n".join(
                f"- {hms(float(e['start']))} {e['text']}" for e in self.events)
        return out


def prev_results(work: Path, start: float, cutoff: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The picture descriptions and events of the previous episode's own run (its work folder) between start and cutoff.
    The codes of faces not named in it are shown as their labels."""
    from .names import strip_marks

    def value(name: str) -> list[dict[str, Any]]:
        try:
            data = json.loads((work / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        v = data.get("value") if isinstance(data, dict) and "_key" in data else data
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    vis = []
    # the descriptions with the names put in (pipeline, after the storyline), else the ones of the vision model
    for v in value("visual_gaps_named.json") or value("visual_gaps.json"):
        try:
            a, b = float(v["start"]), float(v["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if b >= start - 30 and a <= cutoff and v.get("text"):
            vis.append({**v, "id": "P" + str(v.get("id") or ""), "text": strip_marks(str(v["text"])),
                        "important": bool(v.get("important"))})
    evs = []
    for e in value("story.json"):
        try:
            a = float(e["start"])
        except (KeyError, TypeError, ValueError):
            continue
        if start - 30 <= a <= cutoff and e.get("text"):
            evs.append({"start": a, "text": strip_marks(str(e["text"]))})
    return vis, evs[-14:]


async def load_prev(cfg: Config, path: Path, model: str | None, language: str | None,
                    progress, writer=None) -> PrevEpisode:
    """The end of the previous episode: its last minutes of dialogue (transcribed, cached) and its shot cuts.

    The last words are often long before the end of the file (a closing scene told by music and picture, then the
    credits): the tail is measured from the last spoken line, not from the end of the file, and when the last
    minutes have no speech at all, longer and longer tails are tried. With a writer (vision model) the story
    end - where the credits begin - is looked for, so the picture of the recap can run over that closing scene."""
    import glob

    meta = await probe(cfg, path)
    duration = meta["duration"]
    work = path.parent / f"{path.stem}.aicut解说"
    work.mkdir(parents=True, exist_ok=True)
    st = path.stat()
    cache = work / "tail-transcript.json"
    data = None

    # 1. the episode's own full transcript, when it has been made before (its own commentary run)
    for f in sorted(glob.glob(str(work / "transcript-*.json"))):
        try:
            full = json.loads(Path(f).read_text(encoding="utf-8"))
            segs_all = full["segments"] if isinstance(full, dict) else full
        except (OSError, ValueError, KeyError):
            continue
        if segs_all:
            last = segs_all[-1]["end"]
            first = max(0.0, last - TAIL_SECONDS)
            segs = [s for s in segs_all if s["end"] > first]
            progress("用上一集已有的转写…")
            cuts = await shot_cuts(cfg, path, start=first)
            data = {"segments": segs, "cuts": cuts}
            break

    # 2. otherwise transcribe the end of the file, a longer tail each time until there is speech in it
    if data is None:
        for tail in (TAIL_SECONDS, 20 * 60, 45 * 60):
            start = max(0.0, duration - tail)
            key = {"path": str(path), "size": st.st_size, "mtime": int(st.st_mtime), "start": round(start, 1),
                   "model": model, "language": language}
            cached = None
            if cache.exists():
                try:
                    cached = json.loads(cache.read_text(encoding="utf-8"))
                    if cached.get("_key") != key:
                        cached = None
                except ValueError:
                    cached = None
            if cached is None:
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
                cached = {"_key": key, "segments": segs, "cuts": cuts}
                cache.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")
            if cached["segments"] or start <= 0:
                data = cached
                break
    segs = (data or {}).get("segments") or []
    if not segs:
        raise RuntimeError("上一集结尾没有识别到台词，无法做前情承接")
    cuts = sorted((data or {}).get("cuts") or [])
    cutoff = min(duration, segs[-1]["end"] + 1.0)
    if writer is not None:
        from . import ending

        try:
            ekey = {"path": str(path), "size": st.st_size, "mtime": int(st.st_mtime), "last": round(segs[-1]["end"], 1),
                    "v": 2}
            ecache = work / "ending-prev.json"
            info = None
            if ecache.exists():
                try:
                    saved = json.loads(ecache.read_text(encoding="utf-8"))
                    if saved.get("_key") == ekey:
                        info = saved["value"]
                except (ValueError, KeyError):
                    info = None
            if info is None:
                progress("检查上一集最后一句台词之后还有没有剧情…")
                info = await ending.story_end(cfg, writer, path, segs[-1]["end"], duration, cuts)
                ecache.write_text(json.dumps({"_key": ekey, "value": info}, ensure_ascii=False), encoding="utf-8")
            cutoff = max(cutoff, float(info["cutoff"]))
        except Exception:  # noqa: BLE001 - the last spoken line, as before
            pass
    vis, evs = prev_results(work, float(segs[0]["start"]), cutoff)
    return PrevEpisode(path, segs, cutoff, cuts, vis, evs)
