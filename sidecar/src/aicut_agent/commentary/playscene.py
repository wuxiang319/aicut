"""高潮留白段 (play-through scenes): the narrator stops and the film plays by itself, with its own sound.

A commentary that talks over every second of the film loses its best moments: a confession, a breakdown, a farewell is
stronger in the actors' voices than in any retelling. A play-through scene is a stretch of 15~40 seconds that the film
tells without the narrator. The narrator's last line before it sets it up, the first line after it takes up what it
left behind; the music is turned off while it plays; its dialogue is shown as Chinese subtitles.

This module chooses the stretches and prepares what the two commentary modes (story.py based `pipeline.py` and
`theme.py`) need to build them. The pure helpers (candidates, choose, snap, note_for) need no model; `plan` asks the
model only to choose among the candidates and to say how the narrator leads in and out.

A scene is a plain dict (so it can be cached as JSON):
    {id, start, end, events: [event ids], event_texts, why, lead_in, after, score, wordless, subs: [{start, end, text}]}
`subs` are in the film's own clock; the builders shift them to the timeline.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Awaitable, Callable
from typing import Any

from ..subtitles import segments_to_cues
from .scenes import hms

MIN_SEC = 15.0
MAX_SEC = 40.0
MIN_GAP = 150.0           # seconds of film between two scenes
PAD_IN = 0.15             # the scene starts this long before the first word
PAD_OUT = 0.35            # and ends this long after the last
BLOCK_GAP = 3.5           # speech lines closer than this belong to one exchange
CUT_BACK, CUT_FWD = 1.5, 1.5   # how far an edge may move to land on a hard cut
EDGE_FRACTION = 0.08      # no scene in the first 8% of the story (the cold open lives there)
MAX_CANDS = 10
MAX_SCENES = 6
MAX_SHARE = 0.4           # the scenes may take at most this share of the target length
DUCK_DB = 40.0            # the music under a scene: practically off
MAX_GAIN_DB = 12.0        # the film's own sound is brought to the voice's level, but never by more than this (the dialogue of a
                          # film is mixed 10~15 dB under a narrator's voice: 6 dB left a scene that plays by itself 5 dB too quiet)
PEAK_CEILING_DB = -1.5    # ... and never so far that its loudest moment goes over this (dBFS): no clipping, whatever the gain
EVENT_WEIGHT = {3: 3.0, 2: 1.0, 1: 0.2}
MIN_CUE_SEC = 1.0         # a subtitle of a scene stays up at least this long (when the next one leaves room)
CLIMAX_OVERRUN = 12.0     # a scene may run this far past max_sec when it has to hold an important event to its end
SAME_START = 1.0          # events that start within this of each other begin together: the first one has no time of its own
WHOLE_EVENT_MARGIN = 2.0  # an important event that starts less than this before the end of a stretch is not "cut off"
TAIL_CUT_FWD = 6.0        # an end that had to move forward may go this far on to land on a hard cut
CLOSURE_ROUNDS = 2        # how many times the picture after a scene is looked at to see whether the scene was cut short
CLOSURE_AFTER = (1.5, 4.0, 7.0, 10.0)   # seconds after the end of a scene that are shown to the vision model
CLOSURE_LAND = 4.0        # the extended end moves on to a hard cut at most this far past the last frame of the action


def match_gain(voice_lufs: float, clip_lufs: float | None, peak_db: float | None, top: float) -> float:
    """dB to put on a clip of the film's own sound: its loudness brought to the narrator's, at most `top` louder (or 6 quieter),
    and not so loud that its peak (dBFS, before the gain) passes PEAK_CEILING_DB. 0 for a clip whose loudness is not known."""
    if clip_lufs is None:
        return 0.0
    gain = max(-6.0, min(top, voice_lufs - clip_lufs))
    if peak_db is not None:
        gain = min(gain, PEAK_CEILING_DB - peak_db)
    return round(gain, 1)


# ------------------------------------------------------------------------------------------------ settings

def parse_count(value: Any) -> int | None:
    """None = automatic; 0 = off; n = at most n scenes."""
    if value is None or isinstance(value, bool):
        return None if value in (None, True) else 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip().lower()
    if text in ("", "auto", "自动"):
        return None
    if text in ("off", "none", "no", "false", "关", "关闭", "不要"):
        return 0
    try:
        return max(0, int(float(text)))
    except ValueError:
        return None


def _num(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def settings(p: dict[str, Any], cfg: Any) -> dict[str, Any]:
    """The play-scene settings of a run: the parameter of the call wins, then the setting 一键解说 > 留白段."""
    def conf(key: str) -> Any:
        try:
            v = cfg.get("commentary", key)
        except (KeyError, StopIteration):
            return None
        return None if v in (None, "") else v

    raw = p.get("play_scenes")
    count = parse_count(raw) if raw is not None else parse_count(conf("play_scenes"))
    max_sec = _num(p.get("play_max_sec") or conf("play_max_sec"), MAX_SEC, 10.0, 90.0)
    min_sec = min(_num(conf("play_min_sec"), MIN_SEC, 6.0, 60.0), max_sec - 3.0)
    gap = _num(conf("play_gap_sec"), MIN_GAP, 30.0, 900.0)
    return {"play_scenes": count, "play_min_sec": min_sec, "play_max_sec": max_sec, "play_gap_sec": gap}


def count_for(target_min: float, setting: int | None) -> int:
    """How many scenes a commentary of this length gets: the setting, or about one for every seven minutes."""
    if setting is not None:
        return min(MAX_SCENES, max(0, int(setting)))
    if target_min < 5:
        return 0
    return max(1, min(4, int(round(target_min / 7.0))))


def seconds_of(scenes: list[dict[str, Any]]) -> float:
    return sum(float(s["end"]) - float(s["start"]) for s in scenes)


# ------------------------------------------------------------------------------------------------ text helpers

def seg_text(seg: dict[str, Any]) -> str:
    """The Chinese subtitle of a transcript line when the film has one (the OCR'd hard subtitle), else the line itself."""
    return str(seg.get("zh") or seg.get("text") or "").strip()


def is_chinese(text: str) -> bool:
    """False for Korean (Hangul), Japanese (kana), English and the like - anything that needs translating. Only the letters
    count: digits and punctuation alone need no translation."""
    letters = [ch for ch in (text or "") if ch.isalpha()]
    if not letters:
        return True
    cjk = sum(1 for ch in letters if "\u3400" <= ch <= "\u9fff")
    return cjk / len(letters) >= 0.7


def _event(e: dict[str, Any]) -> dict[str, Any]:
    start = float(e["start"])
    end = float(e.get("end") or start)
    if end <= start:
        end = start + 3.0
    return {"id": str(e.get("id") or ""), "start": start, "end": min(end, start + 60.0),
            "imp": int(e.get("importance") or 1), "text": str(e.get("text") or e.get("event") or "").strip(),
            "hot": bool(e.get("sudden") or e.get("highlight"))}


def _true_ends(evs: list[dict[str, Any]]) -> None:
    """The ledger gives an event the time up to the next event. Two events that begin together (a reveal and its "truth"
    entry, both at 01:54:16) leave the first one a second long, which made a stretch built on the events before it
    stop right at the start of the action. An event owns the time up to the next event that begins later."""
    for k, e in enumerate(evs):
        j = k + 1
        while j < len(evs) and evs[j]["start"] <= e["start"] + SAME_START:
            j += 1
        if j < len(evs):
            e["end"] = max(e["end"], min(evs[j]["start"], e["start"] + 60.0))


# ------------------------------------------------------------------------------------------------ candidates

def _overlap(a: float, b: float, ranges) -> float:
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in ranges)


