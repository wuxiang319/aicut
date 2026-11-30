"""电影深度解说：让没看过片的人看懂。

The deep commentary tells the film in the order of the film, one line to one moment. That keeps picture and voice together, but
nobody checks that a viewer who has not seen the film can follow it. This module is that check, and what it does when the
answer is no. Three jobs, all after the narration is written and before it is voiced:

1. Time lines (flashbacks, memories, a story somebody tells): the events that are not the film's "now" are marked
   (``tag_eras``, the same model call the theme commentary uses), the writer is told where they are, and where the narration
   goes from one time line to the other without saying so, a short bridge line is written (``era_switches`` /
   ``write_bridges``). The order of the film is never changed, so the picture of every line stays where it was.
2. A first-time viewer reads the narration (``comprehension.find_confusion``): wherever he gets lost (who is this, what is
   that, why did he do that, where are we) one line of explanation is written from the storyline and put in front of the line
   (``reader_fixes``). The lines are ``explain`` lines: they are about the story, not about the picture, so the picture
   checks leave them alone.
3. Words that talk about the material the line was made from ("旁白道出…", "字幕显示…", "画面显示…") are taken out of every
   narration line, whichever step wrote it (``sweep_meta``).

Everything here is best effort: a failing model call leaves the narration as it was. What is added comes out of the line
budget (``reserve_lines``) so the film does not get longer.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from . import comprehension as comp_lib
from . import names as names_lib
from . import themeplan as TP
from . import visuals as VL

# what a line that moves between time lines may already say, so that no bridge is added
ERA_CUE = re.compile(r"回到|回过头|回过神|时间(?:拨|倒|退)?回|那年|当年|当时|那时|从前|多年前|很多年|小时候|往事|回忆|闪回|前史|"
                     r"故事里|据他说|据她说|据说|讲述|梦里|梦中|幻觉|现实|如今|眼下|现在|此刻")

FIX_KINDS = ("unknown_person", "jump", "undefined", "causal_gap", "motive_gap")
SKIP_ROLES = ("hook", "recap", "outro")
MIN_FIX_CHARS, MAX_FIX_CHARS = 10, 44
MAX_BRIDGES = 6
MAX_META_CHARS = 44


def enabled(cfg: Any, param: Any = None) -> bool:
    """The call's parameter wins, then the setting 一键解说 > 电影深度解说：让没看过的人看懂 (default on)."""
    if param is not None:
        return bool(param)
    try:
        v = cfg.get("commentary", "clarity")
    except (AttributeError, KeyError, StopIteration):
        return True
    return True if v is None else bool(v)


def reserve_lines(total_lines: int) -> int:
    """Lines taken off the plan before the acts are written: what this module adds (a few explanation lines and bridges)
    must not make the film longer than asked. About 4% of the narration, 3 to 10 lines."""
    return max(3, min(10, round(total_lines * 0.04)))


def fix_budget(narr_count: int) -> int:
    """How many explanation lines the reader's check may add: one for every 40 lines of narration, 3 to 8."""
    return max(3, min(8, round(narr_count / 40)))


# ------------------------------------------------------------------------------------------------ time lines

async def tag_eras(writer: Any, ledger: list[dict[str, Any]], cast: str, work: Any, key: dict[str, Any], cached: Callable,
                   hash_fn: Callable, report: dict[str, Any]) -> dict[str, str]:
    """-> {event id: "past" | "imagined"} for the events that are not the film's now; {} when the film has one time line
    (fewer than 10% of its events are not the present, see themeplan.mixed_eras)."""
    from .themewriter import ThemeWriter     # the theme commentary's call: it needs nothing but ask_json of the writer

    rows = [{"id": e["id"], "time": _clock(e["start"]), "event": e["text"]} for e in ledger if e.get("id")]
    if len(rows) < 6:
        return {}

    async def make() -> dict[str, list[str]]:
        return await ThemeWriter.tag_eras(writer, rows, cast)   # type: ignore[arg-type]

    try:
        got = await cached(work / "eras.json", {**key, "v": 1, "events": hash_fn("\n".join(f"{r['id']}:{r['event']}" for r in rows))},
                           make)
    except Exception as e:  # noqa: BLE001 - one time line, as before
        report["eras_error"] = str(e)[:200]
        return {}
    eras = got or {TP.PAST: [], TP.IMAGINED: []}
    emap = TP.era_map(eras, [r["id"] for r in rows])
    report["eras"] = {k: len(v) for k, v in eras.items()}
    if not TP.mixed_eras(emap):
        return {}
    return {i: era for i, era in emap.items() if era != TP.PRESENT}


