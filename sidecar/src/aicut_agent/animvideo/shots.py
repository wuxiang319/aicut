"""Shot types (blueprints) of the animation video. Each is one motion idea; the storyboard picks one per shot
and fills its fields. The engine (engine.js) draws every type; the model can also design a shot itself
(aishot.py) with the same content.

For every type: what it is for (told to the planner), its fields, how its content is cleaned, how many
reveals ("cues") it has, how long it needs at least, and the sound effect of each reveal."""

from __future__ import annotations

import re
from typing import Any, Callable


def _t(x: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(x if x is not None else "")).strip()[:n]


def _num(x: Any) -> float | None:
    try:
        return float(str(x).replace(",", "").replace("，", "").strip())
    except (TypeError, ValueError):
        return None


def _list(x: Any) -> list[Any]:
    return x if isinstance(x, list) else []


ICONS = ["bolt", "shield", "chart", "clock", "cloud", "chip", "user", "users", "globe", "lock", "rocket", "check",
         "star", "gear", "search", "heart", "leaf", "book", "money", "phone", "chat", "spark", "target", "link"]


def _icon(x: Any) -> str:
    v = _t(x, 12).lower()
    return v if v in ICONS else "spark"


# ---------------------------------------------------------------------------------------------
# normalizers: content dict -> cleaned dict, or None when unusable

def n_hook(c: dict[str, Any]) -> dict[str, Any] | None:
    title = _t(c.get("title"), 18)
    if not title:
        return None
    hl = _t(c.get("highlight"), 8)
    return {"kicker": _t(c.get("kicker"), 14), "title": title, "subtitle": _t(c.get("subtitle"), 28),
            "highlight": hl if hl and hl in title else ""}


def n_kinetic(c: dict[str, Any]) -> dict[str, Any] | None:
    lines = [_t(x, 12) for x in _list(c.get("lines"))]
    lines = [x for x in lines if x][:5]
    if len(lines) < 2:
        return None
    try:
        h = int(c.get("highlight"))
    except (TypeError, ValueError):
        h = len(lines) - 1
    return {"lines": lines, "highlight": max(0, min(len(lines) - 1, h))}


def n_question(c: dict[str, Any]) -> dict[str, Any] | None:
    q = _t(c.get("question"), 24)
    if not q:
        return None
    return {"question": q, "answer": _t(c.get("answer"), 22)}


def n_stat(c: dict[str, Any]) -> dict[str, Any] | None:
    v = _num(c.get("value"))
    if v is None:
        return None
    r = _num(c.get("ratio"))
    return {"value": v, "decimals": 0 if float(v).is_integer() else min(2, len(str(v).split(".")[-1])),
            "prefix": _t(c.get("prefix"), 4), "suffix": _t(c.get("suffix"), 6), "label": _t(c.get("label"), 18),
            "note": _t(c.get("note"), 30), "ratio": max(0.0, min(1.0, r)) if r is not None else None}


def n_metrics(c: dict[str, Any]) -> dict[str, Any] | None:
    items = []
    for x in _list(c.get("items")):
        if not isinstance(x, dict):
            continue
        v = _num(x.get("value"))
        if v is None:
            continue
        items.append({"value": v, "decimals": 0 if float(v).is_integer() else 1, "prefix": _t(x.get("prefix"), 3),
                      "suffix": _t(x.get("suffix"), 5), "label": _t(x.get("label"), 12)})
    if len(items) < 2:
        return None
    return {"title": _t(c.get("title"), 18), "items": items[:4]}


def n_bars(c: dict[str, Any]) -> dict[str, Any] | None:
    items = []
    for x in _list(c.get("items")):
        if not isinstance(x, dict):
            continue
        v = _num(x.get("value"))
        if v is None or v < 0:
            continue
        items.append({"label": _t(x.get("label"), 10), "value": v})
    if len(items) < 2:
        return None
    try:
        h = int(c.get("highlight"))
    except (TypeError, ValueError):
        h = max(range(len(items)), key=lambda i: items[i]["value"])
    items = items[:6]
    return {"title": _t(c.get("title"), 18), "unit": _t(c.get("unit"), 6), "items": items,
            "highlight": max(0, min(len(items) - 1, h))}