def build_candidates(events: list[dict[str, Any]], segments: list[dict[str, Any]], cuts: list[float], start: float,
                     cutoff: float, *, min_sec: float = MIN_SEC, max_sec: float = MAX_SEC,
                     avoid: list[tuple[float, float]] | None = None, reveal: str = "",
                     limit: int = MAX_CANDS) -> list[dict[str, Any]]:
    """Stretches of the film that could play by themselves, best first, none overlapping another.

    A stretch is a run of speech lines (an exchange: lines at most BLOCK_GAP apart) cut to between min_sec and max_sec on
    line boundaries, or - where the film is silent but something important happens - the stretch around that event.
    Its score is the weight of the events it holds (the story's turns count most, the core reveal counts a lot more),
    how much of it is speech, and a small bonus for length."""
    avoid = list(avoid or [])
    evs = sorted((_event(e) for e in events if e.get("start") is not None), key=lambda e: e["start"])
    _true_ends(evs)
    ev_starts = [e["start"] for e in evs]
    segs = sorted((s for s in segments if seg_text(s) and s["end"] > start and s["start"] < cutoff), key=lambda s: s["start"])
    seg_starts = [s["start"] for s in segs]
    cuts = sorted(cuts or [])
    lo, hi = float(start), float(cutoff) - 0.5
    span = max(1.0, hi - lo)

    def speech(a: float, b: float) -> float:
        k = max(0, bisect_left(seg_starts, a - 60.0))
        total = 0.0
        while k < len(segs) and segs[k]["start"] < b:
            total += max(0.0, min(b, segs[k]["end"]) - max(a, segs[k]["start"]))
            k += 1
        return total

    def speech_in(a: float, b: float) -> bool:
        k = max(0, bisect_left(seg_starts, a - 60.0))
        while k < len(segs) and segs[k]["start"] < b:
            if segs[k]["end"] > a:
                return True
            k += 1
        return False

    def snap(a: float, b: float) -> tuple[float, float]:
        """Start and end move to a hard cut close by, unless that would take in the edge of a line being spoken."""
        if cuts:
            k = bisect_right(cuts, a + 0.2) - 1
            if k >= 0 and a - CUT_BACK <= cuts[k] <= a + 0.2 and not speech_in(cuts[k], a):
                a = cuts[k]
            k = bisect_left(cuts, b - 0.2)
            if k < len(cuts) and b - 0.2 <= cuts[k] <= b + CUT_FWD and not speech_in(b, cuts[k]):
                b = cuts[k]
        return max(lo, a), min(hi, b)

    def settle(a: float, b: float) -> tuple[float, bool, bool]:
        """The end of a stretch must not cut an important event off: an event of weight 3 that begins inside the stretch
        (not in its last WHOLE_EVENT_MARGIN seconds) is held to its end, however long that is, up to max_sec +
        CLIMAX_OVERRUN. The new end moves on to the next hard cut, as far as that is still inside the limit.
        -> (end, extended, incomplete): incomplete = the limit was reached and an event is still running."""
        limit = min(hi, a + max_sec + CLIMAX_OVERRUN)
        end = b
        for _ in range(4):      # holding one event can take in the start of the next one
            need = end
            k = bisect_left(ev_starts, a - 1.0)
            while k < len(evs) and evs[k]["start"] < end - WHOLE_EVENT_MARGIN:
                e = evs[k]
                k += 1
                if e["imp"] >= 3 and e["start"] >= a - 0.5 and e["end"] > need:
                    need = e["end"]
            if need <= end + 0.05:
                break
            end = min(need, limit)
            if end >= limit:
                break
        if end <= b + 0.05:
            return b, False, False
        incomplete = any(e["imp"] >= 3 and a - 0.5 <= e["start"] < end - WHOLE_EVENT_MARGIN and e["end"] > end + 0.5
                         for e in evs[max(0, bisect_left(ev_starts, a - 1.0)):bisect_left(ev_starts, end)])
        if cuts and not incomplete:
            k = bisect_left(cuts, end - 0.2)
            if k < len(cuts) and cuts[k] <= min(limit, end + TAIL_CUT_FWD):
                end = cuts[k]
        return end, True, incomplete

    raw: list[tuple[float, float, bool, float]] = []     # (start, end, wordless, bonus for starting / ending at a pause)
    n = len(segs)
    for i in range(n):
        first = i == 0 or segs[i]["start"] - segs[i - 1]["end"] > BLOCK_GAP
        a = segs[i]["start"] - PAD_IN
        last_len = 0.0
        j = i
        while j < n and (j == i or segs[j]["start"] - segs[j - 1]["end"] <= BLOCK_GAP):
            b = segs[j]["end"] + PAD_OUT
            if b - a > max_sec:
                break
            last_len = b - a
            if last_len >= min_sec:
                before = segs[i]["start"] - segs[i - 1]["end"] if i else 5.0
                after = segs[j + 1]["start"] - segs[j]["end"] if j + 1 < n else 5.0
                raw.append((a, b, False, (0.6 if before >= 1.2 else 0.0) + (0.6 if after >= 1.2 else 0.0)))
            j += 1
        if first and 0 < last_len < min_sec:    # a short exchange: a breath of picture before and after it
            b = segs[j - 1]["end"] + PAD_OUT
            need = min_sec - (b - a)
            prev_end = segs[i - 1]["end"] + 0.4 if i else lo
            next_start = segs[j]["start"] - 0.4 if j < n else hi
            a2 = max(prev_end, a - need * 0.4, lo)
            b2 = min(next_start, b + need * 0.6 + (need * 0.4 - (a - a2)), hi)
            if b2 - a2 >= 0.85 * min_sec:
                raw.append((a2, b2, False, 1.2))
    for e in evs:       # the important moments the film shows without words
        if e["imp"] < 3:
            continue
        a = max(lo, e["start"] - 1.0)
        b = min(hi, a + max(min_sec, min(max_sec, e["end"] - e["start"] + 8.0)))
        if b - a >= min_sec and speech(a, b) / (b - a) <= 0.3:
            raw.append((a, b, True, 0.0))

    scored: list[dict[str, Any]] = []
    for a, b, wordless, bonus in raw:
        a, b = snap(a, b)
        b, extended, incomplete = settle(a, b)
        length = b - a
        if length < min_sec * 0.85 or length > max_sec + 1.5 + (CLIMAX_OVERRUN if extended else 0.0):
            continue
        if avoid and _overlap(a, b, avoid) > 1.0:
            continue
        score, ids, texts = 0.0, [], []
        k = bisect_left(ev_starts, a - 60.0)
        while k < len(evs) and evs[k]["start"] < b:
            e = evs[k]
            k += 1
            ov = min(b, e["end"]) - max(a, e["start"])
            if ov <= 0 or (ov < 1.0 and not a <= e["start"] <= b):
                continue
            score += EVENT_WEIGHT.get(e["imp"], 0.2) + (1.0 if e["hot"] else 0.0)
            if reveal and e["id"] == reveal:
                score += 4.0
            if e["imp"] >= 2:
                ids.append(e["id"])
                texts.append(e["text"][:60])
        if not ids:
            continue
        sp = speech(a, b)
        density = sp / length
        score += -0.5 if wordless else 2.0 * density
        score += bonus + 0.5 * (length - min_sec) / max(1.0, max_sec - min_sec)
        if a < lo + EDGE_FRACTION * span:
            score -= 2.0
        if incomplete:      # still cut in the middle of an important event even at the longest allowed length
            score -= 3.0
        scored.append({"start": round(a, 2), "end": round(b, 2), "score": round(score, 2), "events": ids,
                       "event_texts": texts[:3], "speech": round(density, 2), "wordless": wordless,
                       "extended": extended, "incomplete": incomplete})
    scored.sort(key=lambda c: -c["score"])
    out: list[dict[str, Any]] = []
    for c in scored:
        if any(c["start"] < o["end"] and o["start"] < c["end"] for o in out):
            continue
        out.append(c)
        if len(out) >= limit:
            break
    for k, c in enumerate(out, 1):
        c["id"] = f"C{k}"
        c["lines"] = _preview(segs, seg_starts, c["start"], c["end"])
    return out


