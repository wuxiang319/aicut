"""Dialogue-writing rules from the commentary SOPs, checked in code:

- at most 18% of narration lines may be speech-tagged ("X 说/问/答……");
- two adjacent narration lines must not both be speech-tagged (DIALOGUE_CHAIN);
- a line must not open with a bare pronoun + speech verb ("他说……", BARE_PRONOUN).
"""

from __future__ import annotations

import re
from typing import Any

from .checks import _SPEECH_VERBS

MAX_TAGGED_RATIO = 0.18
_PRONOUNS = ("他们", "她们", "它们", "他", "她", "对方")
_VERBS = "|".join(sorted(_SPEECH_VERBS, key=len, reverse=True))
_CUT = r"[^，。！？,.!?；;：:]{0,4}?"


def is_speech_tagged(text: str, names: list[str]) -> bool:
    """A named character, a pronoun or "两人/众人" followed closely by a speech verb."""
    who = sorted({n for n in names if n and len(n) >= 2} | set(_PRONOUNS) | {"两人", "众人", "所有人"},
                 key=len, reverse=True)
    pattern = "(?:" + "|".join(re.escape(w) for w in who) + ")" + _CUT + "(?:" + _VERBS + ")"
    return re.search(pattern, text) is not None


def bare_pronoun(text: str) -> bool:
    return re.match("(?:" + "|".join(_PRONOUNS) + ")" + _CUT + "(?:" + _VERBS + ")", text.strip()) is not None


def check(lines: list[tuple[str, str]], names: list[str]) -> dict[str, Any]:
    """lines: narration (id, text) in timeline order. Returns {"tagged", "ratio", "issues":
    {id: reason}}; the issues are the lines to rewrite so that all three rules hold."""
    tagged = [is_speech_tagged(t, names) for _, t in lines]
    issues: dict[str, str] = {}
    for k, (uid, text) in enumerate(lines):
        if bare_pronoun(text):
            issues[uid] = "bare_pronoun"
        elif tagged[k] and k > 0 and tagged[k - 1] and lines[k - 1][0] not in issues:
            issues[uid] = "chain"
    n = len(lines)
    allowed = int(MAX_TAGGED_RATIO * n)
    remaining = sum(1 for k, (uid, _) in enumerate(lines) if tagged[k] and uid not in issues)
    if remaining > allowed:
        # rewrite the longest remaining tagged lines first (they carry the most "he said")
        extra = sorted((k for k, (uid, _) in enumerate(lines) if tagged[k] and uid not in issues),
                       key=lambda k: -len(lines[k][1]))
        for k in extra[:remaining - allowed]:
            issues[lines[k][0]] = "ratio"
    return {"tagged": sum(tagged), "ratio": round(sum(tagged) / n, 3) if n else 0.0, "issues": issues}
