"""Long films (时长 "不限制"): the material decides the length. A user's outline or document of any size is cut at
its headings into parts of about CHUNK_WEIGHT characters; every part gets its own storyboard (the language model
writes 8~30 shots covering everything in it) and the parts are written side by side; a short call names the film.
The parts are joined in order, a chapter card opens every part after the first."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from . import plan as plan_lib
from . import shots as shot_lib

log = logging.getLogger("aicut.animvideo.long")

CHUNK_WEIGHT = 1500      # characters of material per part (a short line counts as MIN_LINE: an outline has many lines)
MIN_LINE = 100
MAX_SOURCE = 240_000     # characters read at most (about 1000 shots, over an hour)
MAX_CHUNK_SHOTS = 30
LONG_TOPIC = 1500        # a topic longer than this is the material itself (a pasted outline)
UNLIMITED_ABOVE = 240    # seconds: a longer wish than this is "no limit" (one call cannot write more than ~40 shots)


def _pieces(line: str, limit: int) -> list[str]:
    """A very long line cut at sentence ends into pieces of at most `limit` characters."""
    if len(line) <= limit:
        return [line]
    out, cur = [], ""
    for part in re.split(r"(?<=[。！？!?；;])", line):
        if cur and len(cur) + len(part) > limit:
            out.append(cur)
            cur = ""
        while len(part) > limit:   # no punctuation at all
            out.append(part[:limit])
            part = part[limit:]
        cur += part
    if cur:
        out.append(cur)
    return out


def split_source(text: str, target: int = CHUNK_WEIGHT) -> list[str]:
    """Material -> parts. Cuts at a heading once a part has a quarter of the target, never inside a sentence."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    weight = 0
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            if cur and cur[-1] != "":
                cur.append("")
            continue
        heading = line.lstrip().startswith("#")
        for piece in _pieces(line, int(target * 0.8)):
            w = max(len(piece), MIN_LINE)
            if cur and (weight + w > target * 1.25 or (heading and weight >= target * 0.25)):
                chunks.append(cur)
                cur, weight = [], 0
            cur.append(piece)
            weight += w
            heading = False
    if cur:
        chunks.append(cur)
    out = ["\n".join(c).strip() for c in chunks]
    return [c for c in out if c]


def chunk_title(chunk: str, i: int) -> str:
    for line in chunk.splitlines():
        s = line.strip()
        if s.startswith("#"):
            s = s.lstrip("#").strip()
            if s and not s.startswith("附件"):
                return s[:24]
    for line in chunk.splitlines():
        s = re.sub(r"^[#\-*\d.、)\s]+", "", line).strip()
        if s:
            return s[:20]
    return f"第 {i + 1} 段"


def source_of(topic: str, material: str, script_mode: str) -> tuple[str, str, bool]:
    """-> (the material to follow, the user's own words as context, cut?). A pasted script / outline is the material."""
    topic = (topic or "").strip()
    if script_mode == "verbatim":
        return topic, "", len(topic) > MAX_SOURCE
    parts, ctx = [], topic
    if material.strip():
        parts.append(material.strip())
    if len(topic) > LONG_TOPIC or not parts:
        parts.append(topic)
        ctx = topic[:300] if len(topic) > LONG_TOPIC else ""
    src = "\n\n".join(p for p in parts if p)
    return src[:MAX_SOURCE], ctx, len(src) > MAX_SOURCE


def numbered(chunk: str) -> tuple[str, list[tuple[int, str]]]:
    """The part with every point (a line that is not a heading) numbered [1], [2]… -> (text for the prompt, [(number, line)])."""
    out, points = [], []
    for line in chunk.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#") or len(s) < 6:
            out.append(s)
            continue
        points.append((len(points) + 1, s))
        out.append(f"[{len(points)}] {s}")
    return "\n".join(out), points