def _preview(segs: list[dict[str, Any]], seg_starts: list[float], a: float, b: float, n: int = 4) -> list[str]:
    k = bisect_left(seg_starts, a - 1.0)
    lines = []
    while k < len(segs) and segs[k]["start"] < b:
        lines.append(seg_text(segs[k])[:30])
        k += 1
    if len(lines) > n:
        lines = lines[:2] + ["…"] + lines[-(n - 2):]
    return lines


def choose(cands: list[dict[str, Any]], n: int, min_gap: float, prefer: list[str] | None = None) -> list[dict[str, Any]]:
    """At most n of the candidates, `prefer` (ids, in the order given) first and then by score; two chosen ones are at
    least min_gap seconds apart (end of one to start of the next). Returned in film order."""
    by_id = {c["id"]: c for c in cands}
    order = [by_id[i] for i in (prefer or []) if i in by_id]
    order += [c for c in sorted(cands, key=lambda c: -c["score"]) if c not in order]
    kept: list[dict[str, Any]] = []
    for c in order:
        if len(kept) >= n:
            break
        if any(c["start"] < k["end"] + min_gap and k["start"] < c["end"] + min_gap for k in kept):
            continue
        kept.append(c)
    return sorted(kept, key=lambda c: c["start"])


# ------------------------------------------------------------------------------------------------ the model's part

