"""Pictures the film shows without a word that the commentary never shows.

The commentary jumps over the film: a line plays over the picture of its anchor, the next one over the picture of its own
anchor, and what lies between is cut away. For stretches with dialogue that is harmless, the narration tells them. For a
stretch where nobody talks and something that matters happens (a torpedo breaks the hull, a man is shot) there is nothing to
anchor a line on but the picture itself, and a line "about" it is easily written over the dialogue that comes after it: the
narrator says "the torpedo hit", the viewer is shown the captain looking at his console 30 seconds later.

The ledger check (pipeline 4a1) asks whether a must-tell event has a line, and a line that carries the event's id counts,
wherever its anchor is. This module asks the question the viewer asks: is the picture of that event on the screen? Not every
picture-only window can be shown (a commentary of 15 minutes jumps over most of the film, and about half of the important
windows of an episode are not on the screen), so only the ones where the miss hurts are looked at (``must_show``):

- a window the vision model flagged as sudden (a collision, a shot, someone bursting in);
- a window of a climax event the ledger marked "highlight";
- a window whose must-tell event is told by a line that is anchored far away from it ("displaced": the line says "the torpedo
  hit", the picture it plays over is a reaction shot 30 seconds later).

If the picture of such a window is not on the screen (``unseen``: no line, quote or scene that plays by itself covers it), a line
anchored on the window is written (``fill``); a window that is still not shown after that is reported and marked.
"""

from __future__ import annotations

from typing import Any

from . import themeplan as TP
from . import visuals as VL

MIN_OVERLAP = 2.0       # seconds of a must-tell event that the window has to cover to carry it
MIN_STRETCH = 3.0       # the part of the window nobody shows must be at least this long ...
STRETCH_SHARE = 0.4     # ... and this share of the window
MAX_ADDED = 6           # lines written for pictures that are not shown, per run
LINE_CHARS = (8, 40)
FAR = 8.0               # a line anchored this far outside the window of the event it tells does not show it


def overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def displaced(event: dict[str, Any], units: list[Any]) -> bool:
    """True when the event is told by lines (they carry its id) and none of them is anchored within FAR seconds of it."""
    tellers = [u for u in units if u.kind == "narr" and event["id"] in (u.review.get("events") or [])]
    return bool(tellers) and not any(float(event["start"]) - FAR <= u.match_start <= float(event["end"]) + FAR for u in tellers)


def must_show(visuals: list[dict[str, Any]], ledger: list[dict[str, Any]], lo: float, hi: float,
              excluded: list[tuple[float, float]] | None = None, units: list[Any] | None = None) -> list[dict[str, Any]]:
    """The picture-only windows whose picture has to be on the screen: important (or sudden) windows that carry a must-tell
    event and are sudden, carry a "highlight" event, or carry an event that the lines in `units` tell from far away.
    -> [{"id", "start", "end", "text", "events": [event ids], "event_texts", "sudden", "why": [...]}] in the order of the
    film, clipped to [lo, hi]."""
    must = [e for e in ledger if int(e.get("importance") or 1) >= 3 and e.get("id")]
    out: list[dict[str, Any]] = []
    for v in visuals:
        if not (v.get("important") or v.get("sudden")):
            continue
        a, b = max(lo, float(v["start"])), min(hi, float(v["end"]))
        if b - a < MIN_STRETCH:
            continue
        if excluded and sum(overlap(a, b, x, y) for x, y in excluded) >= 0.5 * (b - a):
            continue
        mine = [e for e in must if overlap(a, b, float(e["start"]), float(e["end"])) >= MIN_OVERLAP]
        why = []
        if v.get("sudden"):
            why.append("sudden")
        if any(e.get("highlight") for e in mine):
            why.append("highlight")
        if units is not None and any(displaced(e, units) for e in mine):
            why.append("displaced")
        if not why:
            continue
        out.append({"id": v["id"], "start": a, "end": b, "text": str(v.get("text") or ""),
                    "events": [e["id"] for e in mine], "event_texts": [str(e.get("text") or "") for e in mine],
                    "sudden": bool(v.get("sudden")), "why": why})
    return sorted(out, key=lambda x: x["start"])


