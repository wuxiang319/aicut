"""Anchor resolution: find each line's dialogue anchor in the word-timed transcript."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from .scenes import Scene, Token, tokenize


@dataclass
class Match:
    start: float
    end: float
    tok_from: int
    tok_to: int  # exclusive
    score: float
    seg_end: float  # end of the transcript segment that contains the last token


def _best_in(tokens: list[Token], lo: int, hi: int, anchor: list[str]) -> tuple[float, int]:
    n = len(anchor)
    target = " ".join(anchor)
    best, best_i = 0.0, -1
    lo, hi = max(0, lo), min(len(tokens), hi)
    for i in range(lo, max(lo, hi - n + 1)):
        window = tokens[i:i + n]
        if window[0].text != anchor[0] and window[-1].text != anchor[-1] and n > 3:
            # cheap prefilter: at least one edge token must agree
            continue
        score = SequenceMatcher(None, " ".join(t.text for t in window), target, autojunk=False).ratio()
        if score > best:
            best, best_i = score, i
            if score >= 0.999:
                break
    return best, best_i


def find_anchor(anchor_text: str, tokens: list[Token], segments: list[dict[str, Any]],
                scenes: list[Scene], scene_id: str | None, min_score: float = 0.8) -> Match | None:
    anchor = tokenize(anchor_text)
    if len(anchor) < 2:
        return None
    by_id = {s.id: k for k, s in enumerate(scenes)}
    ranges: list[tuple[int, int]] = []
    if scene_id in by_id:
        k = by_id[scene_id]
        ranges.append((scenes[k].tok_from, scenes[k].tok_to))
        lo = scenes[max(0, k - 1)].tok_from
        hi = scenes[min(len(scenes) - 1, k + 1)].tok_to
        ranges.append((lo, hi))
    ranges.append((0, len(tokens)))
    for lo, hi in ranges:
        score, i = _best_in(tokens, lo, hi, anchor)
        if i >= 0 and score >= min_score:
            j = i + len(anchor)
            last = tokens[j - 1]
            return Match(tokens[i].start, last.end, i, j, score, float(segments[last.seg]["end"]))
    return None


def find_anchor_between(anchor_text: str, tokens: list[Token], segments: list[dict[str, Any]],
                        t_lo: float, t_hi: float, min_score: float = 0.8) -> Match | None:
    """Like find_anchor, but only accepts dialogue that starts inside [t_lo, t_hi]."""
    anchor = tokenize(anchor_text)
    if len(anchor) < 2:
        return None
    starts = [t.start for t in tokens]
    lo = bisect_left(starts, t_lo)
    hi = bisect_right(starts, t_hi) + len(anchor)
    score, i = _best_in(tokens, lo, hi, anchor)
    if i < 0 or score < min_score or tokens[i].start > t_hi:
        return None
    j = i + len(anchor)
    last = tokens[j - 1]
    return Match(tokens[i].start, last.end, i, j, score, float(segments[last.seg]["end"]))


def sentence_end(tokens: list[Token], segments: list[dict[str, Any]], m: Match,
                 max_extend: float = 2.5, pause: float = 0.45) -> float:
    """Extends a quote to where the speaker finishes the sentence."""
    end = m.end
    seg_text = segments[tokens[m.tok_to - 1].seg]["text"].rstrip()
    if seg_text[-1:] in ".?!。？！…\"”":
        return min(m.seg_end, m.end + max_extend)
    k = m.tok_to
    while k < len(tokens) and tokens[k].start - end < pause and tokens[k].end - m.end <= max_extend:
        end = tokens[k].end
        k += 1
    return end