SYSTEM = "你是影视解说的剪辑师，要决定全片哪几段交给原片自己讲。只输出 JSON。"


def _clip_text(c: dict[str, Any]) -> str:
    what = "；".join(c.get("event_texts") or []) or "（事件链里没有描述）"
    lines = " / ".join(f"「{x}」" for x in c.get("lines") or []) or "（几乎没有台词）"
    flag = ("⚠末尾仍在重要事件中途被截断，慎选｜" if c.get("incomplete")
            else "已延长到把末尾的重要事件完整放完｜" if c.get("extended") else "")
    return (f"{c['id']}｜{hms(c['start'])}–{hms(c['end'])}（{round(c['end'] - c['start'])} 秒）｜"
            f"{'几乎没有台词｜' if c.get('wordless') else ''}{flag}事件：{what}｜台词：{lines}")


def _pick_prompt(cands: list[dict[str, Any]], thesis: str, n: int) -> str:
    rows = "\n".join(_clip_text(c) for c in cands)
    return f"""下面是一部电影里{len(cands)}段适合“不加解说、让原片带原声连续播放”的候选。
解说的主旨：{thesis or '（未指定）'}

候选（编号｜起止时间｜事件｜台词）：
{rows}

请选出至多 {n} 段（宁少勿滥，可以更少）：
- 选演员自己演出来的高潮：摊牌、告白、崩溃、诀别、真相揭开、情绪最满的一场戏，让观众听到角色自己的声音比任何转述都有力；
- 这段要能独立成立：观众不需要解说中途解释就看得懂；只是交代背景、讲规则的段落不要选；
- 这段必须把这场戏演完：结尾要停在结果上（牌翻开了、谁倒下了、人走出了门），不要停在动作进行到一半；标了⚠的不要选；
- 和主旨最贴的优先；几段之间在全片里相隔要远，不要挤在一起；
- 每段写两句话给解说员：lead_in = 它之前最后一句解说该铺垫什么（只铺垫处境和悬念，不预告台词内容，≤30 字）；
  after = 它之后第一句解说该接什么（接结果或人物的反应，≤30 字）。

输出 JSON：{{"picks": [{{"id": "C3", "lead_in": "…", "after": "…", "why": "…"}}]}}"""


