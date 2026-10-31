"""The deck plan (ppt-master Quick's transient roster) and its editable text form for 先确认大纲."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .prompts import ICON_WORDS
from .tools import GALLERY

ROLES = {"cover": "封面", "toc": "目录", "section": "章节", "content": "内容", "ending": "结尾"}
ROLE_OF = {v: k for k, v in ROLES.items()}
IBM_PAGES = {"cover": "封面：大标题 + 右侧章节预览卡", "section": "章节页：大圆号 + 水印数字 + 居中标题",
             "ending": "结尾页：左侧蓝色面板致谢 + 右侧下一步卡片", "icon_cards": "IBM 图标卡：3-6 个并列要点，带图标、水印序号、顶部色条",
             "compare_ab": "IBM 左右对比：现状 vs 目标 / 痛点 vs 解法，中间大箭头"}
DEFAULT_LAYOUT = {"cover": "cover", "toc": "agenda_list", "section": "section", "ending": "ending",
                  "content": "icon_cards"}
DENSITY = ("breathing", "anchor", "dense")


def gallery() -> dict[str, dict[str, Any]]:
    index = json.loads((GALLERY / "index.json").read_text(encoding="utf-8"))
    out = {k: {"file": GALLERY / "ibm" / f"{k}.svg", "summary": v} for k, v in IBM_PAGES.items()}
    for k, v in index.items():
        out[k] = {"file": GALLERY / f"{k}.svg", "summary": v.get("ibm") or v.get("summary", "")}
    return out


def catalog_text() -> str:
    return "\n".join(f"- {k}：{v['summary']}" for k, v in gallery().items())


def icon_names(master: Path) -> list[str]:
    d = master / "templates/icons/tabler-outline"
    return [w for w in ICON_WORDS if (d / f"{w}.svg").exists()]


def normalize(plan: Any, master: Path, max_pages: int = 40) -> dict[str, Any]:
    if not isinstance(plan, dict) or not isinstance(plan.get("pages"), list) or not plan["pages"]:
        raise ValueError("规划里没有页面")
    lay = gallery()
    icons = set(icon_names(master))
    pages = []
    for p in plan["pages"][:max_pages]:
        if not isinstance(p, dict):
            continue
        role = str(p.get("role") or "content").strip().lower()
        role = ROLE_OF.get(role, role)
        if role not in ROLES:
            role = "content"
        layout = str(p.get("layout") or "").strip()
        if role in ("cover", "section", "ending"):
            layout = role
        elif layout not in lay or layout in ("cover", "section", "ending"):
            layout = DEFAULT_LAYOUT[role]
        density = str(p.get("density") or "").strip().lower()
        if density not in DENSITY:
            density = "breathing" if role in ("cover", "section", "ending") else "anchor"
        points = p.get("points") or []
        if isinstance(points, str):
            points = [x.strip(" -•") for x in points.splitlines() if x.strip(" -•")]
        pages.append({
            "role": role, "section": str(p.get("section") or "").strip(), "title": str(p.get("title") or "").strip(),
            "subtitle": str(p.get("subtitle") or "").strip(),
            "points": [str(x).strip() for x in points if str(x).strip()][:12],
            "data": str(p.get("data") or "").strip(), "layout": layout, "density": density,
            "icons": [i for i in (p.get("icons") or []) if isinstance(i, str) and i.strip() in icons][:8],
            "notes_hint": str(p.get("notes_hint") or "").strip(),
        })
    if not pages:
        raise ValueError("规划里没有页面")
    return {"title": str(plan.get("title") or pages[0]["title"] or "演示文稿").strip(),
            "subtitle": str(plan.get("subtitle") or "").strip(),
            "footer": str(plan.get("footer") or plan.get("title") or "").strip()[:24],
            "org": str(plan.get("org") or "IBM Consulting").strip(), "date": str(plan.get("date") or "").strip(),
            "pages": pages, "checks": [str(x) for x in plan.get("checks") or [] if str(x).strip()],
            "sources": plan.get("sources") or []}


def to_text(plan: dict[str, Any]) -> str:
    lines = [f"标题：{plan['title']}", f"副标题：{plan['subtitle']}", f"页脚：{plan['footer']}",
             f"署名：{plan['org']}", f"日期：{plan['date']}", ""]
    for k, p in enumerate(plan["pages"], 1):
        lines.append(f"=== 第 {k} 页 | {ROLES[p['role']]} | {p['layout']} | {p['density']}")
        if p["section"]:
            lines.append(f"章节：{p['section']}")
        lines.append(f"标题：{p['title']}")
        if p["subtitle"]:
            lines.append(f"副标题：{p['subtitle']}")
        if p["points"]:
            lines.append("要点：")
            lines += [f"- {x}" for x in p["points"]]
        if p["data"]:
            lines.append(f"数据：{p['data']}")
        if p["icons"]:
            lines.append("图标：" + ", ".join(p["icons"]))
        if p["notes_hint"]:
            lines.append(f"讲稿思路：{p['notes_hint']}")
        lines.append("")
    if plan["checks"]:
        lines.append("=== 待核实")
        lines += [f"- {x}" for x in plan["checks"]]
        lines.append("")
    if plan.get("sources"):
        lines.append("=== 资料来源")
        lines += [f"- {s.get('title', '')} {s.get('url', '')}".strip() for s in plan["sources"]]
    return "\n".join(lines).rstrip() + "\n"


def from_text(text: str) -> dict[str, Any]:
    head: dict[str, str] = {}
    pages: list[dict[str, Any]] = []
    checks: list[str] = []
    sources: list[dict[str, str]] = []
    cur: dict[str, Any] | None = None
    block = "head"
    key = ""
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r"^===\s*(.*)$", line)
        if m:
            label = m.group(1)
            if label.startswith("待核实"):
                block, cur = "checks", None
            elif label.startswith("资料来源"):
                block, cur = "sources", None
            else:
                parts = [x.strip() for x in label.split("|")]
                cur = {"role": ROLE_OF.get(parts[1], "content") if len(parts) > 1 else "content",
                       "layout": parts[2] if len(parts) > 2 else "", "density": parts[3] if len(parts) > 3 else "",
                       "points": []}
                pages.append(cur)
                block = "page"
            key = ""
            continue
        if not line:
            continue
        if block == "checks":
            checks.append(line.lstrip("-• ").strip())
            continue
        if block == "sources":
            u = re.search(r"https?://\S+", line)
            sources.append({"title": line.lstrip("-• ").replace(u.group(0) if u else "", "").strip(),
                            "url": u.group(0) if u else ""})
            continue
        kv = re.match(r"^(标题|副标题|页脚|署名|日期|章节|要点|数据|图标|讲稿思路)[：:]\s*(.*)$", line)
        if block == "head":
            if kv:
                head[kv.group(1)] = kv.group(2)
            continue
        if cur is None:
            continue
        if kv:
            key = kv.group(1)
            val = kv.group(2)
            field = {"章节": "section", "标题": "title", "副标题": "subtitle", "数据": "data",
                     "讲稿思路": "notes_hint"}.get(key)
            if field:
                cur[field] = val
            elif key == "图标":
                cur["icons"] = [x.strip() for x in re.split(r"[,，、\s]+", val) if x.strip()]
            elif key == "要点" and val:
                cur["points"].append(val)
            continue
        if key == "要点" or line.startswith(("-", "•")):
            cur["points"].append(line.lstrip("-• ").strip())
        elif key in ("数据", "讲稿思路", "副标题"):
            f = {"数据": "data", "讲稿思路": "notes_hint", "副标题": "subtitle"}[key]
            cur[f] = (cur.get(f, "") + "\n" + line).strip()
    return {"title": head.get("标题", ""), "subtitle": head.get("副标题", ""), "footer": head.get("页脚", ""),
            "org": head.get("署名", ""), "date": head.get("日期", ""), "pages": pages, "checks": checks,
            "sources": sources}
