"""A narration that tells the same thing twice.

The theme commentary removes a line that says what one of the last lines said (``themeplan.drop_repeats``). The deep
commentary of a film and the commentary of an episode (``pipeline.make_commentary``, both kinds) had nothing of the kind,
and the lines come from several steps that do not know about each other: the writer, the recap of the previous episode, the
missing-event lines, the explanation lines of the clarity step, and the quotes (the film's own voice). What the viewer hears:

- two lines that tell one event in other words ("鱼雷不断逼近" / "鱼雷距撞击十秒");
- a narration line that translates the quote right next to it (the narrator says "六枚鱼雷正在逼近", the film says it again);
- an explanation line that repeats the line it was put in front of.

Words alone find only the literal repeats (the character-pair similarity of ``themeplan.similarity`` is 0.8 for a narration
that translates a quote, 0.2 for a rewording), so the work is done in two passes:

1. ``find`` / ``drop_literal``: pairs of lines close to each other whose wording is (nearly) the same, or that tell the same
   ledger event with much the same wording. Removed without asking anybody.
2. pairs that only share a little wording are put to the model (``Writer.judge_repeats``: does the second line only say again
   what the first one said?). Removed when it says yes. When the model is not available, they stay.

Which line goes: a narration line before a quote (the film's own voice is stronger than the narrator's retelling), an
explanation line before a line of the story, the line that tells less before the line that tells more, else the later one.
The cold open (hook) and the closing words (outro) repeat the story on purpose: they are never removed and never the
reference of another line.
"""

from __future__ import annotations

from typing import Any

from . import themeplan as TP

WINDOW = 5             # a line is compared with this many lines before it
HARD = 0.55            # the wording is the same (themeplan.drop_repeats uses the same)
SAME_EVENT = 0.45      # ... or the lines tell the same event of the ledger and the wording is mostly the same
CANDIDATE = 0.15       # at least this much wording in common to be worth asking the model
CLOSE = 3              # ... for lines at most this far from each other
MAX_ASKED = 40         # pairs put to the model in one run (the ones with the most in common)
MIN_CHARS = 6          # both lines this long (spoken characters) to be removed by wording alone
KEEP_ROLES = ("hook", "outro")


def eligible(u: Any) -> bool:
    return not u.play and u.role not in KEEP_ROLES and bool((u.text or "").strip())


def _events(u: Any) -> set[str]:
    return {str(i) for i in (u.review.get("events") or [])}


def which_goes(a: Any, b: Any) -> Any:
    """Of two lines that tell the same thing, a before b: the one to remove."""
    if a.kind != b.kind:
        return a if a.kind == "narr" else b
    if (a.role == "explain") != (b.role == "explain"):
        return a if a.role == "explain" else b
    ea, eb = _events(a), _events(b)
    if ea and eb and ea != eb:
        if ea < eb:
            return a
        if eb < ea:
            return b
    return b


def pairs(units: list[Any], window: int = WINDOW) -> list[dict[str, Any]]:
    """Every pair of lines (first, second, in the order of the film) that are within `window` lines of each other and share
    wording: [{"a", "b", "sim", "shared", "dist", "hard"}]. Two quotes are never a pair (the film says what it says)."""
    seq = [u for u in units if eligible(u)]
    out: list[dict[str, Any]] = []
    for j, b in enumerate(seq):
        for i in range(max(0, j - window), j):
            a = seq[i]
            if a.kind == "quote" and b.kind == "quote":
                continue
            sim = TP.similarity(a.text, b.text)
            shared = bool(_events(a) & _events(b))
            # a very short line ("快跑！") is "contained" in any long line that has its two characters: not a repeat by wording
            hard = (sim >= HARD or (shared and sim >= SAME_EVENT)) and min(TP.cn_len(a.text), TP.cn_len(b.text)) >= MIN_CHARS
            if hard or (sim >= CANDIDATE and j - i <= CLOSE):
                out.append({"a": a, "b": b, "sim": round(sim, 3), "shared": shared, "dist": j - i, "hard": hard})
    return out


def _remove(found: dict[str, Any], gone: dict[str, dict[str, Any]], by: str) -> None:
    a, b = found["a"], found["b"]
    victim = which_goes(a, b)
    keeper = a if victim is b else b
    if victim.kind == "narr" and keeper.kind == "narr":     # the events the removed line told stay told
        ev = [i for i in (victim.review.get("events") or []) if i not in (keeper.review.get("events") or [])]
        if ev:
            keeper.review["events"] = [*(keeper.review.get("events") or []), *ev]
    gone[victim.id] = {"id": victim.id, "text": victim.text, "kind": victim.kind, "role": victim.role,
                       "like": keeper.id, "like_text": keeper.text, "sim": found["sim"], "by": by}


def drop_literal(units: list[Any], found: list[dict[str, Any]] | None = None
                 ) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Removes the lines that repeat a line before them in (nearly) the same words.
    -> (units left, what was removed [{id, text, like, like_text, sim, by}], pairs still open for the model)."""
    found = pairs(units) if found is None else found
    gone: dict[str, dict[str, Any]] = {}
    for f in found:
        if f["hard"] and f["a"].id not in gone and f["b"].id not in gone:
            _remove(f, gone, "wording")
    open_pairs = [f for f in found if not f["hard"] and f["a"].id not in gone and f["b"].id not in gone]
    return [u for u in units if u.id not in gone], list(gone.values()), open_pairs


def to_ask(open_pairs: list[dict[str, Any]], limit: int = MAX_ASKED) -> list[dict[str, Any]]:
    """The pairs worth a question to the model: the ones that tell a common event first, then by wording in common."""
    ranked = sorted(open_pairs, key=lambda f: (not f["shared"], -f["sim"]))
    return sorted(ranked[:limit], key=lambda f: (f["b"].id, f["a"].id))


def _label(u: Any) -> str:
    return ("原声：" if u.kind == "quote" else "解说：") + u.text


async def sweep(writer: Any, units: list[Any], ask: bool = True) -> tuple[list[Any], dict[str, Any]]:
    """The whole job: literal repeats out, then the pairs the model says are one thing told twice.
    -> (units left, {"dropped": [...], "asked": n, "error"?: str})"""
    units, dropped, open_pairs = drop_literal(units)
    res: dict[str, Any] = {"dropped": dropped, "asked": 0}
    todo = to_ask(open_pairs) if ask else []
    if todo:
        rows = [{"id": f"p{k}", "first": _label(f["a"]), "second": _label(f["b"])} for k, f in enumerate(todo, 1)]
        res["asked"] = len(rows)
        try:
            verdict = await writer.judge_repeats(rows)
        except Exception as e:  # noqa: BLE001 - what the literal pass left is kept
            verdict = {}
            res["error"] = str(e)[:200]
        gone: dict[str, dict[str, Any]] = {}
        for k, f in enumerate(todo, 1):
            if verdict.get(f"p{k}") and f["a"].id not in gone and f["b"].id not in gone:
                _remove(f, gone, "model")
        if gone:
            units = [u for u in units if u.id not in gone]
            dropped.extend(gone.values())
    return units, res
