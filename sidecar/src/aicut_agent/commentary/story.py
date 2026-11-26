"""事件链 (story ledger): the whole story of the film / episode as a chronological list of events, built from the
dialogue and from what the vision model saw in the silent stretches, before any narration is written.

The narration is a short retelling (8 minutes of a 47 minute episode), so which events to tell is a choice; what
must not happen is that the choice leaves a hole the viewer falls into (a detective is about to arrest the heroine,
the next line has a gangster taking her away, and the car that ran the detective down is nowhere). The ledger makes
the whole chain visible to the writer, marks the events that must be told, and is checked for jumps between
neighbours; a jump is looked at again in the footage (several frames per shot) before it is accepted.

An event: {id, start, end, scene, text, importance (3 = must be told), gap, sudden, source, vid}.
The user can read and edit the ledger as text (to_text / from_text) before the narration is written."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from . import tuning
from .scenes import Scene, hms, scene_text

log = logging.getLogger("aicut.commentary.story")

CHUNK_CHARS = 9000   # scene text per extraction request
MERGE_SPAN = 10.0    # s: one narration line may tell several events only when they are this close in the film
MAX_BRIDGES = 12     # jumps that are looked at again in the footage, per film / episode


def parse_clock(v: Any) -> float | None:
    """'34:23', '1:02:03', '2093.8' or a number -> seconds."""
    if isinstance(v, (int, float)):
        return float(v)
    try:
        parts = [float(x) for x in str(v).strip().split(":")]
    except ValueError:
        return None
    if not 1 <= len(parts) <= 3:
        return None
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def scene_of(scenes: list[Scene], t: float) -> str:
    host = scenes[0].id if scenes else ""
    for sc in scenes:
        if sc.start <= t + 0.5:
            host = sc.id
        else:
            break
    return host


def chunk_ids(scenes: list[Scene], segments: list[dict[str, Any]], vis_by: dict[str, list[dict[str, Any]]],
              limit: int = CHUNK_CHARS) -> list[list[str]]:
    chunks: list[list[str]] = []
    cur: list[str] = []
    size = 0
    for sc in scenes:
        n = len(scene_text([sc], segments, visuals=vis_by))
        if cur and size + n > limit:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(sc.id)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


async def extract(writer, scenes: list[Scene], segments: list[dict[str, Any]], vis_by: dict[str, list[dict[str, Any]]],
                  cast: str = "", progress=None, until: float | None = None, storyline: str = "") -> list[dict[str, Any]]:
    """Events of the whole film, chunk by chunk (each chunk is told how the previous one ended). storyline: the whole-film
    storyline (storyline.py) every chunk is read against, so the people have the same names in every chunk."""
    by_id = {sc.id: sc for sc in scenes}
    chunks = chunk_ids(scenes, segments, vis_by)
    events: list[dict[str, Any]] = []
    for i, ids in enumerate(chunks):
        if progress:
            progress(i / max(1, len(chunks)), len(chunks))
        text = scene_text(scenes, segments, set(ids), visuals=vis_by)
        before = [f"{hms(e['start'])} {e['text']}" for e in events[-6:]]
        got = await writer.extract_events(text, before, cast, first=(i == 0), storyline=storyline)
        lo = by_id[ids[0]].start - 5
        hi = by_id[ids[-1]].end + 90
        if i == len(chunks) - 1 and until:  # the wordless ending after the last scene belongs to the last chunk
            hi = max(hi, until + 5)
        for g in got:
            t = parse_clock(g.get("t"))
            if t is None:
                sc = by_id.get(str(g.get("scene")))
                t = sc.start if sc else lo + 5
            else:  # a time outside the chunk is moved to its edge, not to the start of a scene (that scrambled the order)
                t = min(max(t, lo), hi)
            events.append({"start": float(t), "text": g["text"], "importance": g["importance"],
                           "gap": g.get("gap", ""), "sudden": False, "source": "text"})
    events.sort(key=lambda e: e["start"])
    return events


async def bridge_gaps(cfg, writer, src, events: list[dict[str, Any]], cuts: list[float] | None,
                      progress=None, seer=None) -> int:
    """Events flagged as not following from the one before are looked at in the footage between the two: several
    frames per shot, asking what happened in between. Returns the number of events found and added.

    seer: the video model of the run (video.Seer) or None. With it the clip between the two events is watched first; when
    that fails or finds nothing, the stills are looked at as without it. The times the video model reads off the clock are
    approximate (+-10 s), so they are clamped into the stretch between the two events and only order the new event
    between its neighbours."""
    from . import visuals as V
    from .media import strip_jpeg

    events.sort(key=lambda e: e["start"])
    todo = [k for k, e in enumerate(events) if e.get("gap") and k > 0][:MAX_BRIDGES]
    old_sem = asyncio.Semaphore(tuning.number(cfg, "bridge_concurrency", 2))
    done = 0

    async def work(k: int) -> list[dict[str, Any]]:
        nonlocal done
        prev, nxt = events[k - 1], events[k]
        a, b = max(prev["start"], nxt["start"] - 60.0), nxt["start"]
        found: list[dict[str, Any]] = []
        via_video = False
        if b - a >= 2.0:
            if seer is not None and seer.usable:
                try:
                    found = await seer.run("bridge", a, b - a, lambda url: writer.bridge_gap_video(
                        prev["text"], nxt["text"], nxt["gap"], url, a, b))
                    via_video = bool(found)
                except Exception as e:  # noqa: BLE001 - the stills below
                    log.warning("bridge %s by video failed: %s", hms(nxt["start"]), e)
                    seer.fell_back("bridge")
                    found = []
            if not found:
                async with old_sem:
                    wins = V.plan_windows([(a, b)], cuts)
                    if len(wins) > 6:
                        wins = wins[:3] + wins[-3:]
                    strips = []
                    for s0, s1 in wins:
                        times = V.frame_times(s0, s1, cuts)
                        img = await strip_jpeg(cfg, src, times, 256)
                        if img:
                            strips.append({"start": s0, "end": s1, "times": times, "image": img})
                    if strips:
                        try:
                            found = await writer.bridge_gap(prev["text"], nxt["text"], nxt["gap"], strips)
                        except Exception as e:  # noqa: BLE001 - the jump stays, the coverage check still sees both events
                            log.warning("bridge %s failed: %s", hms(nxt["start"]), e)
                            found = []
        out = []
        for f in found:
            t = parse_clock(f.get("t"))
            if t is None:
                continue
            if via_video:
                t = min(max(float(t), a + 0.5), b - 0.5)
            elif not a - 1 <= t <= b + 1:
                continue
            out.append({"start": float(t), "text": f["text"], "importance": 3, "gap": "", "sudden": True,
                        "source": "bridge"})
        done += 1
        if progress:
            progress(done / max(1, len(todo)), len(todo))
        return out

    added = [e for r in await asyncio.gather(*(work(k) for k in todo)) for e in r]
    events.extend(added)
    return len(added)


# What makes a picture-only beat of the showdown a highlight: somebody is killed, eaten, struck down, hurt.
HIGHLIGHT = re.compile("吞|咬|吃掉|撕|扯断|绞|勒|杀|死|毙|击毙|砍|劈|刺|捅|枪击|开枪|击中|撞飞|甩飞|抽飞|拖走|拖入|拖进|"
                       "爆炸|坠|摔|重伤|倒地|倒下|血|惨叫|尖叫")


def finalize(events: list[dict[str, Any]], scenes: list[Scene], visuals: list[dict[str, Any]],
             climax_from: float | None = None) -> list[dict[str, Any]]:
    """Adds the sudden events the vision model flagged but the extraction left out, orders the events and gives
    them ids, ends and scenes.

    climax_from: where the showdown begins. In the showdown every picture-only beat that the vision model called
    important and that tells of a kill / injury (HIGHLIGHT) is a must-tell event too, "sudden" or not: the one shot in
    which the monster swallows a man is the best second of such a film, and a short wordless beat is exactly what the
    extraction (which reads dialogue and long descriptions) skips. Those events are marked "highlight"."""
    events = sorted(events, key=lambda e: e["start"])
    for v in visuals:
        high = (climax_from is not None and v["end"] > climax_from and bool(v.get("important"))
                and bool(HIGHLIGHT.search(str(v.get("text") or ""))))
        if not v.get("sudden") and not high:
            continue
        near = [e for e in events if v["start"] - 1.5 <= e["start"] <= v["end"]]
        if near:
            for e in near:
                e["importance"] = 3
                if v.get("sudden"):
                    e["sudden"] = True
                if high:
                    e["highlight"] = True
        else:
            events.append({"start": float(v["start"]), "text": v["text"], "importance": 3, "gap": "",
                           "sudden": bool(v.get("sudden")), "source": "visual", "vid": v["id"],
                           **({"highlight": True} if high else {})})
    events.sort(key=lambda e: e["start"])
    out: list[dict[str, Any]] = []
    for e in events:  # the same thing reported twice by neighbouring chunks
        if out and abs(e["start"] - out[-1]["start"]) < 0.5 and e["text"][:8] == out[-1]["text"][:8]:
            continue
        out.append(e)
    for k, e in enumerate(out):
        e["id"] = f"E{k + 1:03d}"
        nxt = out[k + 1]["start"] if k + 1 < len(out) else e["start"] + 30.0
        e["end"] = round(max(e["start"] + 1.0, min(nxt, e["start"] + 90.0)), 2)
        e["scene"] = scene_of(scenes, e["start"])
    return out


# --- the ledger as text the user can read and edit ----------------------------------------------------------

HEADER = ("# 事件链：整集（整部）剧情按时间顺序拆成的事件。解说从这里挑着讲，★★★（重要度 3）的一个都不会漏。\n"
          "# 每行一个事件：编号 | 时间 | 重要度(1~3) | 内容。可以改内容、改重要度、删掉或新增一行（编号写 + 即可）。\n"
          "# 重要度 3 = 转折 / 真相 / 生死 / 突发意外，必须讲；2 = 推进剧情；1 = 铺垫细节。")
LINE = re.compile(r"^\s*(E\d+|\+|新)?\s*\|\s*([0-9:.]+)\s*\|\s*([1-3★]+)\s*\|\s*(\S.*?)\s*$")


def to_text(events: list[dict[str, Any]]) -> str:
    rows = [f"{e['id']} | {hms(e['start'])} | {e['importance']} | {e['text']}" for e in events]
    return HEADER + "\n" + "\n".join(rows) + "\n"


def from_text(text: str, scenes: list[Scene]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = LINE.match(line)
        if not m:
            continue
        t = parse_clock(m.group(2))
        if t is None:
            continue
        imp = m.group(3)
        importance = len(imp) if "★" in imp else int(imp[0])
        events.append({"start": float(t), "text": m.group(4), "importance": max(1, min(3, importance)),
                       "gap": "", "sudden": False, "source": "user"})
    if not events:
        raise ValueError("事件链里没有读到任何事件。每行的格式是：E012 | 34:23 | 3 | 内容")
    return finalize(events, scenes, [])


DENSE_WINDOW = 180.0   # seconds either side of an event that count as "around it"
DENSE_AT = 8           # must-tell events within that window (itself included) from which the stretch is a climax
LONG_EVENT = 70        # an event text this long is several steps: one line cannot tell it
# A fact of the story that rests on a reason (why someone does it, what the truth rests on, how a rule works) is told in two
# steps - the conclusion and its ground - or the viewer is given the conclusion and nothing to follow it with.
REASONED = re.compile(r"^\s*[【\[](?:真相|动机|规则)[】\]]")


def quotas(events: list[dict[str, Any]]) -> dict[str, int]:
    """How many lines each must-tell (importance 3) event should get: one, two in a stretch where must-tell events crowd
    together (a fight, a chase, a collapse: the process has to be told, not only its result), one more for an event that is
    described in several steps. -> {event id: lines}. `events` are ledger events or the writer's copy of them."""
    must = [e for e in events if e.get("id") and int(e.get("importance") or 1) >= 3]
    starts = [float(e["start"]) for e in must]
    out: dict[str, int] = {}
    for e, t in zip(must, starts):
        dense = sum(1 for x in starts if abs(x - t) <= DENSE_WINDOW) >= DENSE_AT
        steps = len(str(e.get("text") or e.get("event") or "")) > LONG_EVENT
        reasoned = bool(REASONED.match(str(e.get("text") or e.get("event") or "")))
        out[e["id"]] = min(3, 1 + int(dense) + int(steps) + int(reasoned))
    return out


def for_writer(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The shape the act writer reads (the dossier's event list)."""
    return [{"id": e["id"], "time": hms(e["start"]), "start": e["start"], "end": e["end"],
             "event": ("【高光】" + e["text"]) if e.get("highlight") else e["text"],
             "scenes": [e["scene"]], "evidence": "", "importance": e["importance"], "vid": e.get("vid", "")}
            for e in events]


def merged_far(spans: list[tuple[str, list[float]]]) -> list[str]:
    """Line ids that tell events further apart in the film than MERGE_SPAN (the picture cannot show both)."""
    return [uid for uid, starts in spans if len(starts) >= 2 and max(starts) - min(starts) > MERGE_SPAN + 2.0]
