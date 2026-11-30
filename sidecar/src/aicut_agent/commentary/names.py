"""Who is who in the narration: names instead of "the man in black".

The vision model that describes the dialogue-free stretches cannot tell who a face belongs to; it writes what it sees
("黑衣男子", "长发女子"). Those labels then travel into the narration, and the later rewrites (read-through, picture
review) even replaced a name the writer had got right with the label of the picture ("姜在熙染血倒在急救现场里" ->
"救护车旁短发伤者坐在车里……"). The viewer knows the heroine by her name and hears about "a short-haired injured person".

This module holds the parts that need no model:
- what an appearance label is, and when a rewrite has swapped a name for one (`drops_name`: such a rewrite is refused);
- the face-cluster codes the vision model is given ("黑衣男子〔F07〕"), resolved to names once the clusters are named;
- a label that is not a name ("刺青男子") must not go into the cast list as a person;
and `relabel`: one text pass after the storyline, where the people of the film are known with how they look, that puts
the names (or, for people who have none, what they are: 保镖, 打手, 警察) in place of the appearance labels of the picture
descriptions."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

log = logging.getLogger("aicut.commentary.names")

# the nouns an appearance label ends with
PERSON_NOUN = (r"(?:男子|女子|男人|女人|男性|女性|青年|少女|少年|男孩|女孩|老人|老者|老妇|老太|大汉|壮汉|伤者|身影|人影|"
               r"男生|女生|中年人|年轻人|西装男|眼镜男|中年男|中年女|黑衣人|神秘人|陌生人|蒙面人)")
LABEL = re.compile(PERSON_NOUN)
# a whole "name" that is only a label: 刺青男子, 黑衣人, 戴帽男子
_LABEL_NAME = re.compile(r"[\u4e00-\u9fff]{0,8}" + PERSON_NOUN)

# How the narration names people, for every prompt that writes or rewrites a line (the user's rule: a person without a name
# is called by what they are, not by how they look)
IDENTITY_RULE = ("人物称呼：人物表里的人一律用名字（画面描述里的“黑衣男子”“长发女子”能对上人物表里谁，就写谁的名字）；"
                 "没有名字的人按身份称呼（保镖、打手、警察、医生、护士、司机、店员、记者、路人），"
                 "不要用“黑衣男子”“长发女子”这类外貌称呼，只有身份也看不出时才用最简短的外貌；"
                 "原句里已经写了名字的，改写后还用这个名字，不要换成外貌称呼。")

# face-cluster codes in the picture descriptions: "〔F07:黑衣男子〕推开门" (faces.py) - the person whose face is cluster F07,
# called by their look until the cluster has a name. Only the descriptions carry them; scene_text shows the label.
MARK = re.compile(r"〔(F\d{2,3})(?:[:：]([^〔〕]{0,16}))?〕")
_CUT_MARK = re.compile(r"〔F?\d{0,3}(?:[:：][^〔〕]{0,16})?$")   # a code cut off by a length limit


def strip_marks(text: str) -> str:
    """The text as a reader sees it: every code replaced by the label it carries."""
    return _CUT_MARK.sub("", MARK.sub(lambda m: m.group(2) or "", text or ""))


def is_label_name(name: str) -> bool:
    """True when a "character name" is only an appearance label (刺青男子, 黑衣人)."""
    return bool(_LABEL_NAME.fullmatch(str(name or "").strip()))


def names_in(text: str, names: list[str]) -> set[str]:
    return {n for n in names if n and len(n) >= 2 and n in (text or "")}


def drops_name(old: str, new: str, names: list[str]) -> bool:
    """True when a rewrite took a character's name out of a line and put an appearance label in ("姜在熙……" -> "短发伤者……")
    instead of another name. A rewrite that names someone else (the line had the wrong person) is not this."""
    lost = names_in(old, names) - names_in(new, names)
    if not lost or names_in(new, names) - names_in(old, names):
        return False
    return len(LABEL.findall(new or "")) > len(LABEL.findall(old or ""))


def cast_names(*sources: Any) -> list[str]:
    """Names from cast lists: [{name: …}] lists, or the "名字（orig）…；名字…" text of the registry / the outline."""
    out: list[str] = []
    for src in sources:
        if isinstance(src, list):
            got = [str(c.get("name") or "").strip() for c in src if isinstance(c, dict)]
        else:
            got = []
            for part in re.split(r"[；;\n]", str(src or "")):
                # only an entry that starts with a name followed by its original name or a colon ("姜在熙（강재희）…",
                # "姜在熙：…"): a piece of a note between two "；" is not a name
                m = re.match(r"\s*[-•]?\s*([\u4e00-\u9fff·]{2,8})[（(：:]", part)
                if m:
                    got.append(m.group(1))
        for n in got:
            if n and len(n) >= 2 and n not in out and not is_label_name(n):
                out.append(n)
    return out


def resolve_marks(text: str, named: dict[str, str]) -> str:
    """"〔F07:黑衣男子〕拔出刀" with F07 = 姜在熙 -> "姜在熙拔出刀"; a code without a name keeps its label."""
    return _CUT_MARK.sub("", MARK.sub(lambda m: named.get(m.group(1)) or m.group(2) or "", text or ""))


def marked_codes(text: str) -> list[str]:
    return [m.group(1) for m in MARK.finditer(text or "")]


# --- the text pass after the storyline (C) ----------------------------------------------------------------------------
BATCH = 40
MIN_KEEP = 0.6


def _ok(old: str, new: str, names: list[str]) -> bool:
    """A relabelled description keeps what happens; only the way a person is called may change."""
    from .review_guard import rewrite_ok

    if not new or len(new) < MIN_KEEP * len(old) or len(new) > 1.6 * len(old) + 12:
        return False
    if names_in(new, names) - names_in(old, names) and not LABEL.search(old) and not MARK.search(old):
        return False          # a name came in where there was nobody to name
    if drops_name(old, new, names):
        return False
    return rewrite_ok(old, new)


async def relabel(writer: Any, visuals: list[dict[str, Any]], cast_rows: str, names: list[str],
                  segments: list[dict[str, Any]], concurrency: int = 4) -> dict[str, Any]:
    """The picture descriptions that still call someone by their look are rewritten with the names of the cast (people
    without a name: by what they are), in place. cast_rows: one line per person with their look ("辨认：短发"). Returns stats
    for the report: {checked, changed, refused}."""
    todo = [v for v in visuals if v.get("kind") != "sub" and LABEL.search(v.get("text", ""))]
    stats: dict[str, Any] = {"checked": len(todo), "changed": 0, "refused": 0}
    if not todo or not cast_rows.strip():
        return stats
    sem = asyncio.Semaphore(max(1, concurrency))

    def said_near(v: dict[str, Any]) -> str:
        a, b = float(v["start"]), float(v["end"])
        lines = [s["text"].strip() for s in segments if a - 40 <= float(s["end"]) <= a + 0.5][-2:]
        lines += [s["text"].strip() for s in segments if b - 0.5 <= float(s["start"]) <= b + 25][:2]
        return " / ".join(lines)[:160]

    async def one(batch: list[dict[str, Any]], before: str) -> None:
        rows = [f"{v['id']} | {v['start'] // 60:.0f}:{v['start'] % 60:02.0f} | {strip_marks(v['text'])} | 前后台词：{said_near(v) or '（无）'}"
                for v in batch]
        user = f"""下面是一部影片里没有台词的段落的画面描述，由看不清人脸的审片员写成，人物常被叫成“黑衣男子”“长发女子”。
