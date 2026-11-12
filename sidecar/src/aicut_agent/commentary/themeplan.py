"""主题解说 (theme-style film commentary): the parts that need no model and no ffmpeg.

A theme is the point the commentary makes about the film ("one sentence"), with the event it turns on, the event it
opens with, the events that carry the main line and the ones that may go, and where the closing words should land.
The text forms (theme, script) are what the user reads and edits between the stages; the other helpers keep the
narration clean (no repeats, no stock intensifiers, no thank-you endings) and place the picture of every line:
a window of the film that is not used twice, off the hard cuts, cut into shorter shots when the line is long.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

from .checks import snap_window
from .scenes import hms
from .story import parse_clock

# --- event id lists ---------------------------------------------------------------------------------------------

_RANGE = re.compile(r"E(\d+)\s*[-~–—到至]\s*E?(\d+)", re.I)


def event_id(n: int) -> str:
    return f"E{n:03d}"


def expand_ids(text: str) -> list[str]:
    """'E001-E005, E009 E011' -> ['E001', ..., 'E005', 'E009', 'E011'] (in order of number, no repeats)."""
    s = str(text or "").upper()
    nums: set[int] = set()
    for m in _RANGE.finditer(s):
        a, b = int(m.group(1)), int(m.group(2))
        if 0 <= b - a <= 500:
            nums.update(range(a, b + 1))
    rest = _RANGE.sub(" ", s)
    nums.update(int(x) for x in re.findall(r"E(\d+)", rest))
    return [event_id(n) for n in sorted(nums)]


def compress_ids(ids: list[str]) -> str:
    """['E001', 'E002', 'E003', 'E009'] -> 'E001-E003,E009'."""
    nums = sorted({int(i[1:]) for i in ids if re.fullmatch(r"E\d+", i)})
    out: list[str] = []
    k = 0
    while k < len(nums):
        j = k
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(event_id(nums[k]) if j == k else f"{event_id(nums[k])}-{event_id(nums[j])}")
        k = j + 1
    return ",".join(out)


# --- the theme as text ------------------------------------------------------------------------------------------

KEYS = {"主旨": "thesis", "切入角度": "angle", "核心揭示": "reveal", "冷开场": "cold_open", "保留": "keep",
        "删减": "drop", "结尾方向": "ending", "配乐情绪": "mood", "标题": "title", "结构": "structure", "时间线": "eras"}

# --- time lines: the film's 'now', what happened before, what is only told ------------------------------------------
PRESENT, PAST, IMAGINED = "present", "past", "imagined"
ERA_NAMES = {PRESENT: "现在", PAST: "过去", IMAGINED: "想象"}
_ERA_WORDS = {"过去": PAST, "回忆": PAST, "闪回": PAST, "past": PAST, "想象": IMAGINED, "讲述": IMAGINED, "故事": IMAGINED,
              "imagined": IMAGINED, "现在": PRESENT, "现实": PRESENT, "present": PRESENT}
# how the beats are ordered: the film's own order, the past told first, or the present's opening / the past / the present's rest
STRUCTURES = {"film": "原片顺序", "story": "过去在前", "frame": "现在-过去-现在"}
_STRUCTURE_WORDS = {"film": "film", "原片顺序": "film", "原片": "film", "顺序": "film", "story": "story", "过去在前": "story",
                    "故事时间": "story", "frame": "frame", "现在-过去-现在": "frame", "现在过去现在": "frame", "双线": "frame"}


def parse_structure(v: Any) -> str:
    text = str(v or "").strip().lower().replace("—", "-").replace("－", "-")
    text = re.split(r"[｜|（(，,；;]", text)[0].strip()
    return _STRUCTURE_WORDS.get(text, "film")


def format_eras(eras: dict[str, list[str]]) -> str:
    parts = [f"{ERA_NAMES[k]} {compress_ids(eras[k])}" for k in (PAST, IMAGINED) if eras.get(k)]
    return "；".join(parts)


def parse_eras(text: Any) -> dict[str, list[str]]:
    """'过去 E004-E020,E031；想象 E040' (or a dict {'past': [...], 'imagined': [...]}) -> {'past': [...], 'imagined': [...]}."""
    out: dict[str, list[str]] = {PAST: [], IMAGINED: []}
    if isinstance(text, dict):
        for k, v in text.items():
            era = _ERA_WORDS.get(str(k).strip().lower())
            if era in out:
                out[era] = expand_ids(" ".join(v) if isinstance(v, (list, tuple)) else str(v))
        return out
    for part in re.split(r"[；;\n]", str(text or "")):
        m = re.match(r"\s*([^\sE0-9：:]+)\s*[：:]?\s*(.*)$", part)
        if not m:
            continue
        era = _ERA_WORDS.get(m.group(1).strip().lower())
        if era in out:
            out[era] = sorted(set(out[era]) | set(expand_ids(m.group(2))))
    return out


def era_map(eras: dict[str, list[str]] | None, ids: list[str]) -> dict[str, str]:
    """event id -> era (present unless the theme says otherwise)."""
    out = {i: PRESENT for i in ids}
    for era in (PAST, IMAGINED):
        for e in (eras or {}).get(era) or []:
            if e in out:
                out[e] = era
    return out


def split_by_era(event_ids: list[str], eras: dict[str, str]) -> list[tuple[str, list[str]]]:
    """Runs of events (in the given order) that share an era -> [(era, [ids])]. A beat tells one time line."""
    runs: list[tuple[str, list[str]]] = []
    for e in event_ids:
        era = eras.get(e, PRESENT)
        if runs and runs[-1][0] == era:
            runs[-1][1].append(e)
        else:
            runs.append((era, [e]))
    return runs


def order_beats(beats: list[dict[str, Any]], structure: str, start_of) -> list[dict[str, Any]]:
    """The story beats in the order they are told. Each beat has 'era' and 'events' (start_of(event id) = where it is in the
    film). film: as the film goes. story: what is past or told first, then the present. frame: the present's opening (what comes
    before the film's first past), then all that is past, then the rest of the present."""
    def first(b: dict[str, Any]) -> float:
        return min((start_of(e) for e in b["events"]), default=0.0)
    chrono = sorted(beats, key=first)
    if structure not in ("story", "frame"):
        return chrono
    told = [b for b in chrono if b.get("era") != PRESENT]
    now = [b for b in chrono if b.get("era") == PRESENT]
    if not told or not now:
        return chrono
    if structure == "story":
        return told + now
    edge = first(told[0])
    opening = [b for b in now if first(b) < edge]
    rest = [b for b in now if first(b) >= edge]
    return opening + told + rest