def chunk_brief(i: int, n: int, chunk: str, heads: list[str], sentences: list[str], *, kw: dict[str, Any],
                context: str, only: list[tuple[int, str]] | None = None) -> str:
    """only: a second ask for the points the first storyboard of this part left out (shots for those points only)."""
    kind, style = kw["kind"], kw["style"]
    rows = [f"视频类型：{plan_lib.KINDS.get(kind, kind)}，这是一部很长的片子，分成 {n} 段（章节）来写，现在写第 {i + 1} 段。"
            f"画幅：{ {'portrait': '竖屏 9:16', 'square': '方形 1:1'}.get(kw['orientation'], '横屏 16:9') }；"
            f"视觉风格：{style['name']}——{style['desc']}。",
            f"节奏：{ {'slow': '舒缓', 'fast': '快切'}.get(kw['pace'], '标准') }；"
            f"动感强度：{ {'calm': '克制', 'intense': '炸裂'}.get(kw['energy'], '标准') }。",
            plan_lib.STORY.get(kind, plan_lib.STORY["explainer"]) + "（这一段是全片的一部分，只做自己这一段该做的事。）"]
    if context:
        rows.append("用户的要求 / 背景：\n" + context[:LONG_TOPIC])
    if kind == "promo" and any(kw["product"].values()):
        rows.append("产品信息：" + "；".join(f"{k}：{v}" for k, v in kw["product"].items() if v))
    if kw["prefs"]:
        rows.append("用户偏好的画面手法：" + "、".join(kw["prefs"]))
    if kw["extra"]:
        rows.append("补充要求：" + kw["extra"].strip()[:1500])
    rows.append("全片各段标题（只用来了解上下文，不要讲别的段的内容）：\n"
                + "\n".join(f"{k + 1}. {h}" + ("  ← 现在写这一段" if k == i else "") for k, h in enumerate(heads[:80])))
    if sentences:
        rows.append("这一段是用户写好的解说稿，必须逐字使用、不能改写、不能增删。下面是编过号的句子；按顺序把它们分给各个镜头"
                    "（每个镜头 1~3 句，每句只用一次，全部用完），镜头的 \"sentences\" 写句子编号，\"narration\" 留空：\n"
                    + "\n".join(f"[{k + 1}] {s}" for k, s in enumerate(sentences)))
    elif only:
        rows.append("你上一次写这一段的分镜时漏掉了下面这些要点（方括号里是它们在这一段里的编号）。现在只为这些要点写镜头，"
                    "其余的已经写好了，不要重复：\n" + "\n".join(f"[{k}] {t}" for k, t in only))
    else:
        rows.append("这一段的资料（每个带 [编号] 的是一个要点，必须全部讲到，一个都不能漏；数字和事实只能来自资料，不要编造）：\n"
                    + numbered(chunk)[0])
    if not kw["narration"]:
        rows.append("这个视频没有解说配音，只有音乐：narration 一律留空；画面上的文字要能独立把事情讲清楚。")
    elif not sentences:
        rows.append("解说：资料是提纲 / 要点式的，就把每个要点展开讲成 2~4 句口语；资料是详细的文章，就提炼最重要的信息，不要照读原文。"
                    "每个镜头的解说 15~45 字。" + plan_lib.SPOKEN)
    rows.append("可用的镜头类型（type）和每种的 content 字段：\n" + shot_lib.catalog_text(kind))
    if only:
        rows.append(f"分镜规则：为上面的每个要点至少写一个镜头（points 里写编号），共 {len(only)}~{2 * len(only)} 个镜头；不要章节标题卡，不要 cta；"
                    "相邻镜头类型不要相同。")
        rows.append('输出 JSON：{"section": "", "shots": [{"type": "kinetic", "content": {…按上面的字段…}, "points": [编号], '
                    '"narration": "这个镜头的解说词", "hero": false}]}')
        return "\n\n".join(rows)
    first = ("第一个镜头是全片的钩子（hook / question / kinetic / stat）。" if i == 0 else
             f"第一个镜头必须是章节标题卡：type=hook，kicker 写“第 {i + 1} 章”，title 是这一段的标题（≤18 字），narration 用一句话引入这一段。")
    last = ("最后一个镜头" + ("必须是 cta（品牌 + 行动号召）。" if kind == "promo" else "用 cta（品牌或频道名 + 一句收尾）或 quote 收束全片。")
            if i == n - 1 else "最后一个镜头不要用 cta，也不要做全片总结，直接收在这一段的最后一个要点上。")
    rows.append("分镜规则：\n"
                f"1. 每个带 [编号] 的要点至少有一个镜头讲到，镜头的 points 里写它讲了哪些编号（一个镜头讲相邻的 1~3 个要点；一个要点内容多就分成几个镜头）。"
                f"这一段最多 {MAX_CHUNK_SHOTS} 个镜头。\n"
                f"2. {first}{last}\n"
                "3. 相邻镜头的类型不要相同；同一种类型在本段最多用 4 次；多用动感强的类型（kinetic、flow、hub、cards、stat、timeline）。\n"
                "4. 画面上的文字是关键词和短语，严格遵守每个字段的字数上限，不要把解说词原样搬到画面上。\n"
                "5. 没有可靠数字时不要用 stat / bars / metrics。hero 在本段标出 0~2 个最重要的镜头。\n"
                "6. 每个镜头的画面要和它的解说讲的是同一件事。")
    rows.append('输出 JSON：{"section": "这一段的小标题（≤18字）", "shots": [{"type": "hook", "content": {…按上面的字段…}, '
                + ('"sentences": [1, 2], ' if sentences else '"points": [1, 2], ') + '"narration": "这个镜头的解说词", "hero": false}]}')
    return "\n\n".join(rows)