async def ask_pick(writer: Any, cands: list[dict[str, Any]], thesis: str, n: int) -> list[dict[str, Any]]:
    data = await writer.ask_json(SYSTEM, _pick_prompt(cands, thesis, n), max_tokens=2000, temperature=0.3)
    picks = data.get("picks") if isinstance(data, dict) else data
    return [p for p in (picks or []) if isinstance(p, dict) and p.get("id")]


async def _translate(writer: Any, texts: list[str], max_chars: int) -> list[str] | None:
    numbered = "\n".join(f"{k + 1}. {t.strip()}" for k, t in enumerate(texts))
    user = (f"把下面 {len(texts)} 条电影台词译成自然、口语化的中文字幕，每条不超过 {max_chars + 6} 个字，条数和顺序不变，"
            f"保留说话的语气；不要加引号、编号或说话人名。\n{numbered}\n输出 JSON：{{\"lines\": [\"…\"]}}")
    data = await writer.ask_json("你是电影字幕翻译。只输出 JSON。", user, max_tokens=2500, temperature=0.2)
    lines = data.get("lines") if isinstance(data, dict) else data
    if not isinstance(lines, list) or len(lines) != len(texts):
        return None
    return [str(x).strip() for x in lines]


async def scene_subs(writer: Any, scene: dict[str, Any], segments: list[dict[str, Any]],
                     max_chars: int = 18) -> tuple[list[dict[str, Any]], str]:
    """The dialogue of a scene as Chinese subtitle cues in the film's clock. Lines that are not Chinese are translated in
    one call; when that fails they are left out and the note says so."""
    a, b = float(scene["start"]), float(scene["end"])
    segs = [s for s in segments if seg_text(s) and a <= (s["start"] + s["end"]) / 2 <= b]
    segs.sort(key=lambda s: s["start"])
    texts = [seg_text(s) for s in segs]
    note = ""
    need = [i for i, t in enumerate(texts) if not is_chinese(t)]
    if need:
        done: list[str] | None = None
        if writer is not None:
            try:
                done = await _translate(writer, [texts[i] for i in need], max_chars)
            except Exception as e:  # noqa: BLE001 - the scene plays without those subtitles
                note = f"对白翻译失败：{str(e)[:80]}"
        if done is None:
            note = note or "对白翻译结果条数不对"
            for i in need:
                texts[i] = ""
        else:
            for i, t in zip(need, done):
                texts[i] = t
    cues: list[dict[str, Any]] = []
    for s, t in zip(segs, texts):
        if not t.strip():
            continue
        x, y = max(float(s["start"]), a), min(float(s["end"]), b)
        if y - x < 0.2:
            continue
        # a line of the film's own subtitles can hold several ("明天我会死 / 大家都是…"): each is shown on its own,
        # the time shared by length
        parts = [p.strip() for p in re.split(r"\s+[/／]\s+", t) if p.strip()] or [t]
        weights = [max(1.0, float(len(p))) for p in parts]
        cur = x
        for p, w in zip(parts, weights):
            nxt = cur + (y - x) * w / sum(weights)
            for c in segments_to_cues([{"start": cur, "end": nxt, "text": p}], max_chars):
                cues.append({"start": round(c["start"], 3), "end": round(c["end"], 3), "text": c["text"]})
            cur = nxt
    # a cue that is gone before it can be read stays up a little longer, as far as the next one allows
    for k, c in enumerate(cues):
        limit = cues[k + 1]["start"] - 0.05 if k + 1 < len(cues) else b
        if c["end"] - c["start"] < MIN_CUE_SEC:
            c["end"] = round(max(c["end"], min(c["start"] + MIN_CUE_SEC, limit)), 3)
    return cues, note


