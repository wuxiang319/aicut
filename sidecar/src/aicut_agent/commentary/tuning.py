"""The knobs of the commentary pipeline that trade time for quality, read from AI 设置 > 一键解说:
how hard the model thinks for each kind of call, and how many requests run at the same time.

Thinking: the calls are of three kinds. "write" (the storyline, the structure, the narration itself) is where the quality
of the result is made; "events" (the event chain, read chunk by chunk, one after the other) is the longest single stage;
"other" (fact checks, polishing, bridging) only checks what the writing already says. Calls that name none of them follow
the global 思考模式 (AI 设置 > 大模型)."""

from __future__ import annotations

from typing import Any

THINK_DEFAULTS = {"write": "high", "events": "low", "other": "low", "anim": "high"}
EFFORTS = ("minimal", "low", "medium", "high")


def think_force(cfg: Any, kind: str) -> str | None:
    """The reasoning effort set for a kind of call; None = 'default', the call follows the global 思考模式."""
    section, key = ("anim", "think") if kind == "anim" else ("commentary", "think_" + kind)   # 一键动画视频 has its own
    try:
        v = str(cfg.get(section, key) or "").strip().lower()
    except (AttributeError, KeyError, StopIteration):
        v = THINK_DEFAULTS.get(kind, "")
    if not v:
        v = THINK_DEFAULTS.get(kind, "")
    return v if v in EFFORTS else None


def ratio(cfg: Any, key: str, default: float, lo: float, hi: float, section: str = "commentary") -> float:
    """A decimal setting of [section] kept within [lo, hi]; `default` when it is missing or not a number."""
    try:
        v = float(cfg.get(section, key))
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def number(cfg: Any, key: str, default: int, lo: int = 1, hi: int = 16, section: str = "commentary") -> int:
    """An integer setting of [section] (default: [commentary]), kept within [lo, hi]; `default` when it is missing or not
    a number."""
    try:
        v = int(float(cfg.get(section, key)))
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))