def era_transition(prev: str | None, era: str) -> str:
    """What the narrator has to say when the story goes from one time line to another (empty when it does not)."""
    if prev is None or prev == era:
        return ""
    if era == PRESENT:
        return "时间回到现在：第一句用 type=bridge 把观众带回现实（如“回到病房里”“镜头回到今天”），≤20 字。"
    if prev == PRESENT and era == PAST:
        return ("时间要拨回过去：第一句用 type=bridge 交代（如“要说清这件事，得把时间拨回很多年前”），≤20 字；"
                "这一段是过去发生的事，用“那年”“当时”这样的口吻。")
    if prev == PRESENT and era == IMAGINED:
        return ("接下来是片中人物讲出来的故事（不是真的发生过）：第一句用 type=bridge 交代（如“在他的讲述里……”），≤20 字；"
                "整段用“故事里”“据他说”这样的口吻，不要当成真实发生的事。")
    if era == IMAGINED:
        return "接下来是片中人物讲出来的故事（不是真的发生过）：第一句用 type=bridge 交代，整段用“故事里”“据他说”的口吻。"
    return "接下来回到真实发生过的往事：第一句用 type=bridge 交代，整段用“那年”“当时”的口吻。"


def mixed_eras(eras: dict[str, str], minimum: float = 0.1) -> bool:
    """True when enough of the film is not the present for a time-line structure to be worth it."""
    if not eras:
        return False
    other = sum(1 for v in eras.values() if v != PRESENT)
    return other / len(eras) >= minimum
_HEAD = re.compile(r"^\s*主题\s*(\d+)\s*[：:]\s*(.*)$")
_KEY = re.compile(r"^\s*(" + "|".join(KEYS) + r")\s*[：:]\s*(.*)$")


def _event_note(value: dict[str, Any] | None) -> str:
    if not value:
        return ""
    ev = value.get("event") or ""
    why = value.get("why") or ""
    return f"{ev}｜{why}" if why else str(ev)


