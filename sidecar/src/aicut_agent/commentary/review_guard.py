"""What the picture review may and may not do to a line that tells the story.

The picture review looks at three frames of the picture a line plays over and, when they do not fit the sentence, used to write
the sentence again as what the three frames show. For a line that carries a must-tell event that is the wrong way round: in a
fast-cut climax the three frames fall on two shots ("scene jump"), and "the whole mother ship goes up in flames" became "a girl
lies still". A line that tells a must-tell event keeps its text; its picture is changed instead (another stretch of the same
event), and when none fits the picture stays as it is. Any rewrite that loses the substance of the sentence is refused."""

from __future__ import annotations

import re
from typing import Any

PLOT_IMPORTANCE = 3
MIN_KEPT = 0.6    # a rewrite shorter than this share of the sentence has lost what it said
# what happens in a plot line: the verbs and nouns that make it a scene (explosion, fall, kill, flee, reveal ...)
ACTION = re.compile(r"(爆炸|引爆|爆|坠|摔|撞|击|打|杀|死|亡|枪|刺|砍|烧|火|沉|逃|追|抓|绑|救|复活|拒绝|揭|承认|宣布|离开|消失|倒|扑|"
                    r"扔|砸|冲|闯|毒|破|裂|碎|崩|告别|决定|发现|认出|背叛|威胁|求饶|拥抱|牺牲|醒|吞噬|操纵)")


def plot_unit_ids(units: list[Any], ledger: list[dict[str, Any]]) -> set[str]:
    """Ids of the narration lines that tell a must-tell event of the story ledger (the events the writer tagged them with)."""
    imp = {e["id"]: int(e.get("importance") or 1) for e in ledger}
    return {u.id for u in units if u.kind == "narr" and u.role != "explain"
            and any(imp.get(i, 0) >= PLOT_IMPORTANCE for i in (u.review.get("events") or []))}


def _size(text: str) -> int:
    return len(re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text or ""))


def rewrite_ok(old: str, new: str, strict: bool = True) -> bool:
    """False when the new sentence has lost what the old one told: much shorter, or the action words of the old one are all
    gone. strict=False (the picture shows another subject than the sentence names: "the dead man" is a dead crocodile) only
    asks for the length: the word that names the subject is the one that has to go."""
    if _size(new) < MIN_KEPT * _size(old):
        return False
    if not strict:
        return True
    gone = set(ACTION.findall(old))
    return not gone or bool(gone & set(ACTION.findall(new)))
