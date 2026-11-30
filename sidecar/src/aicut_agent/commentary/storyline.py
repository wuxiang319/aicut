"""完整故事线 (whole-film storyline): one pass over the whole film that says what the story is, before anything is cut
into events or narrated.

The event chain (story.py) is made piece by piece: each request sees one stretch of the film and the last few events
before it, so the people are named differently from stretch to stretch and nothing says how the film tells its story
(who is speaking in a confession, which part is the present and which a memory), what rules of the world the plot
depends on, or what the truth turns out to be. The narration written from such a chain retells scenes; a viewer who
has not seen the film cannot put them together.

This step reads the whole film (the same scene text the event chain uses, dialogue and picture descriptions) in one
request and writes:
  * the people, with one Chinese name each, the other spellings the transcript has for them, how to tell them apart
    in the picture, their role and what becomes of them;
  * how the film tells the story (layers, narrators, time);
  * the rules of the world the plot depends on;
  * the complete story in the order it really happened, with the end and the truth;
  * key points: facts a viewer must have understood by the end, each with the time in the film that shows it.

Uses: the event chain extraction gets the cast and the story (same names everywhere); the key points join the event
chain as must-tell events, so the narration is written and checked to tell them; the outline and the act writer read
the story. The result is cached next to the other work files and written as text (storyline.txt) for the user to read."""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .scenes import has_subtitles, hms, sub_note
from .story import parse_clock

log = logging.getLogger("aicut.commentary.storyline")

VERSION = 1
KINDS = ("rule", "identity", "layer", "truth", "outcome", "motive")
KIND_NAMES = {"rule": "规则", "identity": "身份", "layer": "叙事层次", "truth": "真相", "outcome": "结局", "motive": "动机"}
MAX_KEY_POINTS = 36
NEAR = 10.0       # s: a key point this close to an event of the chain raises that event instead of adding a new one
SAME_TEXT = 0.6   # similarity from which a key point is the event already in the chain


EPISODE_NOTE = ("注意：这不是一部完整的电影，而是一部剧集里的**其中一集**。故事线只写这一集里发生的事；"
                "这一集结尾留下的悬念、没有交代的线索，如实写进 unclear（“本集未交代”），不要替后面的剧情编结局或真相；"
                "key_points 里的“结局”只指这一集里确实发生的结局。")


def _s(v: Any) -> str:
    return " ".join(str(v or "").split())


def clean(raw: Any) -> dict[str, Any]:
    """The model's answer in a fixed shape; raises when there is no story in it."""
    if not isinstance(raw, dict):
        raise ValueError("故事线不是 JSON 对象")
    chars = []
    for c in raw.get("characters") or []:
        if isinstance(c, dict) and _s(c.get("name")):
            chars.append({"name": _s(c["name"]), "orig": _s(c.get("orig")),
                          "aliases": [_s(a) for a in (c.get("aliases") or []) if _s(a)][:6],
                          "look": _s(c.get("look")), "role": _s(c.get("role")), "fate": _s(c.get("fate")),
                          "fate_quote": _s(c.get("fate_quote"))})
    rules = []
    for r in raw.get("rules") or []:
        text = _s(r.get("text") if isinstance(r, dict) else r)
        if text:
            rules.append({"text": text, "t": _s(r.get("t")) if isinstance(r, dict) else "",
                          "sure": bool(r.get("sure", True)) if isinstance(r, dict) else True,
                          "quote": _s(r.get("quote")) if isinstance(r, dict) else ""})
    points = []
    for p in raw.get("key_points") or []:
        if not isinstance(p, dict) or not _s(p.get("text")):
            continue
        t = parse_clock(p.get("t"))
        if t is None:
            continue
        kind = _s(p.get("kind"))
        points.append({"t": float(t), "kind": kind if kind in KINDS else "truth", "text": _s(p["text"]),
                       "quote": _s(p.get("quote")), "inferred": bool(p.get("inferred", False))})
    points.sort(key=lambda p: p["t"])
    out = {"version": VERSION, "logline": _s(raw.get("logline")), "characters": chars,
           "structure": _s(raw.get("structure")), "rules": rules, "synopsis": _s(raw.get("synopsis")),
           "key_points": points[:MAX_KEY_POINTS], "unclear": [_s(x) for x in (raw.get("unclear") or []) if _s(x)][:10]}
    if not out["synopsis"]:
        raise ValueError("故事线里没有完整的故事")
    return out