def theme_to_text(theme: dict[str, Any], number: int | None = None) -> str:
    head = f"主题 {number}：{theme.get('title', '')}\n" if number else f"标题：{theme.get('title', '')}\n"
    rows = [
        f"主旨：{theme.get('thesis', '')}",
        f"切入角度：{theme.get('angle', '')}",
        f"核心揭示：{_event_note(theme.get('reveal'))}",
        f"冷开场：{_event_note(theme.get('cold_open'))}",
        f"保留：{compress_ids(theme.get('keep') or [])}",
        f"删减：{compress_ids(theme.get('drop') or [])}" + (f"｜{theme['drop_note']}" if theme.get("drop_note") else ""),
        f"结尾方向：{theme.get('ending', '')}",
        f"配乐情绪：{'、'.join(theme.get('mood') or [])}",
    ]
    eras = format_eras(theme.get("eras") or {})
    if eras or theme.get("structure", "film") != "film":
        rows.append(f"结构：{STRUCTURES.get(theme.get('structure', 'film'), STRUCTURES['film'])}")
    if eras:
        rows.append(f"时间线：{eras}")
    return head + "\n".join(rows) + "\n"


def themes_to_text(themes: list[dict[str, Any]]) -> str:
    header = ("# 主题候选。选一个（整块复制），可以改里面的任何内容，再交回去生成。\n"
              "# 保留 = 主线事件，一定讲清；删减 = 可以不讲的支线；事件编号来自事件链（E012 | 34:23 | 3 | 内容）。\n")
    return header + "\n".join(theme_to_text(t, i + 1) for i, t in enumerate(themes))


def theme_from_text(text: str) -> dict[str, Any]:
    """Reads one theme block (the first one when there are several) written like theme_to_text."""
    data: dict[str, str] = {}
    key = None
    started = False
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("#"):
            continue
        h = _HEAD.match(line)
        if h:
            if started:
                break  # the next theme
            started = True
            data["title"] = h.group(2).strip()
            key = "title"
            continue
        m = _KEY.match(line)
        if m:
            started = True
            key = KEYS[m.group(1)]
            data[key] = m.group(2).strip()
        elif key and line.strip():
            data[key] += " " + line.strip()
    if not data.get("thesis"):
        raise ValueError("主题里没有读到“主旨：……”。格式见 themes_text。")

    def note(v: str) -> dict[str, str]:
        ids = expand_ids(v.split("｜")[0] if "｜" in v else v)
        why = v.split("｜", 1)[1].strip() if "｜" in v else re.sub(r"E\d+", "", v).strip(" ，,;；（）()")
        return {"event": ids[0] if ids else "", "why": why}
    drop_raw = data.get("drop", "")
    return {
        "title": data.get("title", "").strip(), "thesis": data["thesis"], "angle": data.get("angle", ""),
        "reveal": note(data.get("reveal", "")), "cold_open": note(data.get("cold_open", "")),
        "keep": expand_ids(data.get("keep", "")),
        "drop": expand_ids(drop_raw.split("｜")[0]),
        "drop_note": drop_raw.split("｜", 1)[1].strip() if "｜" in drop_raw else "",
        "ending": data.get("ending", ""),
        "mood": [x for x in re.split(r"[、,，/ ]+", data.get("mood", "")) if x],
        "structure": parse_structure(data.get("structure", "")),
        "eras": parse_eras(data.get("eras", "")),
    }


def _ref(v: Any) -> dict[str, str]:
    """{"event": id, "why": text} from whatever the model wrote: that dict, a string like 'E021 because…', a list."""
    if isinstance(v, dict):
        ids: list[str] = []
        for key in ("event", "id", "event_id", "events"):
            if v.get(key):
                ids = expand_ids(" ".join(v[key]) if isinstance(v[key], (list, tuple)) else str(v[key]))
                if ids:
                    break
        if not ids:
            ids = expand_ids(" ".join(str(x) for x in v.values()))
        why = str(v.get("why") or v.get("reason") or "").strip()
        return {"event": ids[0] if ids else "", "why": why}
    if isinstance(v, (list, tuple)):
        v = " ".join(str(x) for x in v)
    text = str(v or "")
    ids = expand_ids(text)
    return {"event": ids[0] if ids else "", "why": re.sub(r"E\d+", "", text).strip(" ：:，,；;｜|")}


def clean_theme(theme: dict[str, Any], valid_ids: set[str]) -> dict[str, Any]:
    """The model (or the user) sometimes names events that are not in the chain: those are left out."""
    t = dict(theme)
    for k in ("reveal", "cold_open"):
        v = _ref(t.get(k))
        if v.get("event") not in valid_ids:
            v["event"] = ""
        t[k] = v
    t["keep"] = [i for i in expand_ids(" ".join(t.get("keep") or [])) if i in valid_ids]
    t["drop"] = [i for i in expand_ids(" ".join(t.get("drop") or [])) if i in valid_ids and i not in t["keep"]]
    t["structure"] = parse_structure(t.get("structure"))
    eras = parse_eras(t.get("eras") or {})
    t["eras"] = {k: [i for i in v if i in valid_ids] for k, v in eras.items()}
    for k in ("reveal", "cold_open"):
        ev = t[k].get("event")
        if ev and ev not in t["keep"] and k == "reveal":
            t["keep"] = sorted(set(t["keep"]) | {ev})
    return t


