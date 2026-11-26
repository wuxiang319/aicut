"""创建 PPT: research text or an outline -> an IBM-styled, editable PPTX with speaker notes.

ppt-master 4.x Quick profile (no design spec / lock / confirmation; one-pass roster; pages hand-authored one at a
time by the model; one lockless final checker; svg_to_pptx --quick-generate), with:

- the IBM look of ibm-ppt-style-skill (palette, fonts, header/footer, component table, logo in the master);
- a layout gallery (gallery/: the 44 structure templates ppt-master 4.x dropped, recoloured and made checker-clean,
  plus hand-made IBM cover / section / ending / icon-card / A-to-B pages) that the model follows per page;
- a visual check (page screenshots to the vision model) and a customer-facing text check;
- speaker notes written from the final pages, then rewritten with humanizer-zh.

    plan (+ optional Tavily research)  -> [plan_only: return the editable outline]
    -> project init + icons -> author pages (2 in order, the rest in parallel)
    -> checker + repair -> visual check + repair -> customer-text check -> final checker
    -> notes + humanize -> total_md_split -> svg_to_pptx -> add_master_logo (exit 3 -> fix pages, re-export)
    -> 作者核对清单.md
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

from ..config import Config, work_dir
from ..tasks import TaskContext
from . import plan as planmod
from . import prompts as P
from . import svgfix
from .tools import PptMakeError, Skills, ask, ask_json, attribution_guard, extract_svg, image_part, run_py, \
    skills, tavily

log = logging.getLogger("aicut.pptmaker")

SCENES = {"executive": "客户高管汇报：结论先行，少而精，强调价值、风险和决策点",
          "technical": "技术方案交流：讲清架构、关键设计和取舍，可以更细",
          "training": "培训：循序渐进，概念 → 方法 → 例子 → 要点回顾",
          "product": "产品介绍：痛点 → 能力 → 场景 → 价值 → 案例"}
EXPAND = {"strict": "严格按输入的大纲和内容，不增加新的观点和事实，只做措辞润色和页面组织",
          "moderate": "适度扩写：补全逻辑和必要的解释，让每页内容充实；新增的事实要有依据（输入或调研资料）",
          "full": "充分扩写：可以补充背景、案例、方法和价值分析，做成完整的方案汇报；新增事实要有依据，没把握的写进 checks"}
NOTE_LEN = {"short": "每页 1-2 句，约 40-80 字", "medium": "每页 3-5 句，约 150-250 字",
            "long": "每页 5-8 句，约 300-450 字"}


def _stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M")


def _safe(name: str, n: int = 40) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name).strip().strip(".")
    return (s[:n] or "演示文稿").strip()


def _slug(page: dict[str, Any], k: int) -> str:
    return f"{k:02d}_{page['role']}"


def _language(lang: str, text: str) -> str:
    if lang == "zh":
        return "简体中文"
    if lang == "en":
        return "English"
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return "简体中文" if cjk >= max(10, len(text) * 0.05) else "English"


def _output_root(cfg: Config, output_dir: str) -> Path:
    if output_dir:
        return Path(output_dir)
    if cfg.get("ppt", "output_dir"):
        return Path(cfg.get("ppt", "output_dir"))
    docs = Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents"
    return docs / "AICut PPT"


# ---------------------------------------------------------------- inputs

SOURCE_EXT = {".docx", ".doc", ".pdf", ".pptx", ".xlsx", ".xlsm", ".md", ".markdown", ".txt", ".csv", ".tsv", ".html",
              ".htm", ".epub", ".rst", ".tex"}
PLAIN_EXT = {".md", ".markdown", ".txt", ".csv", ".tsv"}
MAX_SOURCE_FILES = 60
SOURCE_BUDGET = 52000  # characters of reference material given to the planner


def _expand_sources(items: list[str]) -> tuple[list[Path], list[str]]:
    """Files and folders -> the files to read (folders are searched recursively), plus notes about what was skipped."""
    files: list[Path] = []
    notes: list[str] = []
    for item in items:
        p = Path(item)
        if not p.exists():
            raise PptMakeError(f"找不到附件：{item}")
        if p.is_dir():
            found = sorted(f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in SOURCE_EXT
                           and not f.name.startswith(("~$", ".")) and not any(
                               part.startswith(".") or part in ("node_modules", "__pycache__") for part in f.relative_to(p).parts))
            skipped = sum(1 for f in p.rglob("*") if f.is_file()) - len(found)
            notes.append(f"文件夹 {p}：读取 {len(found)} 个文件" + (f"，{skipped} 个类型不支持的文件已跳过" if skipped else ""))
            files += found
        else:
            files.append(p)
    files = list(dict.fromkeys(files))
    if len(files) > MAX_SOURCE_FILES:
        notes.append(f"一共 {len(files)} 个文件，只读取前 {MAX_SOURCE_FILES} 个（按路径排序）")
        files = files[:MAX_SOURCE_FILES]
    return files, notes


async def _digest(cfg: Config, name: str, text: str, budget: int) -> str:
    """A long file squeezed to about 'budget' characters, keeping every number, name and conclusion."""
    try:
        got = await ask(cfg, [{"role": "user", "content": (
            f"下面是文件《{name}》的内容。压缩成约 {budget} 字的要点摘要：保留所有数字、名称、日期、结论、结构（章节标题），"
            "删掉铺垫、重复和套话；不要添加原文没有的内容。直接输出摘要，不要解释。\n\n" + text[:60000])}],
            temperature=0.2, max_tokens=min(8000, budget * 2))
        return got.strip()
    except PptMakeError:
        return text[:budget // 2] + "\n…（中间省略）…\n" + text[-budget // 2:]


async def _read_sources(cfg: Config, sk: Skills, files: list[str], tmp: Path,
                        keep_chars: int = 0) -> tuple[str, list[str]]:
    """Attachments (files and whole folders) -> Markdown with ppt-master's source_to_md.py (written to tmp, never
    beside the file); every file is shortened to its share of SOURCE_BUDGET. -> (text, notes for the checklist)."""
    paths, notes = _expand_sources(files or [])
    if not paths:
        return "", notes
    out_dir = tmp / "sources"
    out_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(3)

    async def convert(k: int, p: Path) -> tuple[str, str | None]:
        if p.suffix.lower() in PLAIN_EXT:
            return p.name, p.read_text(encoding="utf-8", errors="replace")
        md = out_dir / f"{k:03d}_{p.stem}.md"
        # image flags only exist for PDFs: with other types source_to_md.py stops with an error
        extra = ["--no-images"] if p.suffix.lower() == ".pdf" else []
        async with sem:
            code, text = await run_py(sk, sk.master / "scripts/source_to_md.py", str(p), "-o", str(md), *extra,
                                      timeout=600)
        if not md.exists():
            cands = sorted(out_dir.glob(f"{k:03d}_*.md"), key=lambda x: x.stat().st_mtime)
            md = cands[-1] if cands else md
        if code != 0 or not md.exists():
            err = [ln for ln in text.splitlines() if "ERROR" in ln or "Error" in ln] or text.strip().splitlines()[-1:]
            notes.append(f"{p.name} 读取失败，已跳过：{(err[-1] if err else '')[:160]}")
            return p.name, None
        return p.name, md.read_text(encoding="utf-8", errors="replace")

    converted = await asyncio.gather(*(convert(k, p) for k, p in enumerate(paths)))
    docs = [(n, t) for n, t in converted if t and t.strip()]
    budget = min(8000, max(2500, SOURCE_BUDGET // max(1, len(docs))))  # a longer summary also takes minutes to write
    if keep_chars:   # the caller wants the text itself (an outline to follow, 一键动画视频 without a length limit)
        budget = keep_chars
    sem2 = asyncio.Semaphore(3)

    async def fit(name: str, text: str) -> str:
        if len(text) <= budget:
            return text
        async with sem2:
            notes.append(f"{name}：{len(text)} 字，压缩成约 {budget} 字的要点后参考")
            return await _digest(cfg, name, text, budget)

    fitted = await asyncio.gather(*(fit(n, t) for n, t in docs))
    return "\n\n".join(f"# 附件：{n}\n\n{t}" for (n, _), t in zip(docs, fitted)), notes


def _input_kind(kind: str, text: str) -> str:
    if kind == "outline":
        return "PPT 大纲（每一行或每一组是一页或一个要点，按它的结构组织页面）"
    if kind == "material":
        return "调研材料 / 原始文字（需要提炼、归纳成页面）"
    lines = [x for x in text.splitlines() if x.strip()]
    bullets = sum(1 for x in lines if re.match(r"^\s*([-*•#]|\d+[.、)]|[一二三四五六七八九十]+[、.])", x))
    if lines and bullets / len(lines) > 0.5 and len(text) < 6000:
        return "PPT 大纲（每一行或每一组是一页或一个要点，按它的结构组织页面）"
    return "调研材料 / 原始文字（需要提炼、归纳成页面）"


async def _research(ctx: TaskContext, cfg: Config, source: str, mode: str) -> tuple[str, list[dict[str, str]]]:
    if mode == "off" or not cfg.get("ppt", "tavily_key"):
        return "", []
    ctx.progress(4, "联网调研：确定要查的内容…")
    now = dt.datetime.now()
    data = await ask_json(cfg, [{"role": "user", "content": P.RESEARCH_Q.format(
        now=now.strftime("%Y-%m-%d %H:%M"), ym=f"{now.year} 年 {now.month} 月", source=source[:12000])}],
        temperature=0.2, max_tokens=2000)
    queries: list[str] = []
    news: set[str] = set()
    for item in (data.get("queries") if isinstance(data, dict) else []) or []:
        q, fresh = (item.get("q"), bool(item.get("news"))) if isinstance(item, dict) else (item, False)
        if isinstance(q, str) and q.strip() and q.strip() not in queries:
            queries.append(q.strip())
            if fresh:
                news.add(q.strip())
    if not queries:
        return "", []
    ctx.progress(6, f"联网调研：搜索 {len(queries)} 个问题（Tavily）…")
    found = await tavily(cfg, queries, news=news, days=30)
    sources: list[dict[str, str]] = []
    blocks = []
    for item in found:
        lines = [f"## 查询：{item['query']}"]
        if item["answer"]:
            lines.append(f"摘要：{item['answer']}")
        for r in item["results"][:4]:
            key = r["url"].split("?")[0]
            n = next((i for i, s in enumerate(sources, 1) if s["url"].split("?")[0] == key), 0)
            if not n:
                sources.append({"title": r["title"], "url": r["url"]})
                n = len(sources)
            when = f"［{r['date']}］" if r.get("date") else ""
            lines.append(f"[S{n}] {when}{r['title']}（{r['url']}）：{r['content']}")
        blocks.append("\n".join(lines))
    if not blocks:
        return "", []
    return "\n\n调研资料（联网搜索结果，可以引用其中的事实和数字；引用的写进 checks 让作者核对）：\n" + "\n\n".join(blocks), sources


async def make_plan(ctx: TaskContext, cfg: Config, sk: Skills, *, source: str, input_kind: str, expand: str,
                    pages: int, scene: str, language: str, extra: str, research: str) -> dict[str, Any]:
    research_text, sources = await _research(ctx, cfg, source, research)
    ctx.progress(9, "AI 扩写和规划每一页…")
    today = dt.date.today()
    prompt = P.PLAN.format(
        input_kind=_input_kind(input_kind, source), expand=EXPAND.get(expand, EXPAND["moderate"]),
        scene=SCENES.get(scene, scene), language=language,
        pages=f"{pages} 页左右（含封面和结尾）" if pages else "自动：大纲按大纲的结构；材料一般 10-15 页（含封面和结尾）",
        extra=f"其他要求：{extra}" if extra else "", components=P.COMPONENTS, catalog=planmod.catalog_text(),
        icons=" ".join(planmod.icon_names(sk.master)), date=f"{today.year} 年 {today.month} 月" if "中文" in language
        else today.strftime("%B %Y"), source=source[:60000], research=research_text[:30000])
    data = await ask_json(cfg, [{"role": "system", "content": P.PLAN_SYSTEM}, {"role": "user", "content": prompt}],
                          temperature=0.4, max_tokens=16000)
    plan = planmod.normalize(data, sk.master)
    plan["sources"] = sources
    return plan


# ---------------------------------------------------------------- authoring

def _reference(layout: str) -> str:
    item = planmod.gallery().get(layout) or planmod.gallery()["icon_cards"]
    svg = Path(item["file"]).read_text(encoding="utf-8")
    svg = re.sub(r'\sdata-pptx-bounds="[^"]*"', "", svg)  # bookkeeping, filled in again afterwards
    return svg[:26000]


def _page_brief(plan: dict[str, Any], k: int, *, language: str, layout_source: str,
                done: dict[int, str]) -> list[dict[str, Any]]:
    p = plan["pages"][k - 1]
    total = len(plan["pages"])
    bg = {"cover": "#FFFFFF"}.get(p["role"], "#F8FAFC")
    rules = P.RULES.format(role=p["role"], bg=bg)
    if p["role"] == "toc":
        toc = [f"{x['section']}" for x in plan["pages"] if x["role"] == "section"] or \
              list(dict.fromkeys(x["section"] for x in plan["pages"] if x["section"]))
        points = "\n".join(f"  - {x}" for x in (p["points"] or toc))
    else:
        points = "\n".join(f"  - {x}" for x in p["points"]) or "  （无，按标题和核心信息设计）"
    if layout_source == "free" and p["role"] == "content":
        reference = ("（不用参考布局：按 ppt-master 的组合语法自己设计。先判断这一页的内容关系是 顺序 / 连接 / 从属 / 归属 / 对比 / 交叠 "
                     "中的哪一种，再用卡片、连线、箭头、分区、编号、色条这些原生形状把关系画出来。）")
        layout = "自由组合"
    else:
        reference = _reference(p["layout"])
        layout = p["layout"]
    prev = []
    first_content = next((i for i, x in enumerate(plan["pages"], 1) if x["role"] == "content"), None)
    for i in ([1] if p["role"] in ("section", "ending", "toc") else []) + ([first_content] if first_content else []):
        if i and i != k and i in done:
            prev.append(f"第 {i} 页：\n{done[i][:20000]}")
    consistency = P.CONSISTENCY.format(pages="\n\n".join(prev)) if prev else \
        "这是第一张做的页面，它定下整份 PPT 的视觉语言。"
    text = P.AUTHOR.format(
        page=k, total=total, deck=plan["title"], footer=plan["footer"] or plan["title"], org=plan["org"],
        date=plan["date"], language=language, role=f"{p['role']}（{planmod.ROLES[p['role']]}）",
        section=p["section"] or "—", title=p["title"], subtitle=p["subtitle"] or (plan["subtitle"] if k == 1 else "—"),
        points=points, data=p["data"] or "—", density=p["density"],
        icons=", ".join(p["icons"]) or "（这一页不放图标）", layout=layout, reference=reference,
        consistency=consistency, palette=P.PALETTE, skeleton=P.SKELETON if p["role"] in ("content", "toc") else "",
        rules=rules) + f"\n\n页码写 {k:02d}；页脚写「{plan['footer'] or plan['title']}" + \
        (f" · {p['section']}" if p["section"] else "") + "」。"
    return [{"role": "system", "content": P.AUTHOR_SYSTEM}, {"role": "user", "content": text}]


async def _author(cfg: Config, plan: dict[str, Any], k: int, out: Path, *, language: str, layout_source: str,
                  done: dict[int, str]) -> str:
    messages = _page_brief(plan, k, language=language, layout_source=layout_source, done=done)
    svg = extract_svg(await ask(cfg, messages, temperature=0.5, max_tokens=24000))
    svg = svgfix.repair(svg, plan["pages"][k - 1]["role"])
    out.write_text(svg, encoding="utf-8", newline="\n")
    return svg


async def _fix_page(cfg: Config, plan: dict[str, Any], k: int, path: Path, problems: list[str],
                    image: Path | None = None) -> None:
    p = plan["pages"][k - 1]
    bg = {"cover": "#FFFFFF"}.get(p["role"], "#F8FAFC")
    text = P.REPAIR.format(problems="\n".join(f"- {x}" for x in problems), rules=P.RULES.format(role=p["role"], bg=bg),
                           svg=path.read_text(encoding="utf-8"))
    content: Any = text
    if image and image.exists():
        content = [{"type": "text", "text": text + "\n\n附上这一页现在的截图。"}, image_part(image)]
    svg = extract_svg(await ask(cfg, [{"role": "system", "content": P.AUTHOR_SYSTEM},
                                      {"role": "user", "content": content}],
                                vision=bool(image), temperature=0.3, max_tokens=24000))
    path.write_text(svgfix.repair(svg, p["role"]), encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- checks

SOFT = "【版面】"  # a layout flaw (text past its card, tiny text): repaired when possible, never blocks the export


def _split(problems: dict[str, list[str]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    hard = {k: [e for e in v if not e.startswith(SOFT)] for k, v in problems.items()}
    soft = {k: [e for e in v if e.startswith(SOFT)] for k, v in problems.items()}
    return {k: v for k, v in hard.items() if v}, {k: v for k, v in soft.items() if v}


async def _checker(sk: Skills, project: Path, logo: bool = True) -> dict[str, list[str]]:
    """Blocking problems per SVG file name (ppt-master's final checker + the logo safe zone)."""
    await run_py(sk, sk.master / "scripts/svg_quality_checker.py", str(project), "--quick-generate", "--stage",
                 "final", "--json", timeout=1800)
    report = project / "validation/svg_quality_report.json"
    out: dict[str, list[str]] = {}
    if report.exists():
        data = json.loads(report.read_text(encoding="utf-8"))
        for f in data.get("files") or []:
            if f.get("errors"):
                out[f["file"]] = [str(e)[:400] for e in f["errors"]][:12]
        for issue in data.get("project_issues") or []:
            if isinstance(issue, dict) and str(issue.get("severity", "")).lower() == "error":
                out.setdefault("_project", []).append(str(issue.get("message") or issue)[:300])
    for svg in sorted((project / "svg_output").glob("*.svg")):
        body = svg.read_text(encoding="utf-8")
        hits = svgfix.logo_zone_hits(body) if logo else []
        if hits:
            out.setdefault(svg.name, []).append(
                "右上角 logo 区（x≥1100, y≤64）里有内容，要移走或缩短：" + "；".join(hits))
        over = svgfix.text_overflows(body)
        if over:
            out.setdefault(svg.name, []).append(
                SOFT + "文字超出了它所在的卡片 / 页面（PPT 里不会自动换行，会直接伸到框外）：" + "；".join(over)
                + "。逐行改：缩短措辞，或拆成两行（每行的汉字数 ≤ (卡片宽 − 32) ÷ 字号），不要靠缩小字号")
        tiny = svgfix.small_text(body)
        if len(tiny) >= 3:  # a stray small label is fine; a page full of them is not
            out.setdefault(svg.name, []).append(
                SOFT + f"有 {len(tiny)} 处文字小于 12px，投影时看不清：" + "、".join(tiny[:6]) +
                "。正文改到 14px 以上、标签 12px 以上；放不下就精简文字或减少内容块，不要缩小字号")
    return out


async def _check_and_fix(ctx: TaskContext, cfg: Config, sk: Skills, plan: dict[str, Any], project: Path,
                         files: dict[int, Path], rounds: int, lo: float, hi: float, label: str) -> dict[str, list[str]]:
    problems = await _checker(sk, project, plan.get("logo_check", True))
    by_name = {f.name: k for k, f in files.items()}
    for r in range(rounds):
        bad = {by_name[n]: e for n, e in problems.items() if n in by_name}
        if not bad:
            return {}
        ctx.progress(lo + (hi - lo) * r / max(1, rounds),
                     f"{label}：修正 {len(bad)} 页的问题（第 {r + 1} 轮）…")
        sem = asyncio.Semaphore(max(1, int(cfg.get("ppt", "parallel") or 3)))

        async def one(k: int, errs: list[str]) -> None:
            async with sem:
                try:
                    await _fix_page(cfg, plan, k, files[k], errs)
                except PptMakeError as e:
                    log.warning("fix page %s failed: %s", k, e)
        await asyncio.gather(*(one(k, e) for k, e in bad.items()))
        problems = await _checker(sk, project, plan.get("logo_check", True))
    return problems


async def _visual_review(ctx: TaskContext, cfg: Config, sk: Skills, plan: dict[str, Any], project: Path,
                         files: dict[int, Path], rounds: int, lo: float, hi: float) -> list[str]:
    from .render import render

    notes: list[str] = []
    todo = dict(files)
    for r in range(rounds):
        ctx.progress(lo + (hi - lo) * r / rounds, "看图检查：截图每一页…")
        try:
            shots = await render([todo[k] for k in sorted(todo)], project / "preview", project, sk.master)
        except Exception as e:  # playwright missing etc.: skip the visual check, keep going
            log.warning("preview render failed: %s", e)
            return [f"看图检查没有做：截图失败（{e}）"]
        shot = dict(zip(sorted(todo), shots))
        sem = asyncio.Semaphore(4)
        found: dict[int, list[str]] = {}

        async def review(k: int) -> None:
            async with sem:
                try:
                    d = await ask_json(cfg, [{"role": "system", "content": P.REVIEW_SYSTEM},
                                             {"role": "user", "content": [{"type": "text", "text": P.REVIEW.format(page=k)},
                                                                          image_part(shot[k])]}],
                                       vision=True, temperature=0.1, max_tokens=2000)
                except (PptMakeError, ValueError) as e:
                    log.warning("review page %s: %s", k, e)
                    return
                if isinstance(d, dict) and not d.get("ok", True) and d.get("problems"):
                    found[k] = [str(x) for x in d["problems"]][:8]
        ctx.progress(lo + (hi - lo) * (r + 0.3) / rounds, f"看图检查：AI 检查 {len(todo)} 页…")
        await asyncio.gather(*(review(k) for k in todo))
        if not found:
            break
        log.info("visual review round %d: %s", r, found)
        ctx.progress(lo + (hi - lo) * (r + 0.6) / rounds, f"看图检查：修正 {len(found)} 页…")

        async def fix(k: int) -> None:
            async with sem:
                try:
                    await _fix_page(cfg, plan, k, files[k], found[k], image=shot[k])
                except PptMakeError as e:
                    log.warning("visual fix page %s failed: %s", k, e)
        await asyncio.gather(*(fix(k) for k in found))
        notes = [f"第 {k} 页：" + "；".join(v) for k, v in sorted(found.items())]
        todo = {k: files[k] for k in found}
    return notes


INTERNAL = re.compile(r"(示例|占位|此处|待补充|待确认|TODO|TBD|[Xx]{3,}|Lorem|placeholder|根据(您|你)?(提供的)?(资料|材料)|"
                      r"如下所示|本页(展示|介绍)|icon_grid|icon_cards|kpi_cards|numbered_steps|layout|讲稿|备注|\{\{|\}\})")


async def _client_text(ctx: TaskContext, cfg: Config, files: dict[int, Path]) -> list[str]:
    ctx.progress(72, "检查页面上有没有给作者看的文字…")
    texts = {k: svgfix.visible_texts(f.read_text(encoding="utf-8")) for k, f in files.items()}
    flagged = [f"第 {k} 页疑似：{t}" for k, ts in texts.items() for t in ts if INTERNAL.search(t)]
    pages = "\n\n".join(f"第 {k} 页：\n" + "\n".join(f"  {t}" for t in ts) for k, ts in sorted(texts.items()))
    if flagged:
        pages += "\n\n（规则匹配到的可疑文字：\n" + "\n".join(flagged) + "）"
    try:
        d = await ask_json(cfg, [{"role": "system", "content": P.CLIENT_SYSTEM},
                                 {"role": "user", "content": P.CLIENT.format(pages=pages)}],
                           temperature=0.1, max_tokens=6000)
    except (PptMakeError, ValueError) as e:
        log.warning("client text check failed: %s", e)
        return []
    done = []
    for fx in (d.get("fixes") if isinstance(d, dict) else []) or []:
        try:
            k = int(fx.get("page"))
            old, new = str(fx.get("text") or ""), str(fx.get("replace") or "")
        except (TypeError, ValueError):
            continue
        if k not in files or not old.strip() or old == new:
            continue
        svg, n = svgfix.replace_text(files[k].read_text(encoding="utf-8"), old, new)
        if n:
            files[k].write_text(svg, encoding="utf-8", newline="\n")
            done.append(f"第 {k} 页：「{old}」→「{new or '（删除）'}」（{fx.get('reason', '')}）")
    return done


# ---------------------------------------------------------------- notes

async def _notes(ctx: TaskContext, cfg: Config, sk: Skills, plan: dict[str, Any], project: Path,
                 files: dict[int, Path], *, length: str, language: str, scene: str, humanize: bool) -> None:
    ctx.progress(78, "写每一页的演讲者备注…")
    blocks = []
    for k, f in sorted(files.items()):
        p = plan["pages"][k - 1]
        blocks.append(f"第 {k} 页（{planmod.ROLES[p['role']]}）页面上的文字：\n" +
                      "\n".join(f"  {t}" for t in svgfix.visible_texts(f.read_text(encoding="utf-8"))) +
                      (f"\n  演讲思路：{p['notes_hint']}" if p["notes_hint"] else ""))
    d = await ask_json(cfg, [{"role": "system", "content": P.NOTES_SYSTEM},
                             {"role": "user", "content": P.NOTES.format(length=NOTE_LEN.get(length, NOTE_LEN["medium"]),
                                                                        language=language, scene=SCENES.get(scene, scene),
                                                                        pages="\n\n".join(blocks))}],
                       temperature=0.5, max_tokens=16000)
    notes = {int(n["page"]): str(n.get("text") or "").strip()
             for n in (d.get("notes") if isinstance(d, dict) else []) or [] if str(n.get("page", "")).isdigit()}
    if humanize and sk.humanizer and notes and "中文" in language:
        ctx.progress(82, "讲稿去 AI 味（humanizer-zh）…")
        guide = (sk.humanizer / "SKILL.md").read_text(encoding="utf-8")
        try:
            h = await ask_json(cfg, [{"role": "system", "content": guide},
                                     {"role": "user", "content": P.HUMANIZE.format(
                                         notes=json.dumps({"notes": [{"page": k, "text": v} for k, v in
                                                                     sorted(notes.items())]}, ensure_ascii=False))}],
                               temperature=0.6, max_tokens=16000)
            better = {int(n["page"]): str(n.get("text") or "").strip()
                      for n in (h.get("notes") if isinstance(h, dict) else []) or []
                      if str(n.get("page", "")).isdigit() and str(n.get("text") or "").strip()}
            if len(better) >= len(notes) * 0.8:
                notes.update(better)
        except (PptMakeError, ValueError) as e:
            log.warning("humanize failed: %s", e)
    lines = []
    for k, f in sorted(files.items()):
        text = notes.get(k) or plan["pages"][k - 1]["notes_hint"] or plan["pages"][k - 1]["title"]
        text = re.sub(r"^\s*([-*•]|\d+[.、])\s*", "", text, flags=re.M)
        lines += [f"# {f.stem}", "", text, "", "---", ""]
    (project / "notes").mkdir(exist_ok=True)
    (project / "notes/total.md").write_text("\n".join(lines[:-2]) + "\n", encoding="utf-8")
    code, out = await run_py(sk, sk.master / "scripts/total_md_split.py", str(project), "-q", timeout=300)
    if code != 0:
        raise PptMakeError("拆分讲稿失败（total_md_split.py）：" + out.strip()[-300:])


# ---------------------------------------------------------------- export

async def _export(sk: Skills, project: Path, raw: Path, transition: str) -> None:
    raw.parent.mkdir(parents=True, exist_ok=True)
    args = [str(project), "--quick-generate", "--with-notes", "-o", str(raw), "-t", transition or "fade"]
    code, out = await run_py(sk, sk.master / "scripts/svg_to_pptx.py", *args, timeout=1800)
    if code != 0 or not raw.exists():
        raise PptMakeError("导出 PPTX 失败（svg_to_pptx.py）：" + out.strip()[-500:])


async def _logo(sk: Skills, raw: Path, final: Path, logo: str) -> tuple[int, list[int]]:
    if logo == "none":
        shutil.copy(raw, final)
        return 0, []
    args = [str(raw), "--out", str(final)]
    if logo not in ("", "ibm"):
        args += ["--logo", logo]
    code, out = await run_py(sk, sk.ibm / "scripts/add_master_logo.py", *args, timeout=300)
    if code not in (0, 3):
        raise PptMakeError("加 logo 失败（add_master_logo.py）：" + out.strip()[-300:])
    return code, sorted({int(n) for n in re.findall(r"slide(\d+)\.xml", out)})


def _checklist(path: Path, plan: dict[str, Any], *, pptx: Path, issues: list[str], fixes: list[str],
               review: list[str]) -> None:
    lines = [f"# 作者核对清单：{plan['title']}", "", f"PPT：{pptx.name}（共 {len(plan['pages'])} 页）。"
             "这个文件只给作者看，不在 PPT 里。", ""]
    if plan.get("source_notes"):
        lines += ["## 附件读取情况", ""] + [f"- {x}" for x in plan["source_notes"]] + [""]
    if plan["checks"]:
        lines += ["## 需要核实的事实和数字", ""] + [f"- [ ] {x}" for x in plan["checks"]] + [""]
    if plan.get("sources"):
        lines += ["## 资料来源（联网调研）", ""] + [f"- {s.get('title', '')} {s.get('url', '')}".rstrip()
                                                  for s in plan["sources"]] + [""]
    if fixes:
        lines += ["## 已自动替换的内部文字", ""] + [f"- {x}" for x in fixes] + [""]
    if review:
        lines += ["## 看图检查发现并已尝试修正的问题（请再看一眼这些页）", ""] + [f"- {x}" for x in review] + [""]
    if issues:
        lines += ["## 仍未解决的问题", ""] + [f"- {x}" for x in issues] + [""]
    lines += ["## 每页规划", ""]
    for k, p in enumerate(plan["pages"], 1):
        lines.append(f"{k}. [{planmod.ROLES[p['role']]} · {p['layout']}] {p['title']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def ppt_make(ctx: TaskContext, cfg: Config, sc=None, *, text: str = "", files: list[str] | None = None,
                   input_kind: str = "auto", expand: str = "moderate", pages: int = 0, scene: str = "executive",
                   language: str = "auto", extra: str = "", research: str = "auto", layout_source: str = "gallery",
                   mode: str = "quick", review: bool = True, notes_length: str = "medium", humanize: bool = True,
                   logo: str = "ibm", transition: str = "fade", output_dir: str = "", plan_only: bool = False,
                   plan_text: str | None = None) -> dict[str, Any]:
    sk = skills(cfg)
    await attribution_guard(sk)
    tmp = work_dir(cfg) / "ppt" / _stamp()
    tmp.mkdir(parents=True, exist_ok=True)
    rounds = 3 if mode == "fine" else 2

    # 1. plan
    if plan_text and plan_text.strip():
        plan = planmod.normalize(planmod.from_text(plan_text), sk.master)
        plan["sources"] = planmod.from_text(plan_text).get("sources") or []
        lang = _language(language, plan_text)
    else:
        ctx.progress(2, "读取输入…")
        source = (text or "").strip()
        attached, source_notes = await _read_sources(cfg, sk, files or [], tmp)
        if attached:
            source = (source + "\n\n" + attached).strip()
        if len(source) < 4:
            raise PptMakeError("没有输入内容：请粘贴调研文字或大纲，或者添加附件")
        lang = _language(language, source)
        plan = await make_plan(ctx, cfg, sk, source=source, input_kind=input_kind, expand=expand, pages=pages,
                               scene=scene, language=lang, extra=extra, research=research)
        plan["source_notes"] = source_notes
    plan["logo_check"] = logo != "none"
    (tmp / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    if plan_only:
        body = planmod.to_text(plan)
        return {"plan_text": body, "pages": len(plan["pages"]), "title": plan["title"],
                "summary": f"已规划《{plan['title']}》共 {len(plan['pages'])} 页。修改大纲后再生成。"}

    # 2. project + icons
    root = _output_root(cfg, output_dir)
    deck = root / f"{_safe(plan['title'])}_{_stamp()}"
    deck.mkdir(parents=True, exist_ok=True)
    ctx.progress(14, "建立 ppt-master 项目（Quick）…")
    code, out = await run_py(sk, sk.master / "scripts/project_manager.py", "init", "deck", "--format", "ppt169",
                             "--quick-generate", cwd=deck, timeout=300)
    projects = sorted((deck / "projects").glob("deck_*")) if (deck / "projects").exists() else []
    if code != 0 or not projects:
        raise PptMakeError("建立 ppt-master 项目失败：" + out.strip()[-300:])
    project = projects[-1]
    icons = sorted({f"tabler-outline/{i}" for p in plan["pages"] for i in p["icons"]})
    if icons:
        code, out = await run_py(sk, sk.master / "scripts/icon_sync.py", str(project), *icons, timeout=300)
        if code != 0:
            log.warning("icon_sync: %s", out[-500:])
    (deck / "大纲.txt").write_text(planmod.to_text(plan), encoding="utf-8")

    # 3. pages: the first page and the first content page set the look, the rest follow in parallel
    n = len(plan["pages"])
    files = {k: project / "svg_output" / f"{_slug(p, k)}.svg" for k, p in enumerate(plan["pages"], 1)}
    done: dict[int, str] = {}
    first_content = next((i for i, x in enumerate(plan["pages"], 1) if x["role"] == "content"), None)
    order = [1] + ([first_content] if first_content and first_content != 1 else [])
    finished = 0

    async def author(k: int) -> None:
        nonlocal finished
        try:
            done[k] = await _author(cfg, plan, k, files[k], language=lang, layout_source=layout_source, done=done)
        except PptMakeError:
            done[k] = await _author(cfg, plan, k, files[k], language=lang, layout_source=layout_source, done=done)
        finished += 1
        ctx.progress(16 + 40 * finished / n, f"AI 设计页面：{finished}/{n}（第 {k} 页 {plan['pages'][k - 1]['title'][:16]}）")

    for k in order:
        ctx.progress(16 + 40 * finished / n, f"AI 设计页面：第 {k} 页（定整体风格）…")
        await author(k)
    sem = asyncio.Semaphore(max(1, int(cfg.get("ppt", "parallel") or 3)))

    async def limited(k: int) -> None:
        async with sem:
            await author(k)
    await asyncio.gather(*(limited(k) for k in range(1, n + 1) if k not in done))

    # 4. checks
    issues = await _check_and_fix(ctx, cfg, sk, plan, project, files, rounds, 56, 62, "质检")
    review_notes = await _visual_review(ctx, cfg, sk, plan, project, files, 2 if mode == "fine" else 1, 62, 70) \
        if review else []
    fixes = await _client_text(ctx, cfg, files)
    ctx.progress(75, "最终质检…")
    issues = await _check_and_fix(ctx, cfg, sk, plan, project, files, rounds, 75, 77, "最终质检")
    issues, soft_left = _split(issues)
    if issues:
        detail = "；".join(f"{k}: {v[0]}" for k, v in list(issues.items())[:3])
        raise PptMakeError(f"有 {len(issues)} 页没有通过 ppt-master 质检，无法导出：{detail[:600]}")

    # 5. notes
    await _notes(ctx, cfg, sk, plan, project, files, length=notes_length, language=lang, scene=scene,
                 humanize=humanize)

    # 6. export + logo
    ctx.progress(88, "导出 PPTX（ppt-master svg_to_pptx --quick-generate）…")
    raw = project / "exports" / "deck.pptx"
    final = deck / f"{_safe(plan['title'], 60)}.pptx"
    await _export(sk, project, raw, transition)
    ctx.progress(94, "加 IBM logo 并检查是否被遮挡…" if logo != "none" else "保存…")
    code, covered = await _logo(sk, raw, final, logo)
    leftover: list[str] = []
    if code == 3 and covered:
        ctx.progress(95, f"第 {', '.join(map(str, covered))} 页挡住了 logo，修正后重新导出…")
        for k in covered:
            if k in files:
                await _fix_page(cfg, plan, k, files[k], ["导出后检查发现这一页有形状或文字盖住了右上角的 IBM logo"
                                                         "（x≥1100, y≤64），把那里的内容移走，页眉不要有不透明底条。"])
        if not _split(await _checker(sk, project, plan.get("logo_check", True)))[0]:
            await _export(sk, project, raw, transition)
            code, covered = await _logo(sk, raw, final, logo)
        if code == 3:
            leftover.append(f"第 {', '.join(map(str, covered))} 页的 logo 仍被遮挡，请在 PowerPoint 里把盖住右上角的形状改成无填充")
    leftover += [f"{k}: {'; '.join(v[:2])}" for k, v in issues.items()]
    leftover += [f"{k}（版面，请在 PowerPoint 里看一眼）: " + "; ".join(e.removeprefix(SOFT)[:140] for e in v[:2])
                 for k, v in soft_left.items()]
    checklist = deck / "作者核对清单.md"
    _checklist(checklist, plan, pptx=final, issues=leftover, fixes=fixes, review=review_notes)
    shutil.rmtree(tmp, ignore_errors=True)
    summary = f"PPT 已生成：{final.name}（{n} 页，每页有讲稿）"
    if leftover:
        summary += "\n注意：" + "；".join(leftover)
    return {"pptx": str(final), "folder": str(deck), "project": str(project), "checklist": str(checklist),
            "pages": n, "title": plan["title"], "summary": summary}