def missing_points(shots: list[dict[str, Any]], points: list[tuple[int, str]]) -> list[tuple[int, str]]:
    told = {k for s in shots for k in s.get("points", [])}
    return [(k, t) for k, t in points if k not in told]


def insert_extra(shots: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shots for left-out points go in front of the first shot that tells a later point (else before a closing shot)."""
    out = list(shots)
    for e in extra:
        k = min(e.get("points") or [0])
        at = next((j for j, s in enumerate(out) if s.get("points") and min(s["points"]) > k), None)
        if at is None:
            at = len(out) - 1 if out and out[-1]["type"] in ("cta", "quote") and not out[-1].get("points") else len(out)
        out.insert(at, e)
    return out


def fallback_shots(chunk: str, narration: bool) -> list[dict[str, Any]]:
    """A part the model could not storyboard: its sentences, two by two, as big-type shots."""
    text = re.sub(r"^#+\s*", "", chunk, flags=re.M)
    sents = plan_lib.split_script(text)
    size = max(2, -(-len(sents) // MAX_CHUNK_SHOTS))
    out = []
    for k in range(0, len(sents), size):
        said = "".join(sents[k:k + size])
        typ, content = shot_lib.fallback(said)
        out.append({"type": typ, "content": content, "narration": said if narration else "", "hero": False})
    return out


async def make_plan_long(cfg: Any, *, progress: Callable[[float, str], None] | None = None, jobs: int = 3,
                         **kw: Any) -> dict[str, Any]:
    from ..commentary.writer import Writer

    verbatim = kw["script_mode"] == "verbatim" and kw["narration"]
    src, context, cut = source_of(kw["topic"], kw["material"], "verbatim" if verbatim else "ai")
    chunks = split_source(src)
    if not chunks:
        raise plan_lib.PlanError("没有可以做成动画的内容")
    n = len(chunks)
    heads = [chunk_title(c, i) for i, c in enumerate(chunks)]
    writer = Writer(cfg)
    notes: list[str] = []
    if cut:
        notes.append(f"资料太长，只用了前 {MAX_SOURCE // 10000} 万字")
    sem = asyncio.Semaphore(max(1, jobs))
    done = 0
    results: list[dict[str, Any] | None] = [None] * n
    if progress:
        progress(0.0, f"资料分成 {n} 段，AI 逐段写分镜（{cfg.get('llm', 'chat_model')}）…")

    async def cover(i: int, data: dict[str, Any]) -> None:
        """Every numbered point of the part must be told: ask once more for what is missing, then make shots of the lines."""
        points = numbered(chunks[i])[1]
        if not points or not any(s.get("points") for s in data["shots"]):
            return   # the model gave no numbers: coverage cannot be checked
        miss = missing_points(data["shots"], points)
        if not miss:
            return
        extra: list[dict[str, Any]] = []
        try:
            raw = await writer.ask_json(plan_lib.SYSTEM, chunk_brief(i, n, chunks[i], heads, [], kw=kw, context=context, only=miss),
                                        max_tokens=10000, temperature=0.75, think="@anim")
            extra = plan_lib.normalize(raw, kind=kw["kind"], sentences=[], narration=kw["narration"], product=kw["product"],
                                       max_shots=2 * len(miss) + 2, ensure_cta=False)["shots"]
            extra = [e for e in extra if e["type"] not in ("cta",)]
        except Exception as e:  # noqa: BLE001 - the lines themselves are used below
            log.warning("part %d/%d: asking for the left-out points failed: %s", i + 1, n, e)
        data["shots"] = insert_extra(data["shots"], extra)
        still = missing_points(data["shots"], points)
        if still:
            made = []
            for k, line in still:
                said = re.sub(r"^[-*\d.、)\s]+", "", line).strip()
                typ, content = shot_lib.fallback(said)
                made.append({"type": typ, "content": content, "narration": said if kw["narration"] else "", "hero": False,
                             "points": [k]})
            data["shots"] = insert_extra(data["shots"], made)
            data["notes"].append(f"第 {i + 1} 段（{heads[i]}）有 {len(still)} 个要点 AI 没讲到，用原文做成了大字快闪")
        if len(miss) > len(still):
            log.info("part %d/%d: %d left-out points were added by a second ask", i + 1, n, len(miss) - len(still))

    async def one(i: int) -> None:
        nonlocal done
        sentences = plan_lib.split_script(chunks[i]) if verbatim else []
        prompt = chunk_brief(i, n, chunks[i], heads, sentences, kw=kw, context=context)
        data: dict[str, Any] | None = None
        err = ""
        async with sem:
            for _try in range(2):
                try:
                    raw = await writer.ask_json(plan_lib.SYSTEM, prompt, max_tokens=14000, temperature=0.75, think="@anim")
                    part = plan_lib.normalize(raw, kind=kw["kind"], sentences=sentences, narration=kw["narration"],
                                              product=kw["product"], max_shots=MAX_CHUNK_SHOTS, ensure_cta=False)
                    data = {"section": re.sub(r"\s+", " ", str(raw.get("section") or "")).strip()[:20] or heads[i],
                            "shots": part["shots"], "notes": part["notes"]}
                    if not sentences:
                        await cover(i, data)
                    break
                except Exception as e:  # noqa: BLE001 - asked once more, then the part is made from its own sentences
                    err = str(e)[:120]
                    log.warning("part %d/%d storyboard failed: %s", i + 1, n, e)
        if data is None:
            notes.append(f"第 {i + 1} 段（{heads[i]}）AI 没写成分镜（{err}），用原文逐句做了大字快闪")
            data = {"section": heads[i], "shots": fallback_shots(chunks[i], kw["narration"]), "notes": []}
        results[i] = data
        done += 1
        if progress:
            progress(done / n, f"AI 写分镜：{done}/{n} 段")

    async def head() -> dict[str, Any]:
        ask = (f"给这部{plan_lib.KINDS.get(kw['kind'], '')}长视频起标题。" + (f"用户的要求：{context[:600]}\n" if context else "")
               + "各段标题：\n" + "\n".join(f"{k + 1}. {h}" for k, h in enumerate(heads[:80]))
               + f"\n配乐情绪从这些里选：{'、'.join(plan_lib.MOODS)}。"
               '输出 JSON：{"title": "≤20字", "subtitle": "≤30字", "mood": "…"}')
        try:
            d = await writer.ask_json(plan_lib.SYSTEM, ask, max_tokens=1500, think="@anim")
            return d if isinstance(d, dict) else {}
        except Exception as e:  # noqa: BLE001 - the title falls back to the first heading
            log.warning("title call failed: %s", e)
            return {}

    head_data, _ = await asyncio.gather(head(), asyncio.gather(*(one(i) for i in range(n))))
    shots: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    for i, r in enumerate(results):
        assert r is not None
        part = r["shots"]
        if i > 0 and part and part[0]["type"] != "hook":   # every part after the first opens with its chapter card
            part = [{"type": "hook", "content": shot_lib.normalize("hook", {"kicker": f"第 {i + 1} 章", "title": r["section"]}),
                     "narration": "", "hero": False}] + part
        sections.append({"title": r["section"], "shot": len(shots)})
        shots += part
        notes += r["notes"]
    if kw["kind"] == "promo" and shots and shots[-1]["type"] != "cta":
        brand = kw["product"].get("name") or kw["product"].get("brand") or str(head_data.get("title") or "")[:14]
        shots.append({"type": "cta", "content": shot_lib.normalize("cta", {"brand": brand or "立即体验", "slogan": kw["product"].get("slogan", ""),
                                                                           "action": "立即体验", "url": kw["product"].get("url", "")}),
                      "narration": "", "hero": False})
    for i, s in enumerate(shots):
        s["id"], s["idx"] = f"s{i + 1:02d}", i
    mood = str(head_data.get("mood") or "").strip()
    clean = lambda v, k: re.sub(r"\s+", " ", str(v or "")).strip()[:k]  # noqa: E731
    return {"version": 1, "title": clean(head_data.get("title"), 24) or heads[0], "subtitle": clean(head_data.get("subtitle"), 40),
            "mood": mood if mood in plan_lib.MOODS else "科技", "shots": shots, "notes": notes, "sections": sections,
            "parts": n, "llm_calls": writer.calls}
