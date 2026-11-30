"""A read-through of the finished narration against everything the film shows (内容通读校对).

Every check before this one looks at a single line: a line against its picture, a line against the event it was written
from. A mistake made while the film was first read - "she sank into the mud, so she suffocated" - is then written into the
storyline, the event chain and the narration alike, and nothing compares it with what the film shows a minute later (the
same woman, head above the mud, screaming). This step reads the narration in order together with the whole film as it is
known (dialogue, descriptions of the dialogue-free stretches, the storyline) and looks for statements the film itself
contradicts, or never supports: a death that is undone a minute later, a person named as someone else, an event given to
the wrong person, a result that is not there. Lines that are wrong are rewritten at once (before the voice is made) and
marked on the timeline with "old line -> new line" so the author can check them."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from . import names as names_lib
from . import visuals as _vl
from .scenes import scene_text
from .scenes import hms

log = logging.getLogger("aicut.commentary.proofread")

CHUNK = 80               # narration lines read per request
EVIDENCE_MAX = 120_000   # characters of film text sent whole; above this each request gets the stretch around its lines
BEFORE_S = 60.0          # evidence window around a chunk: this much before its first line ...
AFTER_S = 900.0          # ... and this much after its last (what happens next is what proves or undoes a claim)
MAX_SHARE = 0.3          # at most this share of the lines are rewritten by one read-through
MIN_KEEP = 0.5           # a rewrite keeps at least this share of the old line's length
EVIDENCE_RE = re.compile(r"\d{1,2}:\d{2}|\bV\d{2,}|\bZ\d{2,}")


def enabled(cfg: Any, param: Any = None) -> bool:
    if param is not None:
        return bool(param)
    try:
        v = cfg.get("commentary", "proofread")
    except (AttributeError, KeyError, StopIteration):
        return True
    return True if v is None else bool(v)


def accept(old: str, new: str, evidence: str, names: list[str] | None = None) -> str:
    """The cleaned new line, or "" when the rewrite is not to be used. names: the cast; a rewrite that takes a name out and
    puts an appearance label in ("姜在熙……" -> "短发伤者……") is refused (the label came from a picture description)."""
    text = _vl.plain(new)
    if not text or text == old.strip() or not EVIDENCE_RE.search(evidence or ""):
        return ""
    if not (8 <= len(text) <= 42) or _vl.is_meta(text) or len(text) < MIN_KEEP * len(old):
        return ""
    if names and names_lib.drops_name(old, text, names):
        return ""
    return text


def checked_units(units: list[Any]) -> list[Any]:
    """The narration lines the read-through can check: not the 前情承接 lines that play over the previous episode (their
    times are on the previous episode's clock, and the material here is this episode's: "57:41" was checked against this
    episode's 57:40 and the recap rewritten as what happens there)."""
    return [u for u in units if u.kind == "narr" and not getattr(u, "source", "")]


def _evidence(scenes: list[Any], segments: list[dict[str, Any]], vis_by: dict[str, list[dict[str, Any]]],
              lo: float, hi: float, whole: str | None) -> str:
    if whole is not None:
        return whole
    ids = {sc.id for sc in scenes if sc.end >= lo - BEFORE_S and sc.start <= hi + AFTER_S}
    return scene_text(scenes, segments, ids, visuals=vis_by)


def _prompt(rows: list[str], evidence: str, storyline: str, cast: str) -> str:
    return f"""你是严谨的影视解说总校对。下面是一部影片的全部素材，和按时间顺序写好的解说词。
请把解说词从头到尾通读一遍，用素材核对：解说里讲的事，片子里是不是真的这样，素材里有没有后面的内容把它推翻。

【素材】每个场景一块：“时间 台词”是语音识别的台词；“[画面 V012 · 8 秒]”开头的行是没有台词的画面里发生的事，由审片员看几帧图写成；★ 表示推动剧情。
{evidence}

{('【故事线】（整部片读下来的人物、下场和结构；它也可能读错，和素材冲突时以素材为准）' + chr(10) + storyline) if storyline else ''}
{('【人物表】' + cast) if cast else ''}

【解说词】编号 | 对应原片时间 | 类型 | 内容
{chr(10).join(rows)}

要查的错误：
1. 结论被后面的素材推翻。最常见的是“死了”：说某人窒息、溺亡、被拖走、当场毙命，而此后的素材里同一个场景、同一个人还在动、喘气、
   呼救、说话，或者后面还出现这个人。沉下去、倒下、不动了、被拖走，都可能是藏身、潜水、昏迷、被救，不等于死亡。
2. 人物对错人。同一个人被叫成了不同的名字，或者把 A 的遭遇安给了 B。素材里的画面描述常只写“女子”“男子”，
   要用衣着、发型、身边的人、前后情节，对照故事线里的“辨认”和下场来判断，不能凭“女子”两个字就认定是谁。
3. 解说说了素材里没有的结果、原因、动作。
4. 已经死亡 / 离开的人后面又出现，或和前后句互相矛盾。

规则：
- 只报有明确依据的错误，拿不准就不报。没问题的句子不要列出来。
- 观点、评论、感慨的句子只核对其中说到的事实，不评判观点本身。
- 同一个错误涉及几句（比如连续几句都把同一个女人叫错了名字，或都说了她死了），这几句都要列出来，各自给出改后的句子。
- 每个错误必须给依据：写素材里的时间或编号和原话（如“76:53 [画面 V159] 女子只露出脑袋仰头呼喊”）。给不出依据的不要报。
- 改后的句子只写素材能支撑的事实：能确定的写确定的，不能确定的就只写看得到的动作，不下“死亡”“窒息”这类结论。
  人名沿用人物表。保持口语，12~28 字；不要比原句短很多，不要写“画面”“镜头”“旁白道出”“字幕显示”。
- 素材里的“男子”“女子”只是审片员认不出人时的外貌称呼，不能当成“解说叫错了人”的依据：原句写了名字，改后的句子也要写名字
  （确实是另一个人就写那个人的名字），不要把名字换成“黑衣男子”“短发女子”这类外貌称呼。
- {names_lib.IDENTITY_RULE}

只输出 JSON：{{"issues": [{{"id": "u_181", "kind": "死亡|人物|无依据|矛盾", "problem": "≤30 字说明哪里错了", "evidence": "素材里的时间/编号和原话", "text": "改后的解说词"}}]}}
没有发现错误时输出 {{"issues": []}}"""


async def run(writer: Any, units: list[Any], scenes: list[Any], segments: list[dict[str, Any]],
              vis_by: dict[str, list[dict[str, Any]]], storyline: str = "", cast: str = "",
              concurrency: int = 4, progress: Any = None, names: list[str] | None = None) -> dict[str, Any]:
    """Reads the narration units (kind "narr") against the film and rewrites the ones that are wrong. Each rewritten unit
    keeps the old line in unit.review["proofread"] = {before, problem, evidence, kind}. Returns the report entry."""
    from .writer import THINK

    narr = checked_units(units)
    names = names if names is not None else names_lib.cast_names(cast)
    stats: dict[str, Any] = {"checked": len(narr), "found": 0, "fixed": 0, "rejected": 0, "fixes": [],
                             "skipped_recap": sum(1 for u in units if u.kind == "narr" and getattr(u, "source", ""))}
    if len(narr) < 8:
        return stats
    whole = scene_text(scenes, segments, visuals=vis_by)
    whole_ok = whole if len(whole) <= EVIDENCE_MAX else None
    chunks = [narr[i:i + CHUNK] for i in range(0, len(narr), CHUNK)]
    sem = asyncio.Semaphore(max(1, concurrency))
    found: list[dict[str, Any]] = []
    done = 0

    async def read(chunk: list[Any]) -> None:
        nonlocal done
        rows = [f"{u.id} | {hms(u.match_start)} | {'讲解句' if u.role == 'explain' else '开场' if u.role == 'hook' else '结尾' if u.role == 'outro' else '解说'} | {u.text}"
                for u in chunk]
        lo, hi = min(u.match_start for u in chunk), max(u.match_start for u in chunk)
        user = _prompt(rows, _evidence(scenes, segments, vis_by, lo, hi, whole_ok), storyline, cast)
        async with sem:
            try:
                data = await writer.ask_json("你是严谨的影视解说总校对，只依据素材判断，不凭印象。只输出 JSON。", user,
                                             think=THINK, max_tokens=6000, temperature=0.2, light=True)
            except Exception as e:  # noqa: BLE001 - the narration stays as it is
                stats["error"] = str(e)[:200]
                return
        issues = data.get("issues") if isinstance(data, dict) else data
        found.extend(i for i in (issues or []) if isinstance(i, dict) and i.get("id") and i.get("text"))
        done += 1
        if progress:
            progress(done / len(chunks))

    await asyncio.gather(*(read(c) for c in chunks))
    by_id = {u.id: u for u in narr}
    cap = max(6, int(len(narr) * MAX_SHARE))
    seen: set[str] = set()
    for it in found:
        stats["found"] += 1
        u = by_id.get(str(it["id"]))
        if u is None or u.id in seen:
            stats["rejected"] += 1
            continue
        new = accept(u.text, str(it["text"]), str(it.get("evidence") or ""), names)
        if not new or stats["fixed"] >= cap:
            stats["rejected"] += 1
            continue
        seen.add(u.id)
        u.review["proofread"] = {"before": u.text, "problem": str(it.get("problem") or "")[:60],
                                 "evidence": str(it.get("evidence") or "")[:160], "kind": str(it.get("kind") or "")}
        stats["fixes"].append({"id": u.id, "before": u.text, "after": new, "kind": str(it.get("kind") or ""),
                               "problem": u.review["proofread"]["problem"], "evidence": u.review["proofread"]["evidence"]})
        u.text = new
        stats["fixed"] += 1
    return stats