def n_flow(c: dict[str, Any]) -> dict[str, Any] | None:
    steps = []
    for x in _list(c.get("steps")):
        if isinstance(x, dict):
            lab = _t(x.get("label"), 8)
            if lab:
                steps.append({"label": lab, "desc": _t(x.get("desc"), 16)})
        elif _t(x, 8):
            steps.append({"label": _t(x, 8), "desc": ""})
    if len(steps) < 3:
        return None
    return {"title": _t(c.get("title"), 18), "steps": steps[:6]}


def n_hub(c: dict[str, Any]) -> dict[str, Any] | None:
    center = _t(c.get("center"), 8)
    items = [_t(x.get("label") if isinstance(x, dict) else x, 8) for x in _list(c.get("items"))]
    items = [x for x in items if x][:6]
    if not center or len(items) < 3:
        return None
    return {"center": center, "items": items}


def n_compare(c: dict[str, Any]) -> dict[str, Any] | None:
    out: dict[str, Any] = {"title": _t(c.get("title"), 18), "verdict": _t(c.get("verdict"), 20)}
    for side, tag in (("left", "过去"), ("right", "现在")):
        s = c.get(side) if isinstance(c.get(side), dict) else {}
        pts = [_t(p, 14) for p in _list(s.get("points"))]
        pts = [p for p in pts if p][:3]
        if not pts:
            return None
        out[side] = {"tag": _t(s.get("tag"), 8) or tag, "points": pts}
    return out


def n_cards(c: dict[str, Any]) -> dict[str, Any] | None:
    items = []
    for x in _list(c.get("items")):
        if not isinstance(x, dict):
            continue
        t = _t(x.get("title"), 8)
        if t:
            items.append({"icon": _icon(x.get("icon")), "title": t, "desc": _t(x.get("desc"), 18)})
    if len(items) < 2:
        return None
    return {"title": _t(c.get("title"), 18), "items": items[:4]}


def n_timeline(c: dict[str, Any]) -> dict[str, Any] | None:
    ev = []
    for x in _list(c.get("events")):
        if not isinstance(x, dict):
            continue
        tm, lab = _t(x.get("time"), 8), _t(x.get("label"), 12)
        if tm and lab:
            ev.append({"time": tm, "label": lab})
    if len(ev) < 3:
        return None
    return {"title": _t(c.get("title"), 18), "events": ev[:6]}


def n_quote(c: dict[str, Any]) -> dict[str, Any] | None:
    text = _t(c.get("text"), 40)
    if not text:
        return None
    hl = _t(c.get("highlight"), 10)
    return {"text": text, "source": _t(c.get("source"), 20), "highlight": hl if hl and hl in text else ""}


def n_product(c: dict[str, Any]) -> dict[str, Any] | None:
    name = _t(c.get("name"), 14)
    if not name:
        return None
    ui = _t(c.get("ui"), 10).lower()
    calls = [_t(x, 10) for x in _list(c.get("callouts"))]
    return {"name": name, "tagline": _t(c.get("tagline"), 22),
            "ui": ui if ui in ("dashboard", "mobile", "chat", "web") else "dashboard",
            "callouts": [x for x in calls if x][:4]}


def n_cta(c: dict[str, Any]) -> dict[str, Any] | None:
    brand = _t(c.get("brand"), 14)
    if not brand:
        return None
    return {"brand": brand, "slogan": _t(c.get("slogan"), 22), "action": _t(c.get("action"), 10),
            "url": _t(c.get("url"), 32)}


# ---------------------------------------------------------------------------------------------

def _count(key: str, extra: int = 0, base: int = 0) -> Callable[[dict[str, Any]], int]:
    return lambda c: base + len(c.get(key) or []) + extra