def _clock(sec: float) -> str:
    sec = int(max(0, sec))
    h, m, s = sec // 3600, sec // 60 % 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def unit_era(u: Any, eras: dict[str, str]) -> str | None:
    """The time line a narration line is in: that of the events it tells (the first one); None when it names none."""
    ids = [i for i in (u.review.get("events") or []) if isinstance(i, str)]
    if not ids:
        return None
    return eras.get(ids[0], TP.PRESENT)


def era_switches(units: list[Any], eras: dict[str, str]) -> list[dict[str, Any]]:
    """Where the narration goes from one time line to another without a word about it.
    -> [{"index": position in units, "id", "from", "to", "prev", "text"}] in the order of the film."""
    if not eras:
        return []
    out: list[dict[str, Any]] = []
    prev_era: str | None = None
    last_text = ""       # the line before
    free = ""            # the line right before, when it names no events (a bridge, an explanation): it may have said it
    for k, u in enumerate(units):
        if u.kind != "narr" or u.role in SKIP_ROLES:
            continue
        era = unit_era(u, eras)
        if era is None:
            free, last_text = u.text, u.text
            continue
        if prev_era is not None and era != prev_era and not (ERA_CUE.search(u.text) or ERA_CUE.search(free)):
            out.append({"index": k, "id": u.id, "kind": "era", "from": prev_era, "to": era, "prev": last_text, "text": u.text})
        prev_era, last_text, free = era, u.text, ""
    return out[:MAX_BRIDGES * 2]


_ERA_WORDS = {TP.PRESENT: "现在（影片主线正在发生的事）", TP.PAST: "过去（闪回、回忆、前史）",
              TP.IMAGINED: "片中人物讲出来的故事 / 梦境 / 幻觉（不是真的发生过）"}


# ------------------------------------------------------------------------------------------------ parallel story lines (episodes)

# what a line may already say when the story goes over to the other line
THREAD_CUE = re.compile(r"另一边|这边|那边|与此同时|同一时间|同一时刻|另一头|另一方面|而在|而此刻|此刻|回到|转到")
MAX_THREADS = 4
MIN_THREAD_SHARE = 0.12     # each line has at least this share of the tagged events
MIN_THREAD_SWITCHES = 4     # and the events go over from one line to another at least this often (crosscutting, not two halves)
MIN_TAGGED_SHARE = 0.6      # of all the events of the episode, this share belongs to a line


def parallel_threads(assign: dict[str, str], order: list[str]) -> bool:
    """True when the tagged events really are crosscut lines: at least two lines of a real share, and the story goes over from one to
    another often (an episode told as a first half and a second half is not crosscut)."""
    tagged = [assign[i] for i in order if i in assign]
    if len(order) < 8 or len(tagged) < MIN_TAGGED_SHARE * len(order):
        return False
    names = {n: tagged.count(n) for n in set(tagged)}
    big = [n for n, c in names.items() if c >= max(3, MIN_THREAD_SHARE * len(tagged))]
    switches = sum(1 for a, b in zip(tagged, tagged[1:]) if a != b)
    return len(big) >= 2 and switches >= MIN_THREAD_SWITCHES