async def build(writer, scenes_text: str, series_cast: str = "", episode: bool = False,
                series_known: str = "") -> dict[str, Any]:
    """The storyline of the film. One request, at the highest thinking effort: everything after depends on it."""
    from .writer import THINK

    user = f"""下面是一部影片（剧集）的全部内容，按场景整理：每行“时间 台词”（台词是语音识别的，人名常被识别成不同的写法，
有错字和漏句）；“[画面 V012 · 8 秒]”开头的行是没有台词的画面里发生的事（审片员看图写的），★ 表示推动剧情。
{('本剧前几集已经出现的人物（沿用同样的中文译名）：' + series_cast) if series_cast else ''}
{('前几集已经讲清楚的事（观众已经知道，这一集的 key_points 里不要重复列它们，只列这一集新出现、新揭开的；它们可以在 synopsis 里作为背景提到）：' + chr(10) + series_known) if series_known else ''}

任务：通读全片，写出一份给后面所有步骤用的《完整故事线》。这份东西要让一个没看过片的人读完就能把故事讲对。
{EPISODE_NOTE if episode else ""}

要求：
1. 只写台词和画面里有证据的事。拿不准的写进 unclear，不要编；台词里的人说的话不一定是真的（自白可能隐瞒、撒谎，
   叙述者可能不可靠），要分清“某人声称”和“片中证实的事实”。
   凡是片中没有明确证据、只是你根据上下文推断出来的东西，都不要当事实写：规则和关键点把 sure / 证据写实；
   synopsis 里用【推断：……】标出（比如片中没拍到某人怎么死的，就不要写他怎么死的；没有明确说“一共几个人”“是哪几个人”，
   就不要替它凑数）。
2. characters：每个有名字或有戏份的人一条。name 用统一的中文名（全片只用这一个）；orig 是原文名；aliases 是转写里
   出现过的其它写法（识别错误也列上，如同一个人被写成三种读音）；look 写画面里认出他的特征（发型、衣着、常出现的
   位置）；role 写身份和与别人的关系；fate 写他在片中的下场（没交代就写“片中没有交代”），
   fate_quote 是该下场的原文依据（从场景文字里逐字复制，≤30 字；只有你推断出来的下场不要写依据，留空）。
3. structure：这部片是怎么讲故事的——有几层（现在时间线的调查、某人的自白或录音、闪回……），每一层是谁在讲、
   发生在什么时候、怎么切换的。线性叙事就写“按时间顺序”。
4. rules：剧情依赖的世界规则或设定（比如诅咒怎么起作用、谁会受影响、有什么禁忌），以及片中明确的限制和代价；
   没有就留空数组。每条带 t（它在片里被说出或展示的时间 mm:ss）、sure（证据明确 true，推测 false）、
   quote（从上面的场景文字里逐字复制的一小段原文做依据，≤30 字，台词行或画面行都可以）。不要把你的推理写成规则。
5. synopsis：按故事真实发生的先后顺序，从头到尾把整个故事讲完整，包括起因、每个人的选择和动机、转折、真相、结局，
   600~1500 字。每个关键判断后面用括号标出片中的时间，如（21:15）。不要写成按场景的流水账，要写因果。
6. key_points：观众看完解说必须明白的事实，12~{MAX_KEY_POINTS} 条，按片中出现的时间排序。包括：每个主要人物的身份关系、
   规则、叙事层次的切换（“这段自白是谁在什么时候说的”）、动机、真相和反转的依据、每个主要人物的结局。
   每条：t（片中让观众能看到或听到这件事的时间 mm:ss），kind（rule/identity/layer/truth/outcome/motive 之一），
   text（20~50 字，一个完整的事实，主语是人物，不写“画面里”“镜头”），
   quote（从上面的场景文字里逐字复制的一小段原文做依据，≤30 字，台词行或画面行都可以）。
   关键点是“观众需要明白的事”，不是复述场景（不要写“某人拿着手电筒走进树林”这种动作）。没有明确依据的推断不要列。
7. unclear：片中没交代清楚、或你根据现有内容不确定的地方，最多 10 条。

{scenes_text}{(chr(10) + sub_note(scenes_text)) if has_subtitles(scenes_text) else ""}

输出 JSON：{{"logline": "一句话剧情",
"characters": [{{"name": "龙也", "orig": "タツヤ", "aliases": ["达也"], "look": "金发", "role": "…", "fate": "…",
"fate_quote": "原文片段"}}],
"structure": "…",
"rules": [{{"text": "…", "t": "07:01", "sure": true, "quote": "原文片段"}}],
"synopsis": "…",
"key_points": [{{"t": "21:15", "kind": "identity", "text": "…", "quote": "原文片段"}}],
"unclear": ["…"]}}"""
    last: Exception | None = None
    for _ in range(2):  # a cut-off answer can still parse as a fragment (a list): ask again once
        raw = await writer.ask_json("你是资深的影视剧情分析师，擅长把一部片的完整故事、人物和讲述结构理清楚。只输出 JSON。",
                                    user, temperature=0.2, think=THINK)  # no max_tokens: thinking counts against it
        try:
            sl = clean(raw)
        except ValueError as e:
            last = e
            continue
        check_evidence(sl, scenes_text)
        return sl
    raise last or ValueError("故事线生成失败")


