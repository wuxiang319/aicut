"""The storyboard: the language model writes the narration and the shot list in one go (a shot = one motion
idea, a shot type from shots.py with its on-screen content). Also the editable text form shown in 先看分镜."""

from __future__ import annotations

import json
import re
from typing import Any

from . import shots as shot_lib
from . import styles as style_lib

KINDS = {"explainer": "知识科普", "promo": "产品宣传"}
PACE_SHOT = {"slow": 5.6, "normal": 4.4, "fast": 3.4}   # seconds per shot
CHARS_PER_SEC = 4.3
MOODS = ["科技", "激昂", "轻快", "温情", "史诗", "治愈", "感动", "古风", "忧伤"]

SYSTEM = ("你是顶尖的动态图形（motion graphics）导演兼编剧，擅长把一个话题做成节奏明快、画面灵动的动画短片：每个镜头只讲一个"
          "动作，画面上的字是关键词而不是整句话，解说词口语化、有钩子。只输出 JSON。")

STORY = {
    "explainer": ("知识科普的结构：开场钩子（反常识、问题或惊人数字，3 秒内抓住人）→ 背景 / 为什么重要 → 核心概念 → 原理拆解"
                  "（流程、组成、时间线）→ 例子或数据 → 常见误区对比 → 总结一句话 → 结尾（关注 / 下期见，或一句金句收束）。"),
    "promo": ("产品宣传的结构：开场钩子（用户痛点或一个反问）→ 痛点放大（数字或场景）→ 产品亮相（product 镜头）→ 2~4 个核心卖点"
              "（cards / product 标注 / flow）→ 证明（数据、前后对比）→ 品牌结尾和行动号召（cta，必须是最后一个镜头）。"),
}

SPOKEN = ("解说词口播要求：纯口语、短句，像一位会讲故事的博主；不要 markdown、编号、括号注释、表情；数字、年份、百分比按口语写"
          "（例如“百分之三十五”“二零二四年”）；英文缩写保持原样；不要说“如图所示”“这个镜头”；每个镜头的解说以句号、问号或感叹号结尾。")


class PlanError(RuntimeError):
    pass


def shot_count(duration: float, pace: str) -> int:
    return max(4, min(40, round(duration / PACE_SHOT.get(pace, 4.4))))


def split_script(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?；;])\s*|\n+", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def brief(*, kind: str, topic: str, material: str, script_mode: str, duration: float, pace: str, energy: str,
          narration: bool, style: dict[str, Any], orientation: str, product: dict[str, str], prefs: list[str],
          extra: str) -> tuple[str, list[str]]:
    """The planner's prompt; also returns the numbered sentences of a verbatim script."""
    n = shot_count(duration, pace)
    chars = int(duration * CHARS_PER_SEC)
    sentences: list[str] = []
    rows = [f"视频类型：{KINDS.get(kind, kind)}。目标时长约 {int(duration)} 秒，大约 {n} 个镜头（可以上下浮动 20%）。",
            f"画幅：{ {'portrait': '竖屏 9:16', 'square': '方形 1:1'}.get(orientation, '横屏 16:9') }；视觉风格：{style['name']}——{style['desc']}。",
            f"节奏：{ {'slow': '舒缓', 'fast': '快切'}.get(pace, '标准') }；动感强度：{ {'calm': '克制', 'intense': '炸裂'}.get(energy, '标准') }。",
            STORY.get(kind, STORY["explainer"])]
    if topic:
        rows.append("主题 / 用户的要求：\n" + topic.strip()[:6000])
    if material:
        rows.append("参考资料（事实、数字只能来自这里或公认常识）：\n" + material.strip()[:40000])
    if kind == "promo" and any(product.values()):
        rows.append("产品信息：" + "；".join(f"{k}：{v}" for k, v in product.items() if v))
    if prefs:
        rows.append("用户偏好的画面手法（多用能体现这些的镜头类型）：" + "、".join(prefs))
    if extra:
        rows.append("补充要求：" + extra.strip()[:1500])
    if not narration:
        rows.append("这个视频没有解说配音，只有音乐：narration 一律留空；画面上的文字要能独立把事情讲清楚（每个镜头的文字稍多一点）。")
    elif script_mode == "verbatim":
        sentences = split_script(topic)
        rows.append("用户给了完整的解说稿，必须逐字使用、不能改写、不能增删。下面是编过号的句子；按顺序把它们分给各个镜头"
                    "（每个镜头 1~3 句，每句只用一次，全部用完），镜头的 \"sentences\" 写句子编号，\"narration\" 留空：\n"
                    + "\n".join(f"[{i + 1}] {s}" for i, s in enumerate(sentences)))
    else:
        rows.append(f"解说词总字数约 {chars} 字，按镜头分配（每个镜头 {int(PACE_SHOT.get(pace, 4.4) * CHARS_PER_SEC * 0.6)}~"
                    f"{int(PACE_SHOT.get(pace, 4.4) * CHARS_PER_SEC * 1.3)} 字）。" + SPOKEN)
    rows.append("可用的镜头类型（type）和每种的 content 字段：\n" + shot_lib.catalog_text(kind))
    rows.append(
        "分镜规则：\n"
        "1. 第一个镜头必须是钩子（hook / question / kinetic / stat），最后一个镜头"
        + ("必须是 cta。" if kind == "promo" else "用 cta（品牌或频道名 + 一句收尾）或 hook / quote 收束。") +
        "\n2. 相邻镜头的类型不要相同；同一种类型全片最多用 3 次；多用动感强的类型（kinetic、flow、hub、cards、product、stat）。"
        "\n3. 画面上的文字是关键词和短语，严格遵守每个字段的字数上限；不要把解说词原样搬到画面上。"
        "\n4. 数字只能来自参考资料、产品信息或公认常识；没有可靠数字时不要用 stat / bars / metrics。"
        "\n5. hero 标出全片最重要的 1~3 个镜头（会加冲击效果）。"
        "\n6. 每个镜头的画面要和它的解说讲的是同一件事。")
    schema = ('{"title": "视频标题（≤20字）", "subtitle": "一句话副标题", "mood": "配乐情绪，从这些里选：' + "、".join(MOODS) +
              '", "shots": [{"type": "hook", "content": {…按上面的字段…}, '
              + ('"sentences": [1, 2], ' if sentences else "") + '"narration": "这个镜头的解说词", "hero": false}]}')
    rows.append("输出 JSON：" + schema)
    return "\n\n".join(rows), sentences