TYPES: dict[str, dict[str, Any]] = {
    "hook": {
        "name": "开场大标题", "norm": n_hook, "cues": lambda c: 2, "min": 3.2,
        "sfx": ["impact", "sparkle"],
        "use": "开场、章节开头或结尾：一句有冲击力的大标题，逐字砸入/升起，光线扫过",
        "fields": '{"kicker": "≤14字小标签", "title": "≤18字主标题", "subtitle": "≤28字副标题，可空", "highlight": "title 里要变色强调的词，可空"}',
    },
    "kinetic": {
        "name": "大字快闪", "norm": n_kinetic, "cues": _count("lines"), "min": 2.6,
        "sfx": ["pop"],
        "use": "把一句话拆成 2~5 个短语，跟着节拍一个个砸到屏幕上（动感最强，适合观点、痛点、口号）",
        "fields": '{"lines": ["≤12字短语", "..."], "highlight": 要强调的短语下标(从0开始)}',
    },
    "question": {
        "name": "设问悬念", "norm": n_question, "cues": lambda c: 2 if c.get("answer") else 1, "min": 3.0,
        "sfx": ["glitch", "chime"],
        "use": "抛出一个问题制造悬念（巨大问号、打字机），可以紧接着揭晓答案",
        "fields": '{"question": "≤24字问题", "answer": "≤22字答案，可空"}',
    },
    "stat": {
        "name": "核心数字", "norm": n_stat, "cues": lambda c: 2, "min": 3.4,
        "sfx": ["whoosh_short", "ping"],
        "use": "一个震撼的关键数字：大号数字滚动、进度环填满（数字必须来自素材或常识，不要编造）",
        "fields": '{"value": 数字, "prefix": "前缀如 ¥", "suffix": "单位如 % / 亿 / 倍", "label": "≤18字说明", "note": "≤30字补充，可空", "ratio": 0~1 的占比（能表示成比例时填，否则不填）}',
    },
    "metrics": {
        "name": "多指标卡", "norm": n_metrics, "cues": _count("items"), "min": 3.6,
        "sfx": ["pop"],
        "use": "2~4 个数字指标并列，卡片逐个弹出、数字滚动",
        "fields": '{"title": "≤18字", "items": [{"value": 数字, "prefix": "", "suffix": "单位", "label": "≤12字"}]}',
    },
    "bars": {
        "name": "数据条形图", "norm": n_bars, "cues": _count("items", base=1), "min": 3.8,
        "sfx": ["whoosh_short"],
        "use": "2~6 项数据对比：条形依次生长、数值滚动、最突出的一项高亮",
        "fields": '{"title": "≤18字", "unit": "单位", "items": [{"label": "≤10字", "value": 数字}], "highlight": 高亮项下标}',
    },
    "flow": {
        "name": "流程链路", "norm": n_flow, "cues": _count("steps", extra=1, base=1), "min": 4.2,
        "sfx": ["pop"],
        "use": "3~6 个步骤 / 环节 / 因果链：节点依次点亮、连线画出、光点沿链路流过",
        "fields": '{"title": "≤18字", "steps": [{"label": "≤8字", "desc": "≤16字，可空"}]}',
    },
    "hub": {
        "name": "中心辐射", "norm": n_hub, "cues": _count("items", base=1), "min": 3.8,
        "sfx": ["impact", "pop"],
        "use": "一个核心概念和它的 3~6 个组成部分 / 特征 / 应用：中心出现后卫星节点连线弹出并缓慢环绕",
        "fields": '{"center": "≤8字核心概念", "items": ["≤8字", "..."]}',
    },
    "compare": {
        "name": "左右对比", "norm": n_compare, "cues": lambda c: 3 if c.get("verdict") else 2, "min": 4.2,
        "sfx": ["whoosh_short", "whoosh", "chime"],
        "use": "两种做法 / 新旧方案 / 误区与真相的对比：左边出现后变暗打叉，右边滑入发光打勾，最后给结论",
        "fields": '{"title": "≤18字，可空", "left": {"tag": "≤8字", "points": ["≤14字"]}, "right": {"tag": "≤8字", "points": ["≤14字"]}, "verdict": "≤20字结论，可空"}',
    },
    "cards": {
        "name": "要点卡片", "norm": n_cards, "cues": _count("items", base=1), "min": 3.8,
        "sfx": ["whoosh_short"],
        "use": "2~4 个并列要点 / 功能 / 优势：带图标的卡片从纵深 3D 飞入排开，讲到哪张哪张放大",
        "fields": '{"title": "≤18字", "items": [{"icon": "图标名", "title": "≤8字", "desc": "≤18字"}]}，图标名只能用：' + "/".join(ICONS),
    },
    "timeline": {
        "name": "时间轴", "norm": n_timeline, "cues": _count("events"), "min": 4.2,
        "sfx": ["click"],
        "use": "3~6 个按时间顺序的事件 / 发展阶段：镜头沿时间轴平移，站点依次点亮",
        "fields": '{"title": "≤18字", "events": [{"time": "≤8字如 1956年", "label": "≤12字"}]}',
    },
    "quote": {
        "name": "金句定义", "norm": n_quote, "cues": lambda c: 2, "min": 3.4,
        "sfx": ["typing", "chime"],
        "use": "一句定义、名言或总结金句：大引号落下，文字逐字显现，关键词变色",
        "fields": '{"text": "≤40字", "source": "≤20字出处，可空", "highlight": "text 里要强调的词，可空"}',
    },
    "product": {
        "name": "产品界面", "norm": n_product, "cues": lambda c: 1 + len(c.get("callouts") or []), "min": 4.2,
        "sfx": ["whoosh_cinematic", "pop"],
        "use": "产品亮相：用代码画的设备和界面（电脑窗口或手机）带 3D 倾斜入场，功能标注气泡依次弹出",
        "fields": '{"name": "≤14字产品名", "tagline": "≤22字", "ui": "dashboard|mobile|chat|web", "callouts": ["≤10字功能点"]}',
    },
    "cta": {
        "name": "品牌结尾", "norm": n_cta, "cues": lambda c: 3, "min": 3.6,
        "sfx": ["impact", "sparkle", "chime"],
        "use": "结尾：品牌标志拼合、口号、行动按钮（产品宣传必用；科普可用于“关注/下期见”）",
        "fields": '{"brand": "≤14字品牌或频道名", "slogan": "≤22字", "action": "≤10字按钮文字，可空", "url": "≤32字网址，可空"}',
    },
}