def _norm(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum())


def check_evidence(sl: dict[str, Any], scenes_text: str) -> dict[str, int]:
    """A rule or key point has to quote the film: a quote that is not in the scene text (or no quote) means the model
    reasoned its way there. Such a rule becomes 'sure: false' and such a key point 'inferred': both stay in the
    storyline, marked, but an inferred key point is not made a must-tell event and the writers are told not to state
    the marked ones as facts."""
    hay = _norm(scenes_text)
    bad = 0

    def found(quote: str) -> bool:
        # the quote may fix a transcription error or drop a word: the longest stretch it shares with the film has to cover
        # most of it
        q = _norm(quote)
        if len(q) < 4:
            return False
        if q in hay:
            return True
        m = SequenceMatcher(None, hay, q, autojunk=False).find_longest_match(0, len(hay), 0, len(q))
        return m.size >= max(4, 0.6 * len(q))

    for r in sl.get("rules") or []:
        if r.get("sure", True) and not found(r.get("quote", "")):
            r["sure"], bad = False, bad + 1
    for p in sl.get("key_points") or []:
        if not found(p.get("quote", "")):
            p["inferred"], bad = True, bad + 1
    for c in sl.get("characters") or []:
        if c.get("fate") and "没有交代" not in c["fate"] and not found(c.get("fate_quote", "")):
            c["fate_inferred"], bad = True, bad + 1
    return {"unverified": bad}


async def ensure(writer, work: Path, key: dict[str, Any], scenes_text: str, series_cast: str, cached, hash_fn,
                 report: dict[str, Any], progress=None, episode: bool = False, series_known: str = "") -> dict[str, Any]:
    """The storyline of this film: from the cache next to the work files, or made now. A failure leaves the flow as it
    was before this step existed (no storyline): the error goes to report['storyline'].
    cached / hash_fn: the helpers of the flows that call this (pipeline._cached, pipeline._hash)."""
    async def make() -> dict[str, Any]:
        return await build(writer, scenes_text, series_cast, episode, series_known)

    try:
        if progress:
            progress("通读全片，写出完整故事线…")
        sl = await cached(work / "storyline.json",
                          {**key, "v": VERSION, "scenes": hash_fn(scenes_text), "cast": hash_fn(series_cast),
                           **({"episode": 1} if episode else {}),
                           **({"known": hash_fn(series_known)} if series_known else {})}, make) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("storyline failed: %s", e)
        report["storyline"] = {"error": str(e)[:200]}
        return {}
    if sl:
        (work / "storyline.txt").write_text(to_text(sl), encoding="utf-8")
        report["storyline"] = stats(sl)
    return sl


# --- the storyline as text ---------------------------------------------------------------------------------------

def cast_text(sl: dict[str, Any]) -> str:
    """The people, one line each, for the requests that need the names (the event chain extraction)."""
    rows = []
    for c in sl.get("characters") or []:
        also = f"，转写里也写作{'、'.join(c['aliases'])}" if c.get("aliases") else ""
        rows.append(f"{c['name']}（{c.get('orig', '')}{also}）：{'；'.join(x for x in (c.get('look'), c.get('role')) if x)}")
    return "\n".join(rows)


NO_TITLE = ("", "本片", "未知", "片名")


def clean_title(raw: Any) -> str:
    """The title a model wrote, made fit for a file name and a poster; "" when it is not a title."""
    if isinstance(raw, dict):
        raw = raw.get("title")
    t = re.sub(r"[\\/:*?\"<>|\r\n]+", " ", str(raw or "")).strip(" 　《》“”\"'·-—_")
    t = re.sub(r"\s+", " ", t)
    return t[:24] if 2 <= len(t) <= 40 and t not in NO_TITLE else ""


