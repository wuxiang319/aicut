"""BGM: user-chosen files, or picks from a music library (OpenMontage-style catalog.json)."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

AUDIO = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}

# Act mood words -> words to look for in track tags / mood / category names.
# English words match tags of music downloaded from online stock sites.
MOOD_WORDS = {
    "悬疑": ["悬疑", "紧张", "神秘", "暗黑", "调查", "惊悚", "suspense", "mystery", "dark"],
    "紧张": ["紧张", "悬疑", "紧迫", "追逐", "危机", "tension", "tense", "suspense"],
    "惊悚": ["惊悚", "恐怖", "暗黑", "紧张", "悬疑", "horror", "thriller", "dark"],
    "激昂": ["激昂", "史诗", "战歌", "热血", "燃", "震撼", "epic", "powerful", "heroic"],
    "史诗": ["史诗", "宏大", "战歌", "激昂", "epic", "cinematic", "orchestral"],
    "动作": ["战歌", "热血", "燃", "激昂", "节奏", "action", "energetic", "drums"],
    "温情": ["温情", "治愈", "温暖", "感动", "轻音乐", "warm", "gentle", "heartwarming"],
    "忧伤": ["忧伤", "伤感", "怀旧", "钢琴", "悲伤", "sad", "melancholy", "piano"],
    "感动": ["感动", "温情", "治愈", "钢琴", "emotional", "inspiring", "piano"],
    "轻快": ["轻快", "欢快", "活泼", "vlog", "流行", "happy", "upbeat", "cheerful"],
    "喜剧": ["欢快", "搞笑", "轻快", "活泼", "funny", "comedy", "playful"],
    "古风": ["国风", "古风", "古典", "chinese", "guzheng", "erhu"],
    "科技": ["科技", "电子", "商战", "technology", "electronic", "corporate"],
}


def scan_library(root: Path) -> list[dict[str, Any]]:
    """Tracks with {path, title, words, duration?}."""
    tracks: list[dict[str, Any]] = []
    catalog = root / "catalog.json"
    if catalog.exists():
        try:
            data = json.loads(catalog.read_text(encoding="utf-8"))
            for cat_key, cat in data.items():
                for t in (cat or {}).get("tracks", []):
                    path = root / cat_key / t.get("filename", "")
                    if not path.exists() and t.get("relative_path"):
                        path = root.parent / t["relative_path"]
                    if path.exists():
                        words = " ".join([cat.get("category_name", ""), cat.get("description", ""),
                                          t.get("title", ""), t.get("mood", ""), " ".join(t.get("tags", []))])
                        tracks.append({"path": str(path), "title": t.get("title") or path.stem,
                                       "words": words.lower(), "duration": t.get("duration_seconds"),
                                       "category": cat.get("category_name", cat_key)})
        except (json.JSONDecodeError, AttributeError):
            tracks = []
    if not tracks:
        for f in root.rglob("*"):
            if f.suffix.lower() in AUDIO:
                tracks.append({"path": str(f), "title": f.stem,
                               "words": f"{f.parent.name} {f.stem}".lower(), "duration": None,
                               "category": f.parent.name})
    return tracks


def library_tracks(cfg, folder: str | None = None) -> list[dict[str, Any]]:
    """The tracks to choose from, from ONE place:

    1. `folder`, the library folder chosen for this video: only its tracks (empty when it has none or is missing;
       a folder that was chosen is never replaced by another one);
    2. else the library folder of the settings (一键解说 > BGM 曲库目录): only its tracks;
    3. only when no library folder is set (or the one in the settings has no music in it): the music downloaded with
       在线素材 (stock.download, %LOCALAPPDATA%\\aicut\\stock\\music).

    The downloaded music used to be added to the library's tracks in every case, so a video made with a chosen folder
    still got songs from the stock folder."""
    chosen = str(folder or "").strip().strip('"')
    if chosen:
        root = Path(chosen)
        return scan_library(root) if root.is_dir() else []
    configured = str(cfg.get("commentary", "bgm_library") or "").strip().strip('"')
    if configured not in ("", "."):
        root = Path(configured)
        tracks = scan_library(root) if root.is_dir() else []
        if tracks:
            return tracks
    try:
        from ..stock import music_tracks

        return music_tracks(cfg)
    except OSError:
        return []


def _score(track: dict[str, Any], mood: str, genres: list[str]) -> float:
    words = track["words"]
    keys = MOOD_WORDS.get(mood, [mood]) + [w for g in genres for w in MOOD_WORDS.get(g, [g])]
    score = sum(2.0 if k.lower() in words else 0.0 for k in MOOD_WORDS.get(mood, [mood]))
    score += sum(0.5 for k in keys if k.lower() in words)
    # Songs with vocals fight the narration; prefer scores/instrumentals.
    if re.search(r"(纯音乐|配乐|score|instrumental|钢琴|弦乐|大提琴|ost)", words):
        score += 1.0
    if re.search(r"(神曲|k-pop|kpop|流行|口播|vlog)", words):
        score -= 1.0
    return score


BAND = 1.0       # tracks scoring within this much of the best fit for a mood are equally good choices
MIN_POOL = 3     # ... and at least this many of the best-fitting tracks are in the pool (when there are that many)


def pick_for_acts(tracks: list[dict[str, Any]], moods: list[str], genres: list[str],
                  seed: int | None = None) -> list[dict[str, Any] | None]:
    """One track per mood (act), never the same track twice while there are others.

    The track is drawn at random from those that fit the mood about as well as the best one (see BAND / MIN_POOL), so
    two films with the same moods do not get the same songs in the same order. It used to take the best-scoring track
    (ties broken by a fixed seed), which made every film of a library with similar tags sound alike.
    seed=None = a different draw every time; a number = reproducible (tests)."""
    rng = random.Random(seed)
    used: set[str] = set()
    out: list[dict[str, Any] | None] = []
    for mood in moods:
        scored = sorted(((_score(t, mood, genres), t) for t in tracks), key=lambda x: x[0], reverse=True)
        fresh = [(sc, t) for sc, t in scored if t["path"] not in used] or scored
        choice = None
        if fresh:
            best = fresh[0][0]
            pool = [t for sc, t in fresh if sc >= best - BAND]
            if len(pool) < MIN_POOL:
                pool = [t for _sc, t in fresh[:MIN_POOL]]
            choice = rng.choice(pool)
            used.add(choice["path"])
        out.append(choice)
    return out