def windows(units: list[Any]) -> list[tuple[float, float]]:
    """The stretches of the film that the line-up shows (after _assign_windows). The closing words play over footage chosen
    later (closing.pin_outro), the picture of the previous episode is another file: neither counts."""
    return [(u.src_in, u.src_out) for u in units if not u.source and u.role != "outro" and u.src_out > u.src_in]


def _free(a: float, b: float, shown: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of [a, b] that none of the windows covers."""
    out: list[tuple[float, float]] = []
    t = a
    for x, y in sorted(shown):
        if y <= t:
            continue
        if x >= b:
            break
        if x > t:
            out.append((t, x))
        t = max(t, y)
    if t < b:
        out.append((t, b))
    return out


def unseen(items: list[dict[str, Any]], shown: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """The windows of `items` whose picture is not on the screen: a stretch of at least MIN_STRETCH seconds (and
    STRETCH_SHARE of the window) that no line, quote or scene shows. Each gets "from" / "to": the longest such stretch."""
    out = []
    for it in items:
        free = _free(it["start"], it["end"], shown)
        if not free:
            continue
        a, b = max(free, key=lambda x: x[1] - x[0])
        if b - a >= max(MIN_STRETCH, STRETCH_SHARE * (it["end"] - it["start"])):
            out.append({**it, "from": round(a, 2), "to": round(b, 2)})
    return out


def pick(items: list[dict[str, Any]], limit: int = MAX_ADDED) -> list[dict[str, Any]]:
    """The windows worth a line when there are more than `limit`: sudden ones first, then those that carry more events."""
    ranked = sorted(items, key=lambda x: (not x["sudden"], -len(x["events"]), x["start"]))
    return sorted(ranked[:limit], key=lambda x: x["start"])


def insert_at(units: list[Any], t: float) -> int:
    """Where a line about the film's moment t goes in the line-up: after the last line of the story whose anchor is not
    after t (the hook, the recap and the closing words come and go whatever they show)."""
    body = [k for k, u in enumerate(units) if not u.source and u.role not in ("hook", "recap", "outro")]
    before = [k for k in body if units[k].match_start <= t]
    if before:
        return before[-1] + 1
    return body[0] if body else len(units)


async def fill(writer: Any, units: list[Any], items: list[dict[str, Any]], cast: str = "") -> list[dict[str, Any]]:
    """One line for each window of `items`, written by the model from what the picture shows and the lines around it.
    -> [{"item": the window, "text": the line, "index": where it goes in `units`}]; windows without a usable line are left out."""
    if not items:
        return []
    asks = []
    for it in items:
        k = insert_at(units, it["from"])
        narr = [u for u in units if u.kind == "narr" and u.role not in ("hook", "recap", "outro")]
        prev = [u for u in narr if units.index(u) < k]
        after = [u for u in narr if units.index(u) >= k]
        what = it["text"] or "（没有描述）"
        texts = [t for t in it.get("event_texts") or [] if t]
        if texts:
            what += "（剧情上这里发生的是：" + "；".join(texts) + "）"
        asks.append({"id": it["id"], "event": what, "prev": prev[-1].text if prev else "",
                     "next": after[0].text if after else ""})
    try:
        got = await writer.write_sudden_lines(asks, cast)
    except Exception:  # noqa: BLE001 - reported as not shown
        return []
    out = []
    for it in items:
        text = VL.plain(got.get(it["id"], ""))
        lo, hi = LINE_CHARS
        if not (lo <= TP.cn_len(text) <= hi) or VL.is_meta(text):
            continue
        out.append({"item": it, "text": text, "index": insert_at(units, it["from"])})
    return out
