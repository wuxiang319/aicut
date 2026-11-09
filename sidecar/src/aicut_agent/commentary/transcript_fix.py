"""Repairs Whisper segments that swallow a long stretch of silence.

Whisper sometimes returns one "line" whose first word is at 61:27 and whose last word is at 68:07: the few words it
heard are minutes apart, and the line is stretched over everything between them. Every later stage then treats the
whole stretch as dialogue - no picture description, no events, no scene of its own - and the story goes blind there
(Beware Boiuna: 19 of 103 minutes, the whole second half of the film). The word timestamps tell where the speech
really was, so such a line is cut into pieces wherever two words are far apart."""

from __future__ import annotations

from typing import Any

MAX_WORD_GAP = 4.0   # s: words further apart than this are not one spoken line


def split_bridged(segments: list[dict[str, Any]], max_gap: float = MAX_WORD_GAP) -> tuple[list[dict[str, Any]], int]:
    """Returns (segments, number of lines that were cut). Lines without word timestamps are left as they are."""
    out: list[dict[str, Any]] = []
    cut = 0
    for seg in segments:
        words = seg.get("words") or []
        if len(words) < 2 or not any(b["s"] - a["e"] > max_gap for a, b in zip(words, words[1:])):
            out.append(seg)
            continue
        cut += 1
        group: list[dict[str, Any]] = [words[0]]
        groups = [group]
        for a, b in zip(words, words[1:]):
            if b["s"] - a["e"] > max_gap:
                group = []
                groups.append(group)
            group.append(b)
        for g in groups:
            text = "".join(w["w"] for w in g).strip()
            if not text:
                continue
            out.append({**seg, "start": round(float(g[0]["s"]), 3), "end": round(float(g[-1]["e"]), 3),
                        "text": text, "words": g})
    return out, cut