async def make_plan(cfg, **kw: Any) -> dict[str, Any]:
    from ..commentary.writer import Writer

    text, sentences = brief(**kw)
    writer = Writer(cfg)
    data = await writer.ask_json(SYSTEM, text, max_tokens=12000, temperature=0.75, think="@anim")
    plan = normalize(data, kind=kw["kind"], sentences=sentences, narration=kw["narration"],
                     product=kw.get("product") or {})
    plan["llm_calls"] = writer.calls
    return plan


def normalize(data: Any, *, kind: str, sentences: list[str], narration: bool, product: dict[str, str],
              max_shots: int = 40, ensure_cta: bool = True) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("shots"), list) or not data["shots"]:
        raise PlanError("大模型没有返回分镜（shots 为空）")
    allowed = set(shot_lib.KIND_SHOTS.get(kind, shot_lib.TYPES))
    out: list[dict[str, Any]] = []
    used: set[int] = set()
    notes: list[str] = []
    for i, s in enumerate(data["shots"][:max_shots]):
        if not isinstance(s, dict):
            continue
        typ = str(s.get("type") or "").strip().lower()
        text = re.sub(r"\s+", " ", str(s.get("narration") or "")).strip()
        if sentences:
            ids = []
            for x in s.get("sentences") or []:
                try:
                    k = int(x) - 1
                except (TypeError, ValueError):
                    continue
                if 0 <= k < len(sentences) and k not in used:
                    used.add(k)
                    ids.append(k)
            text = "".join(sentences[k] for k in sorted(ids))
        if not narration:
            text = ""
        content = shot_lib.normalize(typ, s.get("content")) if typ in allowed else None
        if content is None:
            notes.append(f"镜头 {i + 1}（{typ}）的内容不完整，改成了大字快闪")
            typ, content = shot_lib.fallback(text, str(data.get("title") or ""))
        shot = {"type": typ, "content": content, "narration": text, "hero": bool(s.get("hero"))}
        pts = [int(x) for x in (s.get("points") or []) if str(x).strip().isdigit()] if isinstance(s.get("points"), list) else []
        if pts:   # long films: which numbered points of the material this shot tells (longplan.py checks they are all told)
            shot["points"] = pts
        out.append(shot)
    if sentences:  # sentences the model left out go to the shot of their neighbour, in order
        missing = [k for k in range(len(sentences)) if k not in used]
        if missing:
            notes.append(f"有 {len(missing)} 句解说稿没有分到镜头，已按顺序补进相邻的镜头")
            _redistribute(out, sentences)
    if ensure_cta and kind == "promo" and out[-1]["type"] != "cta":
        brand = product.get("name") or product.get("brand") or str(data.get("title") or "")[:14]
        out.append({"type": "cta", "content": shot_lib.normalize("cta", {"brand": brand or "立即体验",
                                                                          "slogan": product.get("slogan", ""),
                                                                          "action": "立即体验", "url": product.get("url", "")}),
                    "narration": "", "hero": False})
    for i, s in enumerate(out):
        s["id"] = f"s{i + 1:02d}"
        s["idx"] = i
    mood = str(data.get("mood") or "").strip()
    return {"version": 1, "title": re.sub(r"\s+", " ", str(data.get("title") or "")).strip()[:24] or "动画视频",
            "subtitle": re.sub(r"\s+", " ", str(data.get("subtitle") or "")).strip()[:40],
            "mood": mood if mood in MOODS else "科技", "shots": out, "notes": notes}