def _closure_prompt(what: str, times: list[float], end: float) -> str:
    rows = "\n".join(f"第 {k} 帧：片段结束后 {t - end:+.1f} 秒" if k > 1 else f"第 1 帧：片段的最后一秒（结束前 {end - t:.1f} 秒）"
                     for k, t in enumerate(times, 1))
    return (f"一段电影要不加解说、原样连续播放。它讲的是：{what or '一场戏'}。\n"
            f"下面按时间顺序给出 {len(times)} 帧：第 1 帧是这段的最后一秒，后面是这段结束之后紧接着的画面。\n{rows}\n\n"
            "请判断这段是不是在这场戏演完之前就被截断了：\n"
            "- 戏里的关键动作、揭示和结果（例如：几张牌要全部翻开、枪响之后要看到结果、对峙要看到谁让步、人要走出门）"
            "在第 1 帧时是否已经全部交代清楚？\n"
            "- 如果第 1 帧时还在动作中间，或者后面的帧里还有同一场戏、同一个动作的关键镜头（例如接着翻开下一张牌、"
            "对方的反应、动作的结果），找出后面最后一个仍然属于这个动作的帧。\n"
            "- 只有同一场戏里这个动作的延续才算；换了场景、转到了另一件事、只是情绪余波和闲聊，都不算，不要为了“更完整”随意延长。\n"
            "- 拿不准时判 complete=true。\n"
            '只输出 JSON：{"complete": true, "last_frame": 1, "why": "…（20 字以内，写你看到了什么）"}；'
            f"complete=false 时 last_frame 写 2~{len(times)} 之间的帧序号。")


