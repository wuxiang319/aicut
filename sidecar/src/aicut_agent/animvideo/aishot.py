"""Shots the language model designs itself. It writes only the shot (scoped CSS + one AE.custom() function) on
top of the engine, so the background, transitions, timing, fonts and the HyperFrames contract stay ours:

    write -> static rules -> HyperFrames check of the shot on its own -> (vision review of 3 frames)
    -> up to 2 repair rounds -> or the template shot of the same type."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .. import hfmotion
from ..config import Config
from . import compose
from . import shots as shot_lib

log = logging.getLogger("aicut.animvideo.ai")
EXAMPLE = Path(__file__).with_name("ai_example.html")

SYSTEM = ("你是顶尖的动态图形设计师（motion designer）兼前端工程师，用 HTML + GSAP 给动画短片设计单个镜头。你的镜头要像发布会大屏、"
          "科技频道片头那样灵动、有层次、有节奏，而不是 PPT 式的元素依次淡入。")

API = """运行环境（引擎已经做好的部分，你不要重复做）：
- 背景、转场、片头片尾、配音、字幕、音效都由引擎负责。你只设计这个镜头的前景动画。
- 你的代码：AE.custom("S", function (S) { ... }); 在函数里把元素建在 S.cam 里（S.cam 是 W×H 的绝对定位容器），
  所有动画都加到 S.tl 上（这个镜头自己的时间线，0 = 镜头开始，S.T = 镜头时长），用绝对时间位置：S.tl.fromTo(el, {...}, {...}, 时间)。
- S 里有：tl, cam, shake（cam 的父层，只在冲击时用）, T, W, H, u（尺寸单位：u = min(W,H)/1080，所有像素尺寸都乘 u）, P（配色：
  P.bg P.bg2 P.ink P.muted P.a P.b P.c P.card P.line）, B（安全区 {x, y, w, h, cx, cy, bottom}，所有文字和主体必须在 B 里；B 下面是字幕区）,
  cues（出场时间数组，第 i 个要素在 cues[i] 落地，和解说对齐）, beats（镜头内的音乐节拍时间）, c（这个镜头的内容 JSON）, slam（true 时可以在最重要的
  一刻调用一次 AE.slam(S, t)）, idx, total, tall（竖屏）, wide（横屏）, AE。
- CSS 变量：var(--disp) 标题字体、var(--body) 正文字体、var(--num) 数字字体、var(--a) var(--b) var(--c) 强调色、var(--ink) 文字色等。只能用这些字体。
- 可用的引擎函数（推荐用，它们已经调好了缓动和质感）：
  AE.mk(tag, className, cssText, innerHTML, parent) 建元素（cssText 里写 position:absolute 和像素位置）；
  AE.fit(text, maxW, maxSize, minSize, lines) 算出不溢出的字号；
  AE.enterText(tl, el, text, t, {highlight, kind}) 按本风格逐字出场，返回落地时间（kind 可选 rise/pop/mask/blur/type/flicker/ink/write）；
  AE.enterBlock(tl, el, t, {kind: "pop"|"lift"|"wipe", from: "left"|"right"|"bottom"|"top"}) 卡片出场；
  AE.countUp(tl, el, value, t, duration, decimals) 数字滚动；AE.ring(tl, parent, x, y, t, color, size) 冲击波环；
  AE.burst(tl, parent, x, y, t, color, n, radius) 粒子迸发；AE.sheen(tl, parent, {x,y,w,h}, t) 光扫过；AE.slam(S, t) 整屏冲击（只在 slam 为 true 时用一次）；
  AE.icon(name, size, color, strokeWidth) 返回 SVG 字符串（name: bolt shield chart clock cloud chip user users globe lock rocket check star gear search heart leaf book money phone chat spark target link）；
  AE.drawSvg(tl, svgElement, t, duration) 描边画出；AE.cardCss(radius) 本风格的卡片样式字符串；AE.rgba(hex, alpha)；AE.rng(seed) 固定种子随机数。"""

RULES = """技术规范（必须遵守，否则渲染失败）：
1. 只输出两段：<style>…</style> 和 <script>…</script>，不要解释，不要 markdown 代码块，不要 <html> <body>。
2. CSS 选择器一律以 "#S " 开头（例如 #S .title {…}）；JS 里用 S.$(".title") 或直接用元素引用，不要用 document.querySelector / getElementById，
   不要给元素设 id（同一个文件里有很多镜头）。
