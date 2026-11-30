"""HyperFrames 动态图形, AI 自由创作: the language model designs a motion-graphics page itself (one
HyperFrames composition, HTML + GSAP), looking at the slide, its text and the narration with exact
times, with a hand-made page (hf_example.html, the P05 sample) as the quality bar.

    write -> lint + validate (runtime errors) + inspect (text overflow) -> up to 2 repair rounds
    -> render (hfmotion.render_html). Callers fall back to the fixed template, then to PowerPoint.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

import httpx

from . import llmcall
from .config import Config
from .tasks import TaskContext

log = logging.getLogger("aicut.hfai")

EXAMPLE = Path(__file__).with_name("hf_example.html")

SYSTEM = ("你是顶尖的动态图形设计师和前端工程师，用 HyperFrames（HTML + GSAP，逐帧渲染成视频）给演示文稿做解说视频的动态页。"
          "你的作品要像发布会、纪录片片头那样有设计感和节奏感，而不是把 PPT 的元素挨个淡入。")

RULES = """技术规范（必须遵守，否则渲染失败）：
1. 只输出一个完整的 HTML 文件（<!doctype html> 开头），不要解释，不要 markdown 代码块。
2. 画布 1920×1080。根元素：<div id="root" data-composition-id="main" data-start="0" data-duration="{duration}" data-width="1920" data-height="1080">，
   html/body/#root 都是 1920×1080、overflow:hidden。
3. 用 GSAP：<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>。只建一条暂停的时间线
   const tl = gsap.timeline({{ paused: true }})，最后 window.__timelines = window.__timelines || {{}}; window.__timelines["main"] = tl;
   所有动画都放在这条时间线上，用绝对时间位置（tl.to(..., t)），总长不超过 {duration} 秒。
4. 渲染是按时间“跳帧”的：禁止 setTimeout / setInterval / requestAnimationFrame / Date / Math.random（要随机就用固定种子的简单伪随机）、
   禁止 CSS animation / transition、禁止 <video> <audio> <img>（图片和图标用 SVG 或 CSS 画）、禁止加载其它外部资源。
   数字滚动用 tl.to(obj, {{v: 目标, onUpdate(){{ el.textContent = ... }}}}) 这种由时间线驱动的写法。
5. DOM 在脚本里同步建好（可以用 innerHTML），不要等事件。
6. 字体：font-family: "Microsoft YaHei", sans-serif（数字可以用 "Consolas", monospace）。所有文字都在画面内，左右至少留 100px、
   上下至少留 50px；文字不能超出它的框（定宽的框要给够宽度，或用 white-space:nowrap 加足够宽度）。正文字号不小于 26px。
7. 不要放 logo、页眉页脚之外的水印；不要出现“第几页/幻灯片”字样以外的多余说明。"""

CRAFT = """创作要求：
- 先读懂这一页想说明什么（它的主张、结构和逻辑关系），再决定画面怎么讲：不必照搬 PPT 版式，可以重新组织（链路、分层、
  对比、计数、占比条、聚光、划掉错误观点、标签点亮对应节点……），但内容和用词要忠实于幻灯片，不要编造数据。
- 节奏跟着解说走：下面给了每一段解说的开始和结束时间，讲到什么，画面就在那一刻出现或高亮什么；讲到总结时做一次全局的收束
  （整体点亮、光点扫过、关键结论放大）。不要在解说还没讲到时就把所有内容摆出来，也不要讲完了画面还在空等。
- 整页从头到尾都要有动感：背景有缓慢漂移的光斑或网格、顶部条和底部进度条、大号半透明页码水印；入场用 back.out / expo.out
  等有弹性的缓动，元素之间有 stagger；关键时刻加光环扩散、颜色闪变、缩放强调。