async def close_scene(writer: Any, grab: Callable[[float], Awaitable[str | None]], scene: dict[str, Any],
                      cuts: list[float], *, hi: float, limit: float,
                      avoid: list[tuple[float, float]] | None = None) -> dict[str, Any]:
    """Looks at the picture right after a scene and moves its end on while the film is still in the middle of the action
    the scene is about (the second card that was never turned, the shot that was fired but has no result yet). The end
    moves at most CLOSURE_ROUNDS times and never past `limit`, `hi` or a range in `avoid`. Without frames or when the
    model fails the scene stays as it is. -> {"end": new end, "checked": rounds looked, "moved": seconds, "why": last note}"""
    out: dict[str, Any] = {"end": float(scene["end"]), "checked": 0, "moved": 0.0, "why": ""}
    what = "；".join(scene.get("event_texts") or [])
    for _ in range(CLOSURE_ROUNDS):
        end = out["end"]
        times = [max(float(scene["start"]), end - 1.0)] + [end + d for d in CLOSURE_AFTER if end + d <= hi]
        if len(times) < 2 or end >= limit - 0.5:
            break
        try:
            shots = [(t, await grab(t)) for t in times]
            shots = [(t, img) for t, img in shots if img]
            if len(shots) < 2 or shots[0][0] != times[0]:
                break
            content: list[dict[str, Any]] = [{"type": "text", "text": _closure_prompt(what, [t for t, _ in shots], end)}]
            for k, (_, img) in enumerate(shots, 1):
                content.append({"type": "text", "text": f"第 {k} 帧"})
                content.append({"type": "image_url", "image_url": {"url": img}})
            data = await writer.ask_json("你是严谨的影视剪辑审片员，检查原声片段有没有把一场戏演完。只输出 JSON。", content,
                                         vision=True)
        except Exception as e:  # noqa: BLE001 - the scene stays as the candidates made it
            out["why"] = f"收尾检查失败：{str(e)[:80]}"
            break
        out["checked"] += 1
        if not isinstance(data, dict):
            break
        out["why"] = str(data.get("why") or "")[:60]
        try:
            last = int(data.get("last_frame") or 1)
        except (TypeError, ValueError):
            last = 1
        if data.get("complete") is not False or not 2 <= last <= len(shots):
            break
        new_end = shots[last - 1][0] + 0.5
        k = bisect_left(cuts, new_end - 0.2)
        if k < len(cuts) and cuts[k] <= new_end + CLOSURE_LAND:
            new_end = cuts[k]
        new_end = min(new_end, limit, hi)
        if new_end <= end + 0.5:
            break
        if avoid and _overlap(float(scene["start"]), new_end, avoid) > 1.0:
            out["why"] = (out["why"] + "；延长会碰到不能占用的片段，未延长").strip("；")
            break
        out["moved"] = round(out["moved"] + new_end - end, 2)
        out["end"] = round(new_end, 2)
    return out


async def plan(writer: Any, events: list[dict[str, Any]], segments: list[dict[str, Any]], cuts: list[float],
               start: float, cutoff: float, *, n: int, thesis: str = "", min_sec: float = MIN_SEC,
               max_sec: float = MAX_SEC, min_gap: float = MIN_GAP, avoid: list[tuple[float, float]] | None = None,
               reveal: str = "", max_chars: int = 18,
               grab: Callable[[float], Awaitable[str | None]] | None = None) -> dict[str, Any]:
    """-> {"scenes": [scene dicts with subs], "info": {...}}. Never raises for the model's sake: when the model fails the
    best-scoring candidates are used. grab(t) -> a data: URL of the film's frame at t: with it (and a model) the end of
    every chosen scene is checked against the picture that follows it (close_scene)."""
    info: dict[str, Any] = {"wanted": n, "candidates": 0}
    cands = build_candidates(events, segments, cuts, start, cutoff, min_sec=min_sec, max_sec=max_sec, avoid=avoid,
                             reveal=reveal)
    info["candidates"] = len(cands)
    if n <= 0 or not cands:
        return {"scenes": [], "info": info}
    notes: dict[str, dict[str, Any]] = {}
    prefer: list[str] = []
    if writer is not None:
        try:
            for p in await ask_pick(writer, cands, thesis, n):
                cid = str(p.get("id")).strip()
                if cid not in notes:
                    notes[cid] = {k: str(p.get(k) or "").strip()[:60] for k in ("lead_in", "after", "why")}
                    prefer.append(cid)
        except Exception as e:  # noqa: BLE001 - by score
            info["pick_error"] = str(e)[:160]
    chosen = choose([c for c in cands if c["id"] in notes], n, min_gap, prefer) if notes else []
    if not chosen:
        info["by_score"] = True
        chosen = choose(cands, n, min_gap)
    scenes: list[dict[str, Any]] = []
    for k, c in enumerate(chosen, 1):
        nt = notes.get(c["id"], {})
        sc = {"id": f"P{k}", "start": c["start"], "end": c["end"], "events": c["events"], "event_texts": c["event_texts"],
              "why": nt.get("why", ""), "lead_in": nt.get("lead_in", ""), "after": nt.get("after", ""),
              "score": c["score"], "wordless": c["wordless"]}
        if c.get("extended"):
            sc["extended"] = True
        if c.get("incomplete"):
            sc["incomplete"] = True
        if grab is not None and writer is not None:
            others = [(float(o["start"]), float(o["end"])) for o in chosen if o is not c]
            cl = await close_scene(writer, grab, sc, cuts, hi=float(cutoff) - 0.5,
                                   limit=min(float(cutoff) - 0.5, float(sc["start"]) + max_sec + CLIMAX_OVERRUN),
                                   avoid=list(avoid or []) + [(a - min_gap, b + min_gap) for a, b in others])
            sc["closure"] = {k2: v for k2, v in cl.items() if k2 != "end"}
            if cl["moved"] > 0:
                sc["end"] = cl["end"]
                sc["extended"] = True
                sc.pop("incomplete", None)
        sc["subs"], note = await scene_subs(writer, sc, segments, max_chars)
        if note:
            sc["sub_note"] = note
        scenes.append(sc)
    return {"scenes": scenes, "info": info}