KIND_SHOTS = {
    "explainer": ["hook", "question", "kinetic", "stat", "hub", "flow", "timeline", "bars", "metrics", "compare",
                  "cards", "quote", "cta"],
    "promo": ["hook", "question", "kinetic", "stat", "product", "cards", "metrics", "compare", "flow", "bars", "quote",
              "cta"],
}


def catalog_text(kind: str) -> str:
    rows = []
    for k in KIND_SHOTS.get(kind, list(TYPES)):
        t = TYPES[k]
        rows.append(f"- {k}（{t['name']}）：{t['use']}。content = {t['fields']}")
    return "\n".join(rows)


def normalize(typ: str, content: Any) -> dict[str, Any] | None:
    if typ not in TYPES or not isinstance(content, dict):
        return None
    try:
        return TYPES[typ]["norm"](content)
    except Exception:  # noqa: BLE001 - a malformed field: the caller falls back
        return None


def cue_count(typ: str, content: dict[str, Any]) -> int:
    return max(1, int(TYPES[typ]["cues"](content)))


def fallback(text: str, title: str = "") -> tuple[str, dict[str, Any]]:
    """A shot whose content is unusable becomes 大字快闪 from its narration (or a title card)."""
    parts = [p for p in re.split(r"[，。！？、；：,.!?;:\s]+", text or "") if p]
    lines = []
    for p in parts:
        while len(p) > 12:
            lines.append(p[:10])
            p = p[10:]
        if p:
            lines.append(p)
    lines = [x for x in lines if len(x) >= 2][:4]
    if len(lines) >= 2:
        return "kinetic", {"lines": lines, "highlight": len(lines) - 1}
    return "hook", {"kicker": "", "title": _t(title or text or "要点", 18), "subtitle": "", "highlight": ""}
