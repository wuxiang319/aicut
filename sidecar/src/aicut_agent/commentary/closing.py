"""Picture for the closing words (终章) of a film or a finale.

The closing lines sum the story up. They used to play over the last seconds before the cutoff: the same few seconds for
every line, and when the film's picture has run out (the end credits start, or the last scene is already told) a
viewer hears the summing-up over a list of names. They now play over highlights of the film itself - moments the story
already told, chosen to fit what the line says. Seeing a moment twice is better than seeing the credits."""

from __future__ import annotations

from typing import Any

MIN_GAP = 6.0        # seconds between the starts of two closing pictures
MAX_MOMENTS = 40     # highlights offered to the model
TAIL_SKIP = 25.0     # the last seconds before the cutoff are what the closing lines used to play over


def moments(ledger: list[dict[str, Any]], start: float, cutoff: float, fallback: list[float] | None = None,
            limit: int = MAX_MOMENTS) -> list[dict[str, Any]]:
    """[{"key": "M01", "t": seconds, "text": what happens}] in the film's order: the must-tell events of the story (the
    important ones when there are too few), thinned out evenly. Without an event chain, the given times."""
    hi = cutoff - TAIL_SKIP
    pool = [e for e in ledger if start <= float(e["start"]) <= hi]
    strong = [e for e in pool if int(e.get("importance") or 1) >= 3]
    if len(strong) < 6:
        strong = [e for e in pool if int(e.get("importance") or 1) >= 2] or pool
    pool = sorted(strong, key=lambda e: float(e["start"]))
    items = [{"t": float(e["start"]), "text": str(e.get("text") or "")} for e in pool]
    if not items:
        items = [{"t": float(t), "text": ""} for t in sorted(fallback or []) if start <= t <= hi]
    if len(items) > limit:
        items = [items[int(k * len(items) / limit)] for k in range(limit)]
    return [{"key": f"M{k:02d}", **it} for k, it in enumerate(items, 1)]


def choose(ids: list[str], picks: dict[str, str], ms: list[dict[str, Any]]) -> dict[str, float]:
    """The start time of the picture of every closing line. A pick that is unknown, repeats a moment or lies within MIN_GAP
    of another pick is replaced by an unused moment from the part of the film that line's place in the closing falls in
    (the closing looks back over the film, early to late)."""
    by_key = {m["key"]: m["t"] for m in ms}
    out: dict[str, float] = {}
    taken: list[float] = []

    def free(t: float) -> bool:
        return all(abs(t - x) >= MIN_GAP for x in taken)
    for i in ids:
        t = by_key.get(str(picks.get(i) or ""))
        if t is not None and free(t):
            out[i] = t
            taken.append(t)
    for k, i in enumerate(ids):
        if i in out or not ms:
            continue
        want = int((k + 0.5) * len(ms) / len(ids))
        order = sorted(range(len(ms)), key=lambda j: abs(j - want))
        t = next((ms[j]["t"] for j in order if free(ms[j]["t"])), None)
        if t is not None:
            out[i] = t
            taken.append(t)
    return out


def tail_run(units: list[Any]) -> list[Any]:
    """The closing words: the narration lines at the very end that are marked 'outro'."""
    run: list[Any] = []
    for u in reversed([u for u in units if u.kind == "narr"]):
        if u.role != "outro":
            break
        run.append(u)
    return run[::-1]


def normalize_roles(units: list[Any]) -> list[str]:
    """The model sometimes marks the last line of an act (or any other line) 'outro' as well. Only the run at the end is the
    closing: the others are ordinary lines (same voice speed, same picture and picture review as the rest, and not given a
    highlight in place of their own moment). -> the ids that were set back."""
    keep = {u.id for u in tail_run(units)}
    back = []
    for u in units:
        if u.kind == "narr" and u.role == "outro" and u.id not in keep:
            u.role = ""
            back.append(u.id)
    return back


async def pin_outro(writer, units: list[Any], ledger: list[dict[str, Any]], start: float, cutoff: float) -> dict[str, Any]:
    """Sets `pin` (where the picture starts) on the closing lines (the 'outro' run at the end). -> a note for the report."""
    outro = tail_run(units)
    if not outro:
        return {}
    fallback = [u.src_in for u in units if u.kind == "narr" and u.role != "outro" and u.src_in]
    ms = moments(ledger, start, cutoff, fallback)
    if not ms:
        return {"skipped": "no highlights"}
    picks: dict[str, str] = {}
    note: dict[str, Any] = {"moments": len(ms)}
    try:
        picks = await writer.pick_closing_footage([{"id": u.id, "text": u.text} for u in outro], ms)
    except Exception as e:  # noqa: BLE001 - highlights spread over the film
        note["error"] = str(e)[:200]
    got = choose([u.id for u in outro], picks, ms)
    for u in outro:
        if u.id in got:
            u.pin = got[u.id]
    note["pinned"] = {u.id: round(got[u.id], 1) for u in outro if u.id in got}
    note["by_model"] = sum(1 for u in outro if picks.get(u.id))
    return note