def _redistribute(shots: list[dict[str, Any]], sentences: list[str]) -> None:
    """Verbatim script: keep the user's order exactly - every sentence once, the shots keep their share."""
    counts = [max(1, len(split_script(s["narration"]))) if s["narration"] else 0 for s in shots]
    total = sum(counts) or len(shots)
    n = len(sentences)
    alloc = [max(0, round(c * n / total)) for c in counts]
    diff = n - sum(alloc)
    k = 0
    while diff != 0 and shots:
        j = k % len(shots)
        if diff > 0:
            alloc[j] += 1
            diff -= 1
        elif alloc[j] > 0:
            alloc[j] -= 1
            diff += 1
        k += 1
    pos = 0
    for s, a in zip(shots, alloc):
        s["narration"] = "".join(sentences[pos:pos + a])
        pos += a


# ---------------------------------------------------------------------------------------------
# editable text (先看分镜)

def to_text(plan: dict[str, Any]) -> str:
    rows = [f"《{plan.get('title', '')}》{plan.get('subtitle', '')}", f"配乐情绪：{plan.get('mood', '科技')}", ""]
    for i, s in enumerate(plan["shots"]):
        t = shot_lib.TYPES[s["type"]]
        rows.append(f"=== 镜头 {i + 1} [{t['name']} {s['type']}]" + (" ★" if s.get("hero") else ""))
        rows.append("画面：" + json.dumps(s["content"], ensure_ascii=False))
        rows.append("解说：" + (s.get("narration") or ""))
        rows.append("")
    return "\n".join(rows).strip() + "\n"


def from_text(text: str, base: dict[str, Any]) -> dict[str, Any]:
    """The edited storyboard back into a plan. Unknown types and broken 画面 lines fall back to 大字快闪."""
    plan = {k: v for k, v in base.items() if k != "shots"}
    lines = (text or "").splitlines()
    if lines:
        m = re.match(r"\s*《(.*?)》(.*)", lines[0])
        if m:
            plan["title"], plan["subtitle"] = m.group(1).strip() or plan.get("title", ""), m.group(2).strip()
    for ln in lines[:4]:
        m = re.match(r"\s*配乐情绪\s*[:：]\s*(\S+)", ln)
        if m and m.group(1) in MOODS:
            plan["mood"] = m.group(1)
    shots: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    field = None
    for ln in lines:
        m = re.match(r"\s*=+\s*镜头\s*\d+\s*\[(.*?)\](.*)", ln)
        if m:
            words = m.group(1).split()
            typ = next((w.lower() for w in reversed(words) if w.lower() in shot_lib.TYPES), "")
            if not typ:
                typ = next((k for k, v in shot_lib.TYPES.items() if v["name"] in m.group(1)), "kinetic")
            cur = {"type": typ, "raw": "", "narration": "", "hero": "★" in m.group(2)}
            shots.append(cur)
            field = None
            continue
        if cur is None:
            continue
        m = re.match(r"\s*画面\s*[:：]\s*(.*)", ln)
        if m:
            cur["raw"], field = m.group(1), "raw"
            continue
        m = re.match(r"\s*解说\s*[:：]\s*(.*)", ln)
        if m:
            cur["narration"], field = m.group(1).strip(), "narration"
            continue
        if field and ln.strip():
            cur[field] = (cur[field] + ("" if field == "narration" else "\n") + ln.strip())
    out = []
    for s in shots:
        try:
            content = shot_lib.normalize(s["type"], json.loads(s["raw"])) if s["raw"].strip() else None
        except ValueError:
            content = None
        typ = s["type"]
        if content is None:
            typ, content = shot_lib.fallback(s["narration"], plan.get("title", ""))
        out.append({"type": typ, "content": content, "narration": s["narration"], "hero": s["hero"]})
    if not out:
        raise PlanError("分镜是空的：每个镜头要以“=== 镜头 N [类型]”开头")
    for i, s in enumerate(out):
        s["id"], s["idx"] = f"s{i + 1:02d}", i
    plan["shots"] = out
    return plan


def style_names() -> dict[str, str]:
    return {k: v["name"] for k, v in style_lib.STYLES.items()}