# --- the script as text -----------------------------------------------------------------------------------------

SCRIPT_HEADER = ("# 解说稿：每行  编号 | 段落 | 画面取自原片的时间 | 类型 | 事件 | 解说词\n"
                 "# 类型：fact 讲剧情 / view 点评 / quote 念角色原话 / bridge 过渡 / essay 终章 / scene 原片原声连续播放（不解说，"
                 "解说词写 [原声播放 起-止]，时间可以改）。可以改解说词和画面时间，删掉或新增一行"
                 "（编号写 + 即可）。\n")
_LINE = re.compile(r"^\s*(L\d+|\+)\s*\|\s*([A-Za-z0-9_]*)\s*\|\s*([0-9:.]+)\s*\|\s*(fact|view|quote|bridge|essay|scene)\s*\|"
                   r"\s*([^|]*)\|\s*(\S.*?)\s*$")
_PLAY_RANGE = re.compile(r"([0-9]+(?::[0-9]+){1,2}(?:\.[0-9]+)?)\s*[-–—~～到至]\s*([0-9]+(?::[0-9]+){1,2}(?:\.[0-9]+)?)")


def _clock(sec: float) -> str:
    """mm:ss.t - the edges of a scene that plays by itself are kept to a tenth of a second."""
    t = round(max(0.0, sec), 1)
    whole = int(t)
    return f"{hms(whole)}.{int(round((t - whole) * 10))}"


def script_to_text(lines: list[dict[str, Any]], theme: dict[str, Any] | None = None, beats: list[dict[str, Any]] | None = None,
                   est_sec: float | None = None) -> str:
    out = [SCRIPT_HEADER.rstrip("\n")]
    if theme:
        out.append(f"# 主旨：{theme.get('thesis', '')}")
    if est_sec:
        out.append(f"# {len(lines)} 句，配音约 {est_sec / 60:.1f} 分钟")
    names = {b["id"]: f"{b.get('title', '')}" for b in beats or []}
    last = None
    for ln in lines:
        if ln.get("beat") != last:
            last = ln.get("beat")
            out.append(f"# —— {last} {names.get(last, '')}".rstrip())
        text = ln["text"]
        if ln.get("type") == "scene":   # a scene that the film plays by itself: the range is what can be edited
            rng = ln.get("play") or ln.get("orig") or {}
            text = (f"[原声播放 {_clock(float(rng.get('start', ln.get('at', 0.0))))}"
                    f"-{_clock(float(rng.get('end', ln.get('at', 0.0))))}]")
        out.append(f"{ln['id']} | {ln.get('beat', '')} | {hms(ln.get('at', 0.0))} | {ln.get('type', 'fact')} | "
                   f"{','.join(ln.get('events') or [])} | {text}")
    return "\n".join(out) + "\n"