async def tag_threads(writer: Any, ledger: list[dict[str, Any]], cast: str, work: Any, key: dict[str, Any], cached: Callable,
                      hash_fn: Callable, report: dict[str, Any]) -> dict[str, str]:
    """-> {event id: name of its story line} for an episode that crosscuts several lines (the hero acts while the police
    investigate); {} for an episode that goes on in one line."""
    rows = [{"id": e["id"], "time": _clock(e["start"]), "event": e["text"]} for e in ledger if e.get("id")]
    if len(rows) < 8:
        return {}
    body = "\n".join(f"{r['id']} [{r['time']}] {r['event']}" for r in rows)

    async def make() -> dict[str, list[str]]:
        user = f"""下面是剧集其中一集的事件链（按时间顺序，每行“编号 [时间] 事件”）。请判断这一集是不是**几条故事线交替进行**：
不同的人物或地点各自推进自己的事，被剪成 A 线、B 线交叉出现（比如一边是主角在行动，另一边是警察在调查、另一个人物在筹划）。
- 是：把每条线的事件列出来。线用不超过 6 个字的名字（以主要人物或地点命名，如“张泰”“警局”），最多 {MAX_THREADS} 条，事件可以写成范围（E004-E012）；
  只列你有把握的，拿不准的不列；
- 不是（基本是一条线连续讲下去，只是换了几个场景，或只有一次换场）：返回空数组。
{('人物表：' + cast) if cast else ''}

事件链：
{body}

输出 JSON：{{"threads": [{{"name": "张泰", "events": ["E001-E010", "E015"]}}]}}"""
        data = await writer.ask_json("你是严谨的影视叙事分析师，负责分清一集里交叉进行的几条故事线。只输出 JSON。", user,
                                     max_tokens=3000, temperature=0.1)
        out: dict[str, list[str]] = {}
        for t in (data.get("threads") if isinstance(data, dict) else data) or []:
            if isinstance(t, dict) and str(t.get("name") or "").strip():
                ev = t.get("events")
                text = " ".join(str(x) for x in ev) if isinstance(ev, list) else str(ev or "")
                ids = TP.expand_ids(text)
                if ids:
                    out.setdefault(str(t["name"]).strip()[:8], []).extend(ids)
        return out

    try:
        got = await cached(work / "threads.json", {**key, "v": 1, "events": hash_fn(body)}, make)
    except Exception as e:  # noqa: BLE001 - one line, as before
        report["threads_error"] = str(e)[:200]
        return {}
    assign: dict[str, str] = {}
    for name, ids in (got or {}).items():
        for i in ids:
            assign.setdefault(i, name)      # an event on two lines stays on the first
    valid = {r["id"] for r in rows}
    assign = {i: n for i, n in assign.items() if i in valid}
    report["threads"] = {n: sum(1 for v in assign.values() if v == n) for n in sorted(set(assign.values()))}
    return assign if parallel_threads(assign, [r["id"] for r in rows]) else {}


def unit_thread(u: Any, threads: dict[str, str]) -> str | None:
    ids = [i for i in (u.review.get("events") or []) if isinstance(i, str)]
    return threads.get(ids[0]) if ids else None


def thread_switches(units: list[Any], threads: dict[str, str]) -> list[dict[str, Any]]:
    """Where the narration goes over to another story line without a word about it (no 另一边 / 与此同时 / 回到…, and the line
    does not name the person of the new line). Same shape as era_switches."""
    if not threads:
        return []
    out: list[dict[str, Any]] = []
    prev_th: str | None = None
    last_text, free = "", ""
    for k, u in enumerate(units):
        if u.kind != "narr" or u.role in SKIP_ROLES:
            continue
        th = unit_thread(u, threads)
        if th is None:
            free, last_text = u.text, u.text
            continue
        core = re.sub(r"(?:线|这边|那边|一线)$", "", th)
        said = THREAD_CUE.search(u.text) or THREAD_CUE.search(free) or (len(core) >= 2 and core in u.text)
        if prev_th is not None and th != prev_th and not said:
            out.append({"index": k, "id": u.id, "kind": "thread", "from": prev_th, "to": th, "prev": last_text, "text": u.text})
        prev_th, last_text, free = th, u.text, ""
    return out[:MAX_BRIDGES * 2]