3. 禁止：setTimeout、setInterval、requestAnimationFrame、Date、Math.random（用 AE.rng）、fetch、CSS animation / transition / @keyframes、
   <img> <video> <audio> <canvas> 和任何外部资源、gsap.to/gsap.timeline（只能用 S.tl）、repeat: -1（要循环就算出有限的 repeat 次数）、
   修改 S.scene（转场在用它）、给 GSAP 要动的元素写 CSS transform（初始变换写在 fromTo 的 from 里）。
4. 所有动画在 0 ~ S.T 之内；最后一个要素落地后至少留 0.8 秒让观众看清，但画面不能完全静止（保留缓慢的呼吸、漂移或推镜）。
5. 文字只能放在 B 里，左右至少留 40*u；字号不小于 28*u；给文字框足够宽度或用 AE.fit 算字号，不能溢出、不能互相重叠。
6. 横竖屏都要能用：位置和尺寸按 W、H、B 计算，不要写死 1920×1080 的坐标。"""

CRAFT = """创作要求：
- 先想清楚这个镜头只讲一件事、用哪一个核心动作讲（推近、环绕、飞入排开、生长、拼合、点亮、穿梭……），整个镜头围绕这个动作展开。
- 层次：至少三层运动——主体动作、配合的次要元素（线条、光环、粒子、标注）、贯穿全程的环境运动（光晕呼吸、缓慢推镜或漂移）。
- 节奏：第 i 个要素在 cues[i] 落地（和解说同步），要素之间有错落（stagger），缓动用 expo.out / back.out / power4.out 等有弹性的曲线，
  不要所有东西一起淡入，也不要线性匀速。