现在整部片已经读完，知道了都有谁、长什么样。请把这些外貌称呼换成正确的称呼：
1. 能确定是人物表里的谁，就换成他的名字（依据：人物表里的辨认特征、前后台词点到的人、同一场戏前后段落里已经认出的人）；
2. 不在人物表里、没有名字的人，看得出身份就按身份称呼（保镖、打手、警察、医生、护士、司机、店员、记者、路人）；
3. 拿不准是谁、也看不出身份的，保持原样，不要猜；
4. 只改称呼，事情、动作、地点、物件和先后一字不改，不加新内容。
人物表：
{cast_rows}
{('前面已经认出的段落（沿用同样的认人结果）：' + chr(10) + before) if before else ''}

编号 | 时间 | 画面描述 | 前后台词
{chr(10).join(rows)}

只列出改了的段落。只输出 JSON：{{"items": [{{"id": "V012", "text": "改后的画面描述"}}]}}；都不用改时输出 {{"items": []}}"""
        async with sem:
            try:
                data = await writer.ask_json("你是细心的影视审片员，负责认人。只输出 JSON。", user, temperature=0.2)
            except Exception as e:  # noqa: BLE001 - the descriptions stay as they are
                stats["error"] = str(e)[:200]
                return
        got = {str(x.get("id")): str(x.get("text") or "").strip()
               for x in ((data.get("items") if isinstance(data, dict) else data) or []) if isinstance(x, dict)}
        for v in batch:
            new = got.get(v["id"])
            if not new or new == strip_marks(v["text"]):
                continue
            from .visuals import plain

            new = plain(new)
            if _ok(strip_marks(v["text"]), new, names):
                v.setdefault("text_before_names", v["text"])
                v["text"] = new[:160]
                stats["changed"] += 1
            else:
                stats["refused"] += 1

    todo.sort(key=lambda v: float(v["start"]))
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    named = [v for v in visuals if v.get("kind") != "sub" and names_in(v.get("text", ""), names) and not LABEL.search(v.get("text", ""))]

    def before_of(batch: list[dict[str, Any]]) -> str:
        t0 = float(batch[0]["start"])
        prior = [v for v in named if t0 - 300 <= float(v["start"]) < t0][-6:]
        return "\n".join(f"- {strip_marks(v['text'])}" for v in prior)

    await asyncio.gather(*(one(b, before_of(b)) for b in batches))
    return stats