async def write_bridges(writer: Any, items: list[dict[str, Any]], cast: str = "") -> dict[str, str]:
    """items: [{id, kind ("era" | "thread"), from, to, prev, text}] -> {id: one short line to put in front of the line}"""
    if not items:
        return {}
    rows = []
    for it in items:
        if it.get("kind") == "thread":
            what = f"故事线切换：从“{it['from']}”这条线 → 到“{it['to']}”这条线"
        else:
            what = f"时间线切换：从{_ERA_WORDS.get(it['from'], it['from'])} → 到{_ERA_WORDS.get(it['to'], it['to'])}"
        rows.append(f"{it['id']} | {what} | 上一句「{it.get('prev') or '（无）'}」| 这一句「{it['text']}」")
    user = f"""下面是影视解说里，讲述的事换了一条线、但解说里一个字都没提的地方。观众会以为还在原来的那条线上，看不明白。
请为每一处写一句过渡句，放在“这一句”的前面：
- 8~24 字，口语，像解说员自己在带观众换场；
- 时间线切换：进入过去用“那年”“当时”“要说清这件事，得回到……”；回到现在用“回到……”“时间回到眼下”；
  进入片中人物讲的故事用“据他说”“在他的讲述里”“故事里”；回忆如果是观众在前几集已经看过的事，用“还记得……”点一下就行；
- 故事线切换（同一时间、另一个人或另一个地方的事）：用“另一边，X……”“与此同时，X……”“回到X这边”，点明现在在谁那边；
- 只点明换线，不加新的剧情事实，不重复这一句的内容；
- 不要写“画面”“镜头”“旁白”“字幕”。
{('人物表：' + cast) if cast else ''}

{chr(10).join(rows)}

输出 JSON：{{"bridges": [{{"id": "u_012", "text": "过渡句"}}]}}"""
    data = await writer.ask_json("你是影视解说编辑，负责让观众分清时间线。只输出 JSON。", user)
    out: dict[str, str] = {}
    for r in (data.get("bridges") if isinstance(data, dict) else data) or []:
        if isinstance(r, dict) and r.get("id") and r.get("text"):
            text = VL.plain(" ".join(str(r["text"]).split()))
            if 6 <= TP.cn_len(text) <= 30 and not VL.is_meta(text):
                out[str(r["id"])] = text
    return out


# ------------------------------------------------------------------------------------------------ the first-time viewer

