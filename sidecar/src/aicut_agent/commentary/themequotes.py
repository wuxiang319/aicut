"""Original sound for the theme commentary: a few of the `quote` lines play the character's own voice.

The writer makes a `quote` line as the narrator's wording of a line someone says in the film. This module looks for the
spoken line in the transcript, near the time the line was set to ('at'), and when it is found (and is clear, short enough,
not too close to another) the line plays the film's own sound with the narrator's Chinese wording as the subtitle, instead
of the narrator's voice. The picture is then the film at that moment, so lips and voice agree.

A line that has no match stays what it was: the narrator says it.

Pure helpers (candidates, window_for, gate) are separate from the model call (pick_originals) so they can be tested alone.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

PAD_IN = 0.1          # the clip starts this long before the first word
PAD_OUT = 0.3         # and ends this long after the last
MIN_LEN, MAX_LEN = 1.0, 14.0
LOOK_BEFORE, LOOK_AFTER = 10.0, 25.0  # transcript lines around 'at' the quote may come from
MAX_CANDIDATES = 20
MERGE_GAP = 0.9       # lines this close belong to one utterance
MIN_LINE_GAP = 2      # lines between two original-sound lines (at least: one narration line between them)
BATCH = 6


def max_originals(target_minutes: float) -> int:
    """The film's own voice is stronger than the narrator's retelling: wherever a quote can be heard it is played. A generous
    budget (about 2 per minute of the commentary, between 8 and 40); the quotes the writer wrote and the clear ones found
    decide how many there really are."""
    return max(8, min(40, int(round(target_minutes * 2.0))))


def candidates(at: float, segments: list[dict[str, Any]], lo: float, hi: float,
               limit: int = MAX_CANDIDATES) -> list[int]:
    """Indexes of the transcript lines around `at` the quote may come from (nearest first, then in time order)."""
    near = [i for i, s in enumerate(segments)
            if s["end"] > max(lo, at - LOOK_BEFORE) and s["start"] < min(hi, at + LOOK_AFTER)
            and len(str(s.get("text") or "").strip()) >= 2]
    near.sort(key=lambda i: abs(segments[i]["start"] - at))
    return sorted(near[:limit])


def parse_pick(value: Any, allowed: list[int]) -> list[int]:
    """'3' or '3-4' (positions in the candidate list shown to the model, 1-based) -> transcript indexes."""
    if value is None:
        return []
    text = str(value).strip().replace("～", "-").replace("~", "-").replace("到", "-").replace("–", "-")
    if not text or text.lower() in ("none", "null", "无", "没有"):
        return []
    try:
        if "-" in text:
            a, b = (int(x) for x in text.split("-", 1))
        else:
            a = b = int(text)
    except ValueError:
        return []
    if a > b or a < 1 or b > len(allowed) or b - a > 3:
        return []
    picked = allowed[a - 1:b]
    return picked if all(y == x + 1 for x, y in zip(picked, picked[1:])) else []


def window_for(idx: list[int], segments: list[dict[str, Any]], start: float, cutoff: float) -> tuple[float, float] | None:
    """The clip for the transcript lines idx (consecutive): from just before the first word to just after the last. None when
    it is too short or too long, or the lines are far apart (not one utterance)."""
    if not idx:
        return None
    for a, b in zip(idx, idx[1:]):
        if segments[b]["start"] - segments[a]["end"] > MERGE_GAP:
            return None
    t0 = max(start, segments[idx[0]]["start"] - PAD_IN)
    t1 = segments[idx[-1]]["end"] + PAD_OUT
    nxt = idx[-1] + 1
    if nxt < len(segments) and segments[nxt]["start"] < t1:   # a fast talker: stop before the next voice
        t1 = max(segments[idx[-1]]["end"] + 0.05, segments[nxt]["start"] - 0.03)
    t1 = min(t1, cutoff - 0.5)
    if not MIN_LEN <= t1 - t0 <= MAX_LEN:
        return None
    return round(t0, 3), round(t1, 3)


def gate(picks: list[dict[str, Any]], max_n: int, min_line_gap: int = MIN_LINE_GAP) -> tuple[list[dict[str, Any]], list[str]]:
    """picks: [{line (index among the lines), id, start, end, conf}] in script order. Keeps at most max_n, the sure ones
    first; two kept ones are at least min_line_gap lines apart and their stretches of the film do not overlap.
    Returns (kept in script order, notes)."""
    notes: list[str] = []
    kept: list[dict[str, Any]] = []
    for p in sorted(picks, key=lambda p: (0 if p.get("conf") == "high" else 1, p["line"])):
        if len(kept) >= max_n:
            notes.append(f"{p['id']} 超出原声名额")
            continue
        if any(abs(p["line"] - k["line"]) < min_line_gap for k in kept):
            notes.append(f"{p['id']} 和另一条原声离得太近")
            continue
        if any(p["start"] < k["end"] and k["start"] < p["end"] for k in kept):
            notes.append(f"{p['id']} 和另一条原声取自同一段画面")
            continue
        kept.append(p)
    return sorted(kept, key=lambda p: p["line"]), notes


def _mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


SYSTEM = ("你是影视解说的剪辑师，要把解说稿里“念角色原话”的句子，对到片中角色真正说这句话的那一刻，用原片的声音播出来。只输出 JSON。")


def _prompt(items: list[dict[str, Any]], lang: str) -> str:
    blocks = []
    for it in items:
        rows = "\n".join(f"  {k + 1}. [{_mmss(s['start'])}~{_mmss(s['end'])}] {s['text'].strip()}"
                         for k, s in enumerate(it["segs"]))
        blocks.append(f"{it['id']}｜解说稿里的写法：{it['text']}\n  （该句配的画面大约在 {_mmss(it['at'])}）\n{rows}")
    return f"""下面每一项是解说稿里的一句“角色原话”（已经翻成了中文），后面是原片这一带的台词转写（原文语言：{lang or '未知'}，带时间）。