- 画面要饱满：主体占安全区宽度的 70% 以上、高度的一半以上，在 B 里上下居中，不要缩在上半部或角落；竖屏时正文字号不小于 40*u、标题不小于 72*u。
- 空间：可以用 3D（perspective + rotationX/rotationY/z）、景深模糊、从画面外飞入，但落地后要稳。
- 风格：遵守下面给出的风格特点和配色，和其它镜头保持一致；不要堆满屏的装饰性闪光（单点高质量光效好过群发）。
- 内容和用词忠于 content，不要编造数字和文字。参考范例的手法和代码写法，但根据这个镜头的内容重新设计，不要照抄布局。"""


def brief(shot: dict[str, Any], *, film: dict[str, Any], style: dict[str, Any], W: int, H: int, B: dict[str, float],
          prev_type: str, next_type: str) -> str:
    t = shot_lib.TYPES[shot["type"]]
    beats = [round(b - shot["start"], 2) for b in film.get("beats") or [] if shot["start"] <= b < shot["start"] + shot["T"]]
    return (f"短片《{film['title']}》（{film['kind_name']}，{len(film['shots'])} 个镜头），这是第 {shot['idx'] + 1} 个镜头。"
            f"上一个镜头类型：{prev_type or '无'}；下一个：{next_type or '无'}。\n"
            f"画布 {W}×{H}（{'竖屏' if H > W else '横屏' if W > H else '方形'}），u = {min(W, H) / 1080:.3f}；"
            f"安全区 B = {json.dumps({k: round(v) for k, v in B.items()})}。\n"
            f"风格：{style['name']}——{style['desc']}。风格特点：{style['signature']}。"
            f"配色：{json.dumps(style['palette'], ensure_ascii=False)}；{'深色' if style['dark'] else '浅色'}背景。\n"
            f"动感强度：{film['energy_name']}。slam = {str(bool(shot.get('slam'))).lower()}。\n"
            f"镜头类型：{shot['type']}（{t['name']}）：{t['use']}。\n"
            f"内容 c = {json.dumps(shot['content'], ensure_ascii=False)}\n"
            f"解说词（同时在念）：{shot.get('narration') or '（无解说，只有音乐）'}\n"
            f"镜头时长 T = {shot['T']:.2f} 秒；出场时间 cues = {json.dumps(shot['cues'])}（共 {len(shot['cues'])} 个要素，"
            f"按 content 里的顺序：先标题 / 主体，再依次是各个条目）；节拍 beats = {json.dumps(beats[:24])}。")


def scope(css: str, js: str, sid: str) -> tuple[str, str]:
    css = re.sub(r"#S(?=[\s.,:\[>{#~+)])", "#" + sid, css)
    js = re.sub(r"AE\.custom\(\s*([\"'])S\1", f'AE.custom("{sid}"', js, count=1)
    return css, js


def extract(text: str) -> tuple[str, str]:
    text = re.sub(r"```(?:html|javascript|js|css)?", "", text)
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, re.S | re.I))
    js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", text, re.S | re.I))
    if "AE.custom" not in js:
        raise RuntimeError("大模型没有返回 AE.custom(...) 代码")
    return css.strip(), js.strip()


BANNED = [(r"\bsetTimeout\b|\bsetInterval\b|requestAnimationFrame", "用了计时器（setTimeout / setInterval / requestAnimationFrame）"),
          (r"\bDate\b\s*[.(]", "用了 Date"), (r"Math\.random", "用了 Math.random（改用 AE.rng(种子)）"),
          (r"\bfetch\s*\(|XMLHttpRequest|import\s*\(", "加载了外部资源"),
          (r"@keyframes|\banimation\s*:|\btransition\s*:", "用了 CSS 动画 / transition"),
          (r"<img|<video|<audio|<canvas|new Image", "用了图片 / 视频 / canvas"),
          (r"gsap\.(to|from|fromTo|set|timeline)\s*\(", "用了全局 gsap 动画（只能用 S.tl）"),
          (r"repeat\s*:\s*-\s*1", "用了无限循环 repeat: -1"),
          (r"document\.(querySelector|getElementById|getElementsBy)", "用了 document.querySelector（改用 S.$ 或元素引用）"),
          (r"S\.scene", "动了 S.scene（转场在用）"),
          (r"\bid\s*=\s*[\"']|\.id\s*=", "给元素设了 id")]


def static_problems(css: str, js: str) -> list[str]:
    out = [msg for pat, msg in BANNED if re.search(pat, js + "\n" + css)]
    for sel in re.findall(r"(^|})\s*([^{}@]+)\{", css):
        s = sel[1].strip()
        if s and not all(p.strip().startswith("#S") for p in s.split(",")):
            out.append(f"CSS 选择器没有以 #S 开头：{s[:60]}")
            break
    return out


async def run_check(folder: Path) -> list[str]:
    """Error-level findings of `hyperframes check` (lint + runtime + layout) for one project."""
    exe = hfmotion.npx()
    if not exe:
        raise RuntimeError("没有找到 Node.js 的 npx")
    env = dict(os.environ)
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    cmd = hfmotion._command(exe, ["--yes", f"hyperframes@{hfmotion.HF_VERSION}", "check", "--json"])
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(folder), env=env, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, limit=1 << 24,
                                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 300)
    except asyncio.TimeoutError:
        proc.kill()
        return ["检查超时"]
    text = out.decode("utf-8", "replace")
    (folder / "check.json").write_text(text, encoding="utf-8")
    return findings(text)


# contrast is judged by the vision review (glow, gradients and big type fool the WCAG numbers)
IGNORE = {"font_face_local_only", "contrast_aa_failure", "contrast_aaa_failure", "contrast_failure"}


def findings(text: str) -> list[str]:
    a = text.find("{")
    try:
        data = json.loads(text[a:text.rfind("}") + 1]) if a >= 0 else None
    except ValueError:
        return [text.strip()[-400:]] if "error" in text.lower() else []
    out: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            sev = str(x.get("severity") or x.get("level") or x.get("type") or "").lower()
            msg = x.get("message") or x.get("text") or x.get("description")
            code = str(x.get("code") or x.get("rule") or "")
            if msg and sev in ("error", "fatal", "exception", "pageerror", "console-error") and code not in IGNORE:
                where = x.get("selector") or x.get("element") or ""
                at = x.get("time")
                out.append(f"[{code}] {msg} {where}{f' @{at}s' if isinstance(at, (int, float)) else ''}".strip()[:320])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(data)
    return list(dict.fromkeys(out))[:15]


async def snapshots(folder: Path, times: list[float]) -> list[Path]:
    exe = hfmotion.npx()
    env = dict(os.environ)
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    out_dir = folder / "snaps"
    cmd = hfmotion._command(exe, ["--yes", f"hyperframes@{hfmotion.HF_VERSION}", "snapshot", "--no-end", "--at",
                                  ",".join(f"{t:.2f}" for t in times), "-o", "snaps"])
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(folder), env=env, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT,
                                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        await asyncio.wait_for(proc.communicate(), 240)
    except asyncio.TimeoutError:
        proc.kill()
        return []
    return sorted(out_dir.glob("frame-*.png"))


REVIEW = ("你是动态图形的审片导演。下面是同一个镜头按时间先后的 {n} 帧截图（{times}），镜头内容是：{content}。"
          "只指出会让观众看不清或明显难看的问题：文字被裁切或超出画面、文字互相重叠或压在图形上看不清、元素挤在一角或大面积空白、"
          "颜色和背景太接近看不清、内容和 content 不符。小的审美偏好不要提。"
          "按设计，讲过的元素会变暗或半透明（对比镜头里被否定的一边、快闪里前面的短语、正在出场途中的模糊），"
          "只要还认得出来就不算问题；画面边缘的色块或闪光是转场，也不算问题。"
          '输出 JSON：{{"ok": true/false, "problems": ["具体问题和改法，≤40字"]}}')


async def review(cfg: Config, folder: Path, shot: dict[str, Any]) -> list[str]:
    from ..commentary.writer import Writer

    cues = shot["cues"] or [0.5]
    times = sorted({round(min(shot["T"] - 0.1, cues[0] + 0.8), 2), round(min(shot["T"] - 0.1, cues[-1] + 0.6), 2),
                    round(max(0.1, shot["T"] - 0.3 - (shot.get("tout") or {}).get("d", 0) / 2), 2)})
    imgs = await snapshots(folder, times)
    if not imgs:
        return []
    content: list[dict[str, Any]] = [{"type": "text", "text": REVIEW.format(
        n=len(imgs), times="、".join(f"{t:.1f}s" for t in times), content=json.dumps(shot["content"], ensure_ascii=False))}]
    for p in imgs:
        content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()}})
    try:
        data = await Writer(cfg).ask_json("你是严格但务实的审片导演。只输出 JSON。", content, vision=True, max_tokens=1500,
                                          think="@anim")
    except Exception as e:  # noqa: BLE001 - the review is a bonus
        log.info("vision review failed: %s", e)
        return []
    if not isinstance(data, dict) or data.get("ok", True) is True:
        return []
    return [str(p)[:120] for p in (data.get("problems") or [])][:5]


async def ask(cfg: Config, messages: list[dict[str, Any]]) -> str:
    """One design call; a rate limit (HTTP 429, several shots are designed at once) is waited out, it is not a
    failed round."""
    from ..hfai import ask_text

    for k in range(5):
        try:
            return await ask_text(cfg, messages, vision=False, think="anim")
        except RuntimeError as e:
            if "429" not in str(e) or k == 4:
                raise
            await asyncio.sleep(8 * 2 ** k)
    raise RuntimeError("大模型接口一直限流（HTTP 429）")


async def create(ctx, cfg: Config, shot: dict[str, Any], folder: Path, *, film: dict[str, Any], style: dict[str, Any],
                 W: int, H: int, B: dict[str, float], doc_kw: dict[str, Any], prev_type: str, next_type: str,
                 vision: bool, label: str, lo: float, hi: float) -> tuple[str, str] | None:
    """-> (css, js) with the shot's id in place, or None when no clean version was made (the template is used)."""
    info = brief(shot, film=film, style=style, W=W, H=H, B=B, prev_type=prev_type, next_type=next_type)
    example = EXAMPLE.read_text(encoding="utf-8")
    key = hashlib.sha1((info + example + cfg.get("llm", "chat_model") + compose.engine_js()).encode()).hexdigest()[:16]
    done = folder / "ai.json"
    if done.exists():
        try:
            d = json.loads(done.read_text(encoding="utf-8"))
            if d.get("key") == key and d.get("ok"):
                return d["css"], d["js"]
        except ValueError:
            pass
    folder.mkdir(parents=True, exist_ok=True)
    user = (f"{info}\n\n{CRAFT}\n\n{API}\n\n{RULES}\n\n参考范例（另一个镜头：一个概念加三个属性，content = "
            '{"center": "…", "items": ["…", "…", "…"]}）：\n' + example + "\n\n现在输出这个镜头的 <style> 和 <script>。")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    ctx.progress(lo, f"{label}：AI 设计镜头…")
    history: list[str] = []
    css = js = ""
    for round_ in range(3):
        try:
            reply = await ask(cfg, messages)
            css, js = extract(reply)
        except Exception as e:  # noqa: BLE001
            history.append(f"第 {round_ + 1} 轮：{e}")
            log.info("ai shot %s round %d: %s", shot["id"], round_, e)
            if round_ == 2:
                break
            messages = messages[:2] + [{"role": "user", "content": f"上次的输出不能用：{e}。请严格按格式重新输出 <style> 和 <script>。"}]
            continue
        problems = static_problems(css, js)
        if not problems:
            sc_css, sc_js = scope(css, js, shot["id"])
            html = compose.build_html([shot], customs={shot["id"]: (sc_css, sc_js)}, strict=True, mode="shot", **doc_kw)
            hfmotion.write_project(folder, html)
            ctx.progress(lo + (hi - lo) * (0.35 + 0.2 * round_), f"{label}：检查能否正常渲染（第 {round_ + 1} 次）…")
            problems = await run_check(folder)
            if not problems and vision:
                ctx.progress(lo + (hi - lo) * (0.45 + 0.2 * round_), f"{label}：AI 看截图审片…")
                problems = [f"[审片] {p}" for p in await review(cfg, folder, shot)]
                if problems and round_ == 2:
                    problems = []  # last round: a reviewed-but-imperfect shot is still better than nothing
        if not problems:
            done.write_text(json.dumps({"key": key, "ok": True, "css": sc_css, "js": sc_js, "rounds": round_ + 1,
                                        "history": history}, ensure_ascii=False), encoding="utf-8")
            (folder / "shot.html").write_text(f"<style>\n{css}\n</style>\n<script>\n{js}\n</script>\n", encoding="utf-8")
            return sc_css, sc_js
        history.append(f"第 {round_ + 1} 轮：" + "；".join(problems)[:600])
        log.info("ai shot %s round %d problems: %s", shot["id"], round_, problems)
        if round_ == 2:
            break
        ctx.progress(lo + (hi - lo) * (0.55 + 0.15 * round_), f"{label}：AI 修正问题（第 {round_ + 1} 次）…")
        messages = messages[:2] + [
            {"role": "assistant", "content": f"<style>\n{css}\n</style>\n<script>\n{js}\n</script>"},
            {"role": "user", "content": "检查发现这些问题，请修正后重新输出完整的 <style> 和 <script>（只输出这两段）：\n"
                                        + "\n".join(problems) + "\n\n" + RULES}]
    done.write_text(json.dumps({"key": key, "ok": False, "history": history, "css": css, "js": js}, ensure_ascii=False),
                    encoding="utf-8")
    return None