async def reader_fixes(writer: Any, lines: list[str], storyline_text: str, cast: str, limit: int,
                       known: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A first-time viewer reads the narration; for the places where he gets lost an explanation line is written from the
    storyline. lines: the narration lines in order (the 1st is line 1). -> (fixes, points):
    fixes = [{"line": k, "kind", "what", "text"}] (put the text in front of line k), points = what the viewer reported."""
    if not lines or limit <= 0:
        return [], []
    points = await comp_lib.find_confusion(writer, lines, known=known, limit=limit * 2)
    wanted: list[dict[str, Any]] = []
    seen_lines: set[int] = set()
    for p in points:
        k = int(p["line"])
        if p["kind"] in FIX_KINDS and 1 <= k <= len(lines) and k not in seen_lines:
            seen_lines.add(k)
            wanted.append(p)
    wanted = wanted[:limit]
    if not wanted:
        return [], points
    rows = []
    for p in wanted:
        k = int(p["line"])
        before = "」「".join(lines[max(0, k - 3):k - 1]) or "（无）"
        after = lines[k] if k < len(lines) else "（无）"
        rows.append(f"[{k}] 类型：{p['kind']} | 哪里看不懂：{p['what']} | 前面几句「{before}」| 这一句「{lines[k - 1]}」| 后一句「{after}」")
    user = f"""下面是影视解说里几处“没看过片的观众听不懂”的地方。请为每一处写一句讲解句，放在这一句的前面，让观众听懂：
- 14~40 字，口语，主语是人物，像解说员自己在讲；不要写“画面”“镜头”“旁白”“字幕”“台词”“屏幕上”；
- 只能用下面故事线里写明的事实；故事线里没有依据的就不写（text 留空），不要编，也不要把【推断】当事实；
- 不重复前面几句和后一句已经说过的内容；人名和称呼沿用人物表和前文；
- 类型 unknown_person：一句话交代他是谁、和谁什么关系；jump：点明现在是哪条时间线、这是谁在什么时候讲的事；
  undefined：一句话说明这个设定或术语；causal_gap / motive_gap：补上缺的那一步原因，让前后连得上。
{('人物表：' + cast) if cast else ''}

故事线：
{storyline_text or '（没有）'}

待补（[句号] 类型 | 哪里看不懂 | 上下文）：
{chr(10).join(rows)}

输出 JSON：{{"fixes": [{{"line": 12, "text": "讲解句"}}]}}"""
    data = await writer.ask_json("你是影视解说编辑，负责把解说改到没看过片的人也听得懂。只输出 JSON。", user)
    by_line = {int(p["line"]): p for p in wanted}
    out: list[dict[str, Any]] = []
    for r in (data.get("fixes") if isinstance(data, dict) else data) or []:
        if not (isinstance(r, dict) and str(r.get("line", "")).isdigit() and r.get("text")):
            continue
        k = int(r["line"])
        p = by_line.get(k)
        text = VL.plain(" ".join(str(r["text"]).split()))
        if p is None or not (MIN_FIX_CHARS <= TP.cn_len(text) <= MAX_FIX_CHARS) or VL.is_meta(text):
            continue
        near = [lines[i] for i in range(max(0, k - 3), min(len(lines), k + 1))]
        if any(TP.similarity(text, t) >= 0.6 for t in near):     # it says what the neighbours say already
            continue
        out.append({"line": k, "kind": p["kind"], "what": p["what"], "text": text})
    return out, points


# ------------------------------------------------------------------------------------------------ words about the material

async def sweep_meta(writer: Any, units: list[Any], seen_of: Callable[[Any], str], cast: str = "",
                     names: list[str] | None = None) -> dict[str, Any]:
    """Every narration line that talks about its own source ("旁白道出", "字幕显示", "画面显示", "此时画面中…") is rewritten as the
    story itself. seen_of(unit) = what the picture of the line shows (may be empty). A line that cannot be rewritten keeps its
    words, except that a source phrase at its very start is taken off when what is left is still a sentence.
    -> {"found", "fixed", "left": [texts]}"""
    narr = [u for u in units if u.kind == "narr"]
    todo = []
    for k, u in enumerate(narr):
        if VL.is_meta(u.text):
            todo.append({"id": u.id, "text": u.text, "seen": seen_of(u),
                         "prev": narr[k - 1].text if k > 0 else "", "next": narr[k + 1].text if k + 1 < len(narr) else ""})
    res: dict[str, Any] = {"found": len(todo), "fixed": 0, "left": []}
    if not todo:
        return res
    new: dict[str, str] = {}
    try:
        new = await writer.restyle_picture_lines(todo, cast)
    except Exception as e:  # noqa: BLE001 - the plain cut below
        res["error"] = str(e)[:200]
    by_id = {u.id: u for u in narr}
    for it in todo:
        u = by_id[it["id"]]
        text = VL.plain(new.get(it["id"], "") or "")
        if not (6 <= TP.cn_len(text) <= MAX_META_CHARS) or VL.is_meta(text) or \
                (names and names_lib.drops_name(u.text, text, names)):
            cut = VL.plain(u.text)          # the source phrase at the start of the line, taken off
            text = cut if (TP.cn_len(cut) >= 8 and not VL.is_meta(cut)) else ""
        if text and text != u.text:
            u.review["meta_before"] = u.text
            u.text = text
            res["fixed"] += 1
        elif VL.is_meta(u.text):
            res["left"].append(u.text)
    return res
