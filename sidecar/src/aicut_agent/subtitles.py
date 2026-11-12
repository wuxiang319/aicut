"""Subtitle text helpers: segment splitting, sentence splitting, SRT output."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Break after these (kept on the line), strongest first.
_BREAK = re.compile(r"(?<=[。！？!?；;…])|(?<=[，,、：:])|(?<=\.)(?=\s)")
_SENTENCE = re.compile(r"(?<=[。！？!?；;])|(?<=…)(?!…)|\n+")
_TRAIL = "，,、。；;：:"

ISO639_2 = {"zh": "chi", "yue": "yue", "en": "eng", "ja": "jpn", "ko": "kor", "fr": "fre",
            "de": "ger", "es": "spa", "ru": "rus"}


_CJK = r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]"
_ASCII_TO_FULL = {",": "，", "?": "？", "!": "！", ":": "：", ";": "；"}


def normalize_cjk(text: str) -> str:
    """Whisper often uses ASCII ',?!:;' in Chinese; convert those next to CJK characters,
    and turn a '.' that ends a CJK sentence into '。'."""
    text = re.sub(rf"(?<={_CJK})\s*([,?!:;])\s*|\s*([,?!:;])\s*(?={_CJK})",
                  lambda m: _ASCII_TO_FULL[m.group(1) or m.group(2)], text)
    text = re.sub(rf"(?<={_CJK})\.(?=\s|$|{_CJK})", "。", text)
    return text


def width(text: str) -> float:
    """Display width in 'Chinese characters' (Latin letters count as half)."""
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.5 for c in text)


def _is_punct(text: str) -> bool:
    text = text.strip()
    return bool(text) and all(unicodedata.category(c).startswith("P") for c in text)


def _hard_split(text: str, max_w: float) -> list[str]:
    out = _greedy_split(text, max_w)
    if len(out) >= 2 and width(re.sub(r"[\W_]+", "", out[-1])) < 3:
        # a tail of one or two characters ("……截住了孔恩" / "泰"): the same number of lines, evened out
        even = _greedy_split(text, width(text) / len(out) + 1.0)
        if len(even) <= len(out) and all(width(re.sub(r"[\W_]+", "", x)) >= 3 for x in even):
            return even
    return out


def _greedy_split(text: str, max_w: float) -> list[str]:
    out, cur = [], ""
    tokens = re.findall(r"[A-Za-z0-9'’\-]+\s*|\s+|.", text)
    for tok in tokens:
        # Never start a line with punctuation: let it overhang the previous line.
        if cur and width(cur + tok) > max_w and not _is_punct(tok):
            out.append(cur)
            cur = tok.lstrip()
        else:
            cur += tok
    if cur.strip():
        out.append(cur)
    return out


def split_lines(text: str, max_w: float) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    pieces = [p for p in _BREAK.split(text) if p and p.strip()]
    lines: list[str] = []
    cur = ""
    for piece in pieces:
        piece = piece.strip() if not cur else piece
        if width(piece) > max_w:
            if cur:
                lines.append(cur)
                cur = ""
            lines.extend(_hard_split(piece, max_w))
        elif cur and width(cur + piece) > max_w:
            lines.append(cur)
            cur = piece.strip()
        else:
            cur += piece
    if cur.strip():
        lines.append(cur)
    out: list[str] = []
    for line in (line.strip() for line in lines):
        if not line:
            continue
        if out and _is_punct(line):
            out[-1] += line
        else:
            out.append(line)
    return out


def clean_line(text: str) -> str:
    """Subtitle style: no trailing commas/periods (keeps ? and !)."""
    return text.strip().rstrip(_TRAIL).strip() or text.strip()


def segments_to_cues(segments: list[dict[str, Any]], max_chars: float = 18,
                     min_dur: float = 0.6) -> list[dict[str, Any]]:
    """Splits long recognition segments into readable cues, timing by text length."""
    cues: list[dict[str, Any]] = []
    for seg in segments:
        lines = split_lines(normalize_cjk(seg["text"]), max_chars)
        if not lines:
            continue
        start, end = float(seg["start"]), float(seg["end"])
        if end <= start:
            end = start + max(min_dur, 0.25 * width(seg["text"]))
        total = sum(max(width(line), 1.0) for line in lines)
        t = start
        for line in lines:
            dur = (end - start) * max(width(line), 1.0) / total
            cues.append({"start": t, "end": t + dur, "text": clean_line(line)})
            t += dur
    # Avoid overlaps and flicker.
    for a, b in zip(cues, cues[1:]):
        if a["end"] > b["start"]:
            a["end"] = b["start"]
    return [c for c in cues if c["end"] - c["start"] > 0.05 and c["text"]]


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE.split(text) if p and p.strip()]
    # Merge tiny fragments (e.g. a lone "好。") into the previous sentence.
    merged: list[str] = []
    for p in parts:
        if merged and width(p) < 2:
            merged[-1] += p
        else:
            merged.append(p)
    return merged


def _ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(cues: list[dict[str, Any]], offset: float = 0.0) -> str:
    blocks = []
    for i, c in enumerate(cues, 1):
        blocks.append(f"{i}\n{_ts(c['start'] + offset)} --> {_ts(c['end'] + offset)}\n{c['text']}\n")
    return "\n".join(blocks)