def script_from_text(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in str(text or "").splitlines():
        if raw.lstrip().startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        at = parse_clock(m.group(3))
        if at is None:
            continue
        row = {"id": m.group(1) if m.group(1) != "+" else "", "beat": m.group(2), "at": float(at),
               "type": m.group(4), "events": expand_ids(m.group(5)), "text": m.group(6)}
        if row["type"] == "scene":   # [原声播放 34:23-35:01]: the stretch of the film that plays by itself
            rng = _PLAY_RANGE.search(row["text"])
            a, b = (parse_clock(rng.group(1)), parse_clock(rng.group(2))) if rng else (None, None)
            if a is None or b is None or b <= a:
                continue
            row["at"] = float(a)
            row["play"] = {"start": float(a), "end": float(b)}
        out.append(row)
    if not out:
        raise ValueError("解说稿里没有读到任何一句。每行的格式是：L012 | B3 | 34:23 | fact | E031 | 解说词")
    for k, ln in enumerate(out, 1):
        if not ln["id"]:
            ln["id"] = f"L{900 + k}"
    return out


# --- clean-up of the written lines ----------------------------------------------------------------------------

# stock intensifiers of machine-written commentary, then the stock phrases of sentimental closings
BANNED = ("彻底", "赫然", "毫不犹豫", "毫不", "厉声", "狠戾", "骤然", "猛然", "勃然", "霎时", "万分", "无比", "极其", "死死",
          "瞬间", "狠狠", "怒斥", "冷漠地", "尖锐",
          "风雨同行", "岁月静好", "人间烟火", "烟火气", "破防", "治愈")
# "不是……而是……" / "从来不是……" : the aphorism that every machine-written closing is made of
AXIOM = re.compile(r"(?:从来|并)?不是[^，。；！？]{1,16}[，,]?(?:而)?是")
# nothing of a sign-off belongs in the commentary
SIGN_OFF = ("感谢", "点赞", "关注", "订阅", "下期", "下次再见", "观看", "收看", "转发", "评论区", "分享到这里", "我们下期", "投币")
META_OPEN = re.compile(r"^\s*(?:随后|接着|然后|紧接着|此时|这时|此刻)[，,]?")


def cn_len(text: str) -> int:
    """Spoken length: letters, digits and Chinese characters."""
    return len(re.findall(r"[\w\u3400-\u9fff]", text or ""))


def banned_in(text: str) -> list[str]:
    return [w for w in BANNED if w in (text or "")]


def is_axiom(text: str) -> bool:
    return bool(AXIOM.search(text or ""))


def drop_repeated_quotes(lines: list[dict[str, Any]], threshold: float = 0.8) -> tuple[list[dict[str, Any]], list[str]]:
    """A character's line quoted once (in the cold open, say) is not quoted again later."""
    seen: list[str] = []
    kept: list[dict[str, Any]] = []
    gone: list[str] = []
    for ln in lines:
        if ln.get("type") == "quote":
            if any(similarity(ln["text"], t) >= threshold for t in seen):
                gone.append(ln["id"])
                continue
            seen.append(ln["text"])
        kept.append(ln)
    return kept, gone


def sign_off_in(text: str) -> list[str]:
    return [w for w in SIGN_OFF if w in (text or "")]


def _grams(text: str) -> set[str]:
    t = re.sub(r"[\W_]+", "", text or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} or {t}


def similarity(a: str, b: str) -> float:
    """How much of two sentences is the same: the larger of the overlap of their character pairs and 90% of the share of
    the shorter sentence that the longer one contains (a short line that says again, in few words, what a long line said)."""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    common = len(ga & gb)
    return max(common / len(ga | gb), 0.9 * common / min(len(ga), len(gb)))


def drop_repeats(lines: list[dict[str, Any]], threshold: float = 0.55, window: int = 5) -> tuple[list[dict[str, Any]], list[str]]:
    """A line that says (nearly) what one of the last few lines said is removed. The cold open and the closing words are
    allowed to repeat what the story told."""
    kept: list[dict[str, Any]] = []
    gone: list[str] = []
    for ln in lines:
        if ln.get("type") in ("essay",) or ln.get("role") == "hook":
            kept.append(ln)
            continue
        recent = [k for k in kept[-window:] if k.get("type") != "essay"]
        if any(similarity(ln["text"], k["text"]) >= threshold for k in recent):
            gone.append(ln["id"])
            continue
        kept.append(ln)
    return kept, gone


def opening_streaks(lines: list[dict[str, Any]], n: int = 3) -> list[str]:
    """Ids of lines that start with the same character as the n-1 lines before them (他…他…他…)."""
    out = []
    for k in range(n - 1, len(lines)):
        heads = {re.sub(r"\W", "", lines[j]["text"])[:1] for j in range(k - n + 1, k + 1)}
        if len(heads) == 1 and lines[k].get("type") not in ("essay",):
            out.append(lines[k]["id"])
    return out


def trim_to_budget(lines: list[dict[str, Any]], importance: dict[str, int], est_sec, budget_sec: float) -> list[str]:
    """Ids to drop so that the estimated length (est_sec(line)) fits the budget: first facts that tell only trivial events,
    then comments (view), never the opening, the bridge, quotes, the closing words, or facts of the main line."""
    total = sum(est_sec(ln) for ln in lines)
    if total <= budget_sec:
        return []

    def rank(k: int, ln: dict[str, Any]):
        if ln.get("role") in ("hook", "outro") or ln.get("type") in ("bridge", "essay", "quote"):
            return None
        imp = max([importance.get(e, 2) for e in ln.get("events") or []] or [2])
        if ln.get("type") == "view":
            return (1, 0, k)
        if imp >= 3:
            return None
        return (0, imp, k)
    ranked = [(r, ln) for k, ln in enumerate(lines) if (r := rank(k, ln)) is not None]
    ranked.sort(key=lambda x: (x[0][0], x[0][1], x[0][2] % 2, x[0][2]))  # alternate positions: not one hole in the story
    gone: list[str] = []
    for _r, ln in ranked:
        if total <= budget_sec:
            break
        total -= est_sec(ln)
        gone.append(ln["id"])
    return gone


# --- where the picture of a line comes from ---------------------------------------------------------------------

class Used:
    """Stretches of the film already shown (the same footage is not shown twice)."""

    def __init__(self) -> None:
        self.spans: list[tuple[float, float]] = []

    def overlap(self, a: float, b: float) -> float:
        return sum(max(0.0, min(b, y) - max(a, x)) for x, y in self.spans)

    def add(self, a: float, b: float) -> None:
        self.spans.append((a, b))


def find_free(t0: float, length: float, used: Used, lo: float, hi: float, cuts: list[float] | None,
              max_shift: float = 25.0, tolerance: float = 0.3) -> float:
    """Start for a window of `length` seconds near t0 that overlaps shown footage by at most `tolerance` of its length,
    inside [lo, hi]; off the hard cuts. Forward is tried before backward (the story goes forward)."""
    hi_start = max(lo, hi - length)
    t0 = min(max(t0, lo), hi_start)
    limit = tolerance * length
    steps = [0.0]
    d = 1.0
    while d <= max_shift:
        steps += [d, -d]
        d += 1.0 if d < 8 else 2.0
    best, best_ov = t0, used.overlap(t0, t0 + length)
    for step in steps:
        t = t0 + step
        if t < lo or t > hi_start:
            continue
        ov = used.overlap(t, t + length)
        if ov < best_ov - 1e-6:
            best, best_ov = t, ov
        if ov <= limit:
            best = t
            break
    if cuts:
        best = snap_window(cuts, best, length, lo, hi)
    return round(best, 3)


def split_pieces(t0: float, length: float, cuts: list[float] | None, lo: float, hi: float, target: float = 2.8,
                 reach: float = 3.0) -> list[tuple[float, float]]:
    """A line longer than about 3.5 s is shown in shorter shots: after the first piece, the picture moves on to the
    next shot of the film that starts within `reach` seconds (a visible cut), and goes on from there. Where the film has
    no cut to offer (a long take) the pieces stay one continuous shot. -> [(source start, seconds)]"""
    if length <= target * 1.25 or not cuts:
        return [(t0, length)]
    n = max(2, int(round(length / target)))
    per = length / n
    pieces: list[tuple[float, float]] = []
    cur = t0
    left = length
    for i in range(n):
        d = per if i < n - 1 else left
        if i > 0:
            k = bisect_left(cuts, cur - 0.25)
            nxt = None
            while k < len(cuts) and cuts[k] <= cur + reach:
                if cuts[k] > pieces[-1][0] + 0.6:
                    nxt = cuts[k]
                    break
                k += 1
            if nxt is not None and nxt + d <= hi:
                cur = nxt
        pieces.append((cur, d))
        cur += d
        left -= d
    merged: list[tuple[float, float]] = []
    for s, d in pieces:
        if merged and abs(s - (merged[-1][0] + merged[-1][1])) < 0.05:
            merged[-1] = (merged[-1][0], merged[-1][1] + d)
        else:
            merged.append((s, d))
    return [(round(s, 3), round(d, 3)) for s, d in merged]


def piece_frames(pieces: list[tuple[float, float]], fps: float, total_frames: int | None = None) -> list[int]:
    """Frames of every piece (cumulative rounding, so that they add up to the line's frames)."""
    out: list[int] = []
    acc = 0.0
    done = 0
    for _s, d in pieces:
        acc += d
        end = int(round(acc * fps))
        out.append(max(1, end - done))
        done += out[-1]
    if total_frames is not None and out:
        out[-1] = max(1, out[-1] + total_frames - sum(out))
    return out


def assign_acts(beats: list[dict[str, Any]], weights: dict[str, int], parts: int = 4) -> dict[str, int]:
    """Beat id -> act number (1..parts), the acts holding about the same number of lines (the music changes per act)."""
    total = sum(weights.get(b["id"], 0) for b in beats) or 1
    out: dict[str, int] = {}
    acc = 0
    for b in beats:
        out[b["id"]] = min(parts, 1 + int(acc * parts / total))
        acc += weights.get(b["id"], 0)
    return out