请判断每一句原话是不是其中某一句（或紧挨着的两三句）台词的意思，是的话选出来。

要求：
- 只有意思确实对得上才选，对不上、拿不准、台词转写看起来是别的话，就写 null；宁可不选，也不要选错；
- 一个人连着说的两三句可以写成范围，如 "2-3"，只能是编号连续的行；
- conf 写 high（意思完全一致，角色说得清楚完整）或 low（大意相同，或只覆盖了一部分）。

{chr(10).join(blocks)}

输出 JSON：{{"L012": {{"pick": "2", "conf": "high"}}, "L020": {{"pick": null, "conf": "low"}}}}"""


async def pick_originals(writer, lines: list[Any], segments: list[dict[str, Any]], start: float, cutoff: float,
                         language: str, progress=None) -> dict[str, dict[str, Any]]:
    """lines: objects with .id .text .type .at .role. Returns {line id: {start, end, conf, heard, segs}} for the quote lines
    whose spoken original was found (before the gate)."""
    todo = []
    for k, ln in enumerate(lines):
        if ln.type != "quote":
            continue
        idx = candidates(ln.at, segments, start, cutoff)
        if idx:
            todo.append({"id": ln.id, "line": k, "text": ln.text, "at": ln.at, "idx": idx,
                         "segs": [segments[i] for i in idx]})
    found: dict[str, dict[str, Any]] = {}
    for b0 in range(0, len(todo), BATCH):
        batch = todo[b0:b0 + BATCH]
        if progress:
            progress(b0, len(todo))
        data = await writer.ask_json(SYSTEM, _prompt(batch, language), max_tokens=1500, temperature=0.1)
        data = data if isinstance(data, dict) else {}
        for it in batch:
            ans = data.get(it["id"])
            if not isinstance(ans, dict):
                continue
            idx = parse_pick(ans.get("pick"), it["idx"])
            win = window_for(idx, segments, start, cutoff)
            if win:
                found[it["id"]] = {"line": it["line"], "start": win[0], "end": win[1],
                                   "conf": "high" if ans.get("conf") == "high" else "low",
                                   "heard": " ".join(segments[i]["text"].strip() for i in idx), "segments": idx}
    return found


def as_quote(id_: str, found: dict[str, Any]) -> SimpleNamespace:
    """The object checks.verify_quotes wants (.id .anchor .match_start .quote_end)."""
    return SimpleNamespace(id=id_, anchor=found["heard"], match_start=found["start"] + PAD_IN,
                           quote_end=found["end"] - PAD_OUT)