- 配色以给定的主色为主（和 PPT 一致），辅以少量对比色；浅色背景就深色字，保证文字清楚。
- 参考范例（一个评价很好的页面）的设计语言和手法，但要根据这一页的内容重新创作，不要照抄范例的布局和文字。"""


def _text_call_payload(cfg: Config, messages: list[dict[str, Any]], vision: bool,
                       think: str | None = None) -> tuple[str, str, dict[str, Any]]:
    from .ai.llm import _endpoint

    base, key = _endpoint(cfg, "llm")
    model = (cfg.get("llm", "vision_model") or cfg.get("llm", "chat_model")) if vision else cfg.get("llm", "chat_model")
    payload = {"model": model, "messages": messages, "temperature": 0.7, "max_tokens": 16000}
    if think:   # a kind of call with its own thinking setting (commentary/tuning.py): the thinking counts towards max_tokens
        from .commentary import tuning
        llmcall.apply(cfg, payload, None, tuning.think_force(cfg, think))
        effort = str(payload.get("reasoning_effort") or "")
        payload["max_tokens"] += 14000 if llmcall.thinks_fully(cfg, payload) else \
            {"medium": 6000, "high": 14000}.get(effort, 0)
        return base, key, payload
    return base, key, llmcall.apply(cfg, payload)


async def ask_text(cfg: Config, messages: list[dict[str, Any]], vision: bool, think: str | None = None) -> str:
    base, key, payload = _text_call_payload(cfg, messages, vision, think)
    timeout = max(600.0, float(cfg.get("llm", "timeout") or 120))
    last = ""
    async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {key}"},
                                 timeout=httpx.Timeout(timeout, connect=20)) as client:
        for _attempt in range(2):
            try:
                r = await llmcall.send(cfg, client, payload)
            except httpx.HTTPError as e:
                last = f"大模型接口连接失败：{e}"
                continue
            if r.status_code >= 400:
                last = f"大模型接口 HTTP {r.status_code}: {r.text[:300]}"
                if llmcall.is_rejection(r.status_code, r.text, payload):
                    llmcall.drop(payload, r.text)
                    continue
                if r.status_code in (400, 401, 403, 404):
                    break
                continue
            return r.json()["choices"][0]["message"].get("content") or ""
    raise RuntimeError(last or "大模型调用失败")


def extract_html(text: str) -> str:
    m = re.search(r"```(?:html)?\s*(<!doctype.*?</html>)\s*```", text, re.S | re.I)
    if m:
        return m.group(1)
    a = text.lower().find("<!doctype")
    if a < 0:
        a = text.lower().find("<html")
    b = text.lower().rfind("</html>")
    if a < 0 or b < a:
        raise RuntimeError("大模型没有返回完整的 HTML")
    return text[a:b + 7]


def fix_contract(html: str, duration: float) -> str:
    """Small mechanical fixes the model often gets wrong."""
    html = re.sub(r'data-duration="[^"]*"', f'data-duration="{duration}"', html, count=1)
    if 'data-composition-id="main"' not in html:
        html = re.sub(r'<div id="root"', '<div id="root" data-composition-id="main" data-start="0"', html, count=1)
    if "__timelines" not in html:
        html = html.replace("</body>", '<script>window.__timelines = window.__timelines || {};'
                                      ' if (typeof tl !== "undefined") window.__timelines["main"] = tl;</script></body>')
    return html


def brief(slide: dict[str, Any], *, duration: float, offset: float, page: int, total: int, deck: str,
          palette: dict[str, str], kind: str) -> str:
    """What the designer needs to know about this page."""
    segs = []
    for k, seg in enumerate(slide.get("segments") or []):
        t0 = float(seg.get("t0") or 0) + offset
        t1 = float(seg.get("t1") or t0 + 2) + offset
        segs.append(f"  第 {k + 1} 段 {t0:.2f}s ~ {t1:.2f}s：{seg.get('text', '')}")
    units = "\n".join(f"  [{u['n']}] {u.get('kind')}：{(u.get('text') or '').strip()[:500]}" for u in slide.get("units") or [])
    hint = {"flow": "流程 / 链路 / 架构分层", "compare": "对比", "metrics": "数字指标", "opener": "封面 / 章节 / 结尾",
            "none": "（AI 判断为普通页，但用户要求做成动态图形）"}.get(kind, kind)
    return (f"演示文稿《{deck}》第 {page} 页（共 {total} 页）。这一页的类型：{hint}。\n"
            f"视频时长 {duration:.2f} 秒；前 {offset:.2f} 秒是上一页转场过来的时间，主要内容从 {offset:.2f}s 开始。\n"
            f"主色 {palette.get('a')}，背景 {palette.get('bg', '#f4f7fb')}，文字 {palette.get('ink', '#161616')}，"
            f"辅助色 {palette.get('ok')} {palette.get('warn')}。\n"
            f"幻灯片上的文字（按内容块）：\n{units or '  （见截图）'}\n"
            f"解说词和时间（画面节奏要对上）：\n" + "\n".join(segs) +
            f"\n页脚可以写：{deck} · {page:02d} / {total:02d}")


async def _check(folder: Path, exe: str) -> list[str]:
    """Errors from lint, validate (runtime) and inspect (layout); [] = clean."""
    from .hfmotion import HF_VERSION, _command

    import os

    env = dict(os.environ)
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    problems: list[str] = []
    for args in (["lint", "--json"], ["validate", "--json", "--no-contrast"], ["inspect", "--json"]):
        cmd = _command(exe, ["--yes", f"hyperframes@{HF_VERSION}", *args])
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(folder), env=env, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, limit=1 << 22,
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 240)
        except asyncio.TimeoutError:
            proc.kill()
            problems.append(f"{args[0]} 超时")
            continue
        text = out.decode("utf-8", "replace")
        found = _errors(text)
        if found:
            problems += [f"[{args[0]}] {e}" for e in found]
        elif proc.returncode not in (0, None) and args[0] != "inspect":
            problems.append(f"[{args[0]}] exit {proc.returncode}: " + text.strip()[-600:])
    return problems[:20]


def _errors(text: str) -> list[str]:
    """Error-level findings from a --json report (tolerant of the exact schema)."""
    a = text.find("{")
    data: Any = None
    if a >= 0:
        try:
            data = json.loads(text[a:text.rfind("}") + 1])
        except ValueError:
            data = None
    out: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            sev = str(x.get("severity") or x.get("level") or x.get("type") or "").lower()
            msg = x.get("message") or x.get("text") or x.get("description")
            if msg and sev in ("error", "fatal", "exception", "pageerror", "console-error"):
                where = x.get("selector") or x.get("element") or x.get("file") or ""
                out.append(f"{msg} {where}".strip()[:300])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(data)
    return list(dict.fromkeys(out))


async def create(ctx: TaskContext, cfg: Config, slide: dict[str, Any], folder: Path, *, duration: float,
                 offset: float, page: int, total: int, deck: str, palette: dict[str, str], kind: str,
                 label: str, lo: float, hi: float) -> Path:
    """Writes folder/index.html (cached: same page + times = same file). Raises when it cannot be made clean."""
    from .hfmotion import npx, write_project

    exe = npx()
    if not exe:
        raise RuntimeError("没有找到 Node.js 的 npx")
    info = brief(slide, duration=duration, offset=offset, page=page, total=total, deck=deck, palette=palette,
                 kind=kind)
    key = __import__("hashlib").sha1((info + cfg.get("llm", "chat_model") + EXAMPLE.read_text(encoding="utf-8"))
                                     .encode()).hexdigest()[:16]
    done = folder / "ai.key"
    if (folder / "index.html").exists() and done.exists() and done.read_text() == key:
        return folder / "index.html"
    rules = RULES.format(duration=duration)
    user: list[dict[str, Any]] = [{"type": "text", "text": (
        f"{info}\n\n{CRAFT}\n\n{rules}\n\n下面是参考范例（另一页，时长 37.6 秒）：\n" + EXAMPLE.read_text(encoding="utf-8")
        + "\n\n最后附上这一页幻灯片的截图。现在输出这一页的完整 HTML。")}]
    img = Path(slide.get("image") or "")
    if img.exists():
        user.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(img.read_bytes()).decode()}})
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    ctx.progress(lo, f"{label}：AI 设计动态图形（1~3 分钟）…")
    html = fix_contract(extract_html(await ask_text(cfg, messages, vision=img.exists())), duration)
    for round_ in range(3):
        write_project(folder, html)
        ctx.progress(lo + (hi - lo) * (0.5 + 0.15 * round_), f"{label}：检查动画能否正常渲染…")
        problems = await _check(folder, exe)
        if not problems:
            done.write_text(key)
            return folder / "index.html"
        log.info("hf ai page %s round %d problems: %s", page, round_, problems)
        if round_ == 2:
            break
        ctx.progress(lo + (hi - lo) * (0.6 + 0.15 * round_), f"{label}：AI 修正检查出的问题（第 {round_ + 1} 次）…")
        messages = messages[:2] + [
            {"role": "assistant", "content": html},
            {"role": "user", "content": "HyperFrames 检查报告了这些问题，请修正后重新输出完整 HTML（只输出 HTML）：\n"
                                        + "\n".join(problems) + "\n\n" + rules}]
        html = fix_contract(extract_html(await ask_text(cfg, messages, vision=False)), duration)
    raise RuntimeError("AI 写的动态图形没有通过检查：" + "；".join(problems[:3])[:300])