async def episode_title(writer, logline: str, structure: str = "", series: str = "") -> str:
    """A title for the video when the outline answered "本片": named from the storyline, one small call without thinking.
    "" when there is nothing to name it from or the call fails (the caller then keeps the file name)."""
    if not (logline or "").strip():
        return ""
    user = (f"剧集：{series}\n" if series else "") + f"这一集的剧情：{logline.strip()}\n" + (f"讲述结构：{structure.strip()[:200]}\n" if structure else "") + (
        "给这一集的解说视频起一个标题：6 到 14 个汉字，点出这一集最抓人的事件或矛盾，像“皇后与假笔友”这样，"
        "不要写集数、不要加书名号、不要剧透结局。只输出 JSON：{\"title\": \"…\"}")
    try:
        return clean_title(await writer.ask_json("你是影视解说账号的编辑，擅长起标题。只输出 JSON。", user,
                                                 max_tokens=300, temperature=0.7, retries=1))
    except Exception as e:  # noqa: BLE001 - the file name stays the title
        log.warning("episode title failed: %s", e)
        return ""


def to_text(sl: dict[str, Any], full: bool = True) -> str:
    """Readable form: written to storyline.txt, and given to the writers (full=False leaves out the long synopsis)."""
    if not sl:
        return ""
    out = ["【全片故事线：后面所有写作都以此为准，人名只用这里的写法】"]
    if sl.get("logline"):
        out.append(f"一句话：{sl['logline']}")
    if sl.get("structure"):
        out.append(f"讲述结构：{sl['structure']}")
    if sl.get("characters"):
        out.append("人物：")
        for c in sl["characters"]:
            out.append(f"- {c['name']}" + (f"（{c['orig']}）" if c.get("orig") else "") + "："
                       + "；".join(x for x in (c.get("role"), c.get("look") and "辨认：" + c["look"],
                                               c.get("fate") and "下场：" + c["fate"]
                                               + ("【推断，片中没有明确依据】" if c.get("fate_inferred") else "")) if x))
    if sl.get("rules"):
        out.append("规则/设定：")
        for r in sl["rules"]:
            out.append(f"- {r['text']}" + (f"（{r['t']}）" if r.get("t") else "")
                       + ("" if r.get("sure", True) else "【推测，片中没有明确依据，不要当事实讲】"))
    if full and sl.get("synopsis"):
        out.append("完整故事（按真实发生的顺序）：\n" + sl["synopsis"])
    if sl.get("key_points"):
        out.append("观众必须明白的关键点：")
        for p in sl["key_points"]:
            out.append(f"- [{hms(p['t'])}] {KIND_NAMES.get(p['kind'], p['kind'])}：{p['text']}"
                       + ("【推断，片中没有明确依据，不要当事实讲】" if p.get("inferred") else ""))
    if sl.get("unclear"):
        out.append("片中没交代清楚（不要替它编）：\n" + "\n".join(f"- {x}" for x in sl["unclear"]))
    return "\n".join(out) + "\n"


def stats(sl: dict[str, Any]) -> dict[str, Any]:
    return {"characters": len(sl.get("characters") or []), "rules": len(sl.get("rules") or []),
            "key_points": len(sl.get("key_points") or []), "unclear": len(sl.get("unclear") or []),
            "inferred": sum(1 for p in sl.get("key_points") or [] if p.get("inferred"))
            + sum(1 for r in sl.get("rules") or [] if not r.get("sure", True)),
            "synopsis_chars": len(sl.get("synopsis") or "")}


# --- key points join the event chain ------------------------------------------------------------------------------

def merge_key_points(events: list[dict[str, Any]], sl: dict[str, Any], known: list[str] | None = None) -> dict[str, int]:
    """The key points are must-tell events: an event of the chain that is the same fact is raised to importance 3, any
    other key point is added as an event of its own (importance 3, source 'storyline'). The narration is written from
    the chain and its coverage is checked against it, so what a viewer must understand cannot be left out unnoticed.
    events: the chain before finalize() gave it ids (changed in place).
    known: facts the earlier episodes of a series already made clear (facts.py): a key point that says one of them again is
    not a must-tell event of this episode (the storyline prompt asks not to list them, this is for the ones that slip through)."""
    raised = added = skipped = 0
    for p in sl.get("key_points") or []:
        if p.get("inferred"):
            continue
        t, text = float(p["t"]), p["text"]
        if known and any(SequenceMatcher(None, text, k).ratio() >= SAME_TEXT for k in known):
            skipped += 1
            continue
        same = [e for e in events if abs(e["start"] - t) <= NEAR
                and SequenceMatcher(None, e["text"], text).ratio() >= SAME_TEXT]
        if same:
            for e in same:
                if e["importance"] < 3:
                    e["importance"], raised = 3, raised + 1
            continue
        events.append({"start": t, "text": f"【{KIND_NAMES.get(p['kind'], p['kind'])}】{text}", "importance": 3, "gap": "",
                       "sudden": False, "source": "storyline"})
        added += 1
    return {"raised": raised, "added": added, **({"known_skipped": skipped} if known else {})}