# ------------------------------------------------------------------------------------------------ for the builders

def inside(t: float, scenes: list[dict[str, Any]], pad: float = 0.0) -> bool:
    return any(float(s["start"]) - pad <= t <= float(s["end"]) + pad for s in scenes)


def overlaps(a: float, b: float, scenes: list[dict[str, Any]]) -> bool:
    return any(a < float(s["end"]) and float(s["start"]) < b for s in scenes)


def covered_events(events: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> set[str]:
    """Ids of the events the film tells itself: the ones that start inside a scene, or that lie half or more inside it."""
    out: set[str] = set()
    for e in events:
        if not e.get("id"):
            continue
        a = float(e["start"])
        b = float(e.get("end") or a)
        for s in scenes:
            lo, hi = float(s["start"]), float(s["end"])
            if lo - 0.5 <= a <= hi or (b > a and min(b, hi) - max(a, lo) >= 0.5 * (b - a)):
                out.add(str(e["id"]))
                break
    return out


def note_for(scenes: list[dict[str, Any]]) -> str:
    """The instruction for the writer of the part of the commentary that holds these scenes."""
    if not scenes:
        return ""
    rows = []
    for s in scenes:
        what = "；".join(s.get("event_texts") or []) or "这一场戏"
        lead = s.get("lead_in") or "自然铺垫当时的处境"
        after = s.get("after") or "接它的结果或人物的反应"
        rows.append(f"- {hms(s['start'])}–{hms(s['end'])}（约 {round(float(s['end']) - float(s['start']))} 秒）：{what}。"
                    f"它前面最后一句解说：{lead}；它后面第一句解说：{after}。")
    return ("\n原声连续播放段（下面这些时间段，原片会不加解说、带着角色自己的声音连续播放，解说在它之前停下，它播完再继续）：\n"
            + "\n".join(rows) +
            "\n写法：1. **不要讲述这些时间段里发生的事，也不要引用其中的台词**，也不要给它们配 anchor / at；这些时间段里的事件当作原片已经讲完，"
            "不必再讲到（即使上面标了“必须讲到”）；2. 紧挨着它的前一句只铺垫处境和悬念，不预告台词内容；"
            "3. 紧挨着它的后一句承接结果或反应，不要依赖它里面具体说了什么；4. 前后的解说读起来要接得上。")


def marker_text(scene: dict[str, Any]) -> str:
    what = "；".join(scene.get("event_texts") or []) or "原声连续播放"
    return f"留白段｜原片原声连续播放 {hms(scene['start'])}–{hms(scene['end'])}：{what}"[:160]


def brief(scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What goes into report.json (the subtitles stay out)."""
    return [{k: v for k, v in s.items() if k != "subs"} | {"subtitles": len(s.get("subs") or [])} for s in scenes]


def timeline_cues(scene_start: float, scene_end: float, subs: list[dict[str, Any]], t0: float) -> list[dict[str, Any]]:
    """The scene's subtitle cues on the timeline: t0 is where the scene starts there."""
    out = []
    for c in subs or []:
        a = t0 + max(0.0, float(c["start"]) - scene_start)
        b = t0 + min(scene_end - scene_start, float(c["end"]) - scene_start)
        if b - a > 0.05 and str(c.get("text") or "").strip():
            out.append({"start": a, "end": b, "text": str(c["text"]).strip()})
    return out
