"""HyperFrames 增强 for PPT 转解说视频: the slides whose content has an order, a flow or numbers get
re-drawn as motion graphics (HyperFrames, HTML + GSAP rendered to MP4) whose steps land on the narration.

    flow     链路 / 流程 / 架构分层: nodes light up one by one, connectors draw, groups get brackets,
             a light trail runs over the finished chain
    compare  常见做法 vs 实际做法: the left card comes in and dims, the right one slides in and glows
    metrics  数字 / 指标: numbers count up, rings and bars fill
    opener   封面 / 章节页 / 结尾: kinetic title, light rays

The language model only extracts the content (nodes, sides, numbers, titles) and which narration
segment each part belongs to; the layouts and animations are fixed templates (hf_template.html), so
pages render reliably. Pages that are mostly text, long tables or plain lists stay PowerPoint pages.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import Config
from .tasks import TaskContext

log = logging.getLogger("aicut.hfmotion")

TEMPLATE = Path(__file__).with_name("hf_template.html")
HF_VERSION = "0.8.223"
TYPES = {"flow": "流程", "compare": "对比", "metrics": "数字", "opener": "开场", "none": "无"}
NAMES = {v: k for k, v in TYPES.items()}
DARK = {"bg": "#0b1220", "ink": "#f2f4f8", "gray": "#a8b3c7", "line": "#2a3956", "dots": "#1c2944", "card": "#121c30"}

PROMPT = """另外判断这一页适不适合做成动态图形（motion）：
- flow：内容本身有顺序或流向——流程、链路、步骤、架构分层（3~10 个节点）。nodes 按讲解顺序列出节点（label 2~6 字，
  short 是节点里显示的 1 个字），seg 填讲到这个节点的那一段的编号（从 1 开始）；groups 可选，把相邻节点分组
  （from/to 是节点下标，从 0 开始；label 不超过 10 字；seg 是讲到这一组的段）。
- compare：前后对比、常见做法和实际做法、旧方案和新方案。left / right 各有 tag（4~6 字）和 2~4 条 points（每条不超过 16 字，带 seg）。
- metrics：关键数字、指标、占比、进度（1~6 个）。items 每个有 value（纯数字）、prefix、suffix（单位或 %）、label（不超过 12 字）、
  ratio（能表示成比例时填 0~1，否则不填）、seg。
- opener：封面、章节过渡页、结尾页，文字很少，需要气势。title（不超过 16 字）、subtitle（可选）。
- none：文字密集（多条要点、长表格、清单）、没有顺序或空间关系的普通列表、需要观众停下来细看的对照表或参数表。
  拿不准就选 none。
所有类型都填 kicker（不超过 12 字的小标题）和 headline（这一页的主标题，不超过 20 字；opener 不用）。
在 JSON 里加一个字段 "motion": {"type": "...", ...}。"""


def prompt_extra() -> str:
    return PROMPT


def normalize(m: Any, n_segs: int) -> dict[str, Any]:
    """Cleans the model's motion field; seg numbers become 0-based segment indexes."""
    if not isinstance(m, dict):
        return {"type": "none"}
    typ = str(m.get("type") or "none").strip().lower()
    if typ not in TYPES:
        typ = "none"

    def seg(x: Any) -> int | None:
        try:
            k = int(x) - 1
        except (TypeError, ValueError):
            return None
        return k if 0 <= k < max(1, n_segs) else None

    def txt(x: Any, n: int) -> str:
        return re.sub(r"\s+", " ", str(x or "")).strip()[:n]

    out: dict[str, Any] = {"type": typ, "kicker": txt(m.get("kicker"), 16), "headline": txt(m.get("headline"), 28)}
    if typ == "flow":
        nodes = [{"label": txt(x.get("label"), 8), "short": txt(x.get("short"), 1), "seg": seg(x.get("seg"))}
                 for x in m.get("nodes") or [] if isinstance(x, dict) and txt(x.get("label"), 8)][:10]
        groups = []
        for g in m.get("groups") or []:
            try:
                a, b = int(g.get("from")), int(g.get("to"))
            except (TypeError, ValueError, AttributeError):
                continue
            if 0 <= a <= b < len(nodes):
                groups.append({"label": txt(g.get("label"), 12), "from": a, "to": b, "seg": seg(g.get("seg"))})
        out.update(nodes=nodes, groups=groups[:4])
        if len(nodes) < 3:
            out["type"] = "none"
    elif typ == "compare":
        for side in ("left", "right"):
            s = m.get(side) if isinstance(m.get(side), dict) else {}
            pts = [{"text": txt(p.get("text") if isinstance(p, dict) else p, 20),
                    "seg": seg(p.get("seg")) if isinstance(p, dict) else None}
                   for p in s.get("points") or []][:4]
            out[side] = {"tag": txt(s.get("tag"), 8) or ("常见做法" if side == "left" else "实际做法"),
                         "points": [p for p in pts if p["text"]], "seg": seg(s.get("seg"))}
        if not out["left"]["points"] or not out["right"]["points"]:
            out["type"] = "none"
    elif typ == "metrics":
        items = []
        for x in m.get("items") or []:
            if not isinstance(x, dict):
                continue
            try:
                v = float(str(x.get("value")).replace(",", ""))
            except (TypeError, ValueError):
                continue
            r = x.get("ratio")
            try:
                r = max(0.0, min(1.0, float(r))) if r is not None and r != "" else None
            except (TypeError, ValueError):
                r = None
            items.append({"value": v, "prefix": txt(x.get("prefix"), 4), "suffix": txt(x.get("suffix"), 6),
                          "label": txt(x.get("label"), 16), "ratio": r, "seg": seg(x.get("seg"))})
        out["items"] = items[:6]
        if not items:
            out["type"] = "none"
    elif typ == "opener":
        out.update(title=txt(m.get("title"), 20) or out["headline"], subtitle=txt(m.get("subtitle"), 36))
        if not out["title"]:
            out["type"] = "none"
    return out


def choose(slides: list[dict[str, Any]], mode: str, max_pages: int, ai: bool = True) -> list[int]:
    """Indexes (into slides) of the pages done with HyperFrames. The model's judgement of each slide
    (it saw the picture) decides; the user's [动效：…] marks override it."""
    if mode == "off":
        return []
    picked: list[tuple[int, int]] = []
    last = len(slides) - 1
    for k, s in enumerate(slides):
        forced = s.get("motion_override")
        m = s.get("motion") or {}
        typ = forced if forced else m.get("type", "none")
        if forced == "none" or typ == "none":
            continue
        if forced and forced != m.get("type") and not ai:
            continue  # the template needs the content the model extracted for that type
        if mode == "opener" and typ != "opener":
            continue
        prio = 0 if forced else 1 if (typ == "opener" and k in (0, last)) else 2 if typ in ("flow", "compare") \
            else 3 if typ == "metrics" else 4
        picked.append((prio, k))
    picked.sort()
    return sorted(k for _p, k in picked[:max(0, max_pages)])


# ---------------------------------------------------------------------------
# data with times

def _seg_times(slide: dict[str, Any]) -> list[tuple[float, float]]:
    """(start, end) of every narration segment in slide time (falls back to an even spread)."""
    segs = slide.get("segments") or []
    out = []
    for seg in segs:
        if seg.get("t0") is not None:
            out.append((float(seg["t0"]), float(seg.get("t1") or seg["t0"] + 2)))
    if len(out) != len(segs) or not out:
        L = float(slide.get("length") or 8)
        n = max(1, len(segs))
        out = [(0.7 + (L - 1.7) * k / n, 0.7 + (L - 1.7) * (k + 1) / n) for k in range(n)]
    return out


def _spread(items: list[dict[str, Any]], times: list[tuple[float, float]], lo: float, hi: float) -> list[float]:
    """A time for every item: inside its segment (several in one segment share it evenly), or evenly over lo..hi."""
    out: list[float | None] = [None] * len(items)
    by_seg: dict[int, list[int]] = {}
    for i, it in enumerate(items):
        if it.get("seg") is not None and it["seg"] < len(times):
            by_seg.setdefault(it["seg"], []).append(i)
    for sg, idx in by_seg.items():
        a, b = times[sg]
        step = min(0.9, max(0.35, (b - a) / max(1, len(idx))))
        for j, i in enumerate(idx):
            out[i] = a + 0.15 + j * step
    free = [i for i, t in enumerate(out) if t is None]
    for j, i in enumerate(free):
        out[i] = lo + (hi - lo) * j / max(1, len(free))
    # keep the order: an item never appears before the one before it
    res, prev = [], 0.0
    for t in out:
        t = max(float(t), prev + 0.25)
        res.append(t)
        prev = t
    return res


def build_data(slide: dict[str, Any], m: dict[str, Any], *, duration: float, offset: float, page: int, total: int,
               deck: str, palette: dict[str, str]) -> dict[str, Any]:
    times = [(a + offset, b + offset) for a, b in _seg_times(slide)]
    L = duration
    d: dict[str, Any] = {"type": m["type"], "duration": round(L, 3), "offset": round(offset, 3),
                         "page": f"{page:02d}", "footer": f"{deck} · {page:02d} / {total:02d}" if deck else "",
                         "kicker": m.get("kicker", ""), "headline": m.get("headline", ""), "palette": palette,
                         "headline_t": round(offset + 0.35, 3)}
    hw = re.split(r"(?<=[，,、：:])|\s+", d["headline"])
    d["headline_words"] = [w for w in hw if w] or [d["headline"]]
    first = times[0][0] if times else offset + 0.8
    end = L - 1.6
    if m["type"] == "flow":
        nodes = m["nodes"]
        ts = _spread(nodes, times, max(first, offset + 1.2), min(end - 2.5, first + 1.2 * len(nodes)))
        d["nodes"] = [{"label": x["label"], "short": x.get("short") or x["label"][:1], "t": round(t, 3)}
                      for x, t in zip(nodes, ts)]
        last_node = ts[-1] if ts else first
        gts = _spread(m.get("groups") or [], times, last_node + 1.2, max(last_node + 1.3, end - 3))
        d["groups"] = [{"label": g["label"], "from": g["from"], "to": g["to"], "t": round(max(t, last_node + 0.8), 3)}
                       for g, t in zip(m.get("groups") or [], gts)]
        after = max([last_node] + [g["t"] + 2.4 for g in d["groups"]]) + 0.8
        d["sweep_t"] = round(after, 3) if after < L - 2.4 else None
    elif m["type"] == "compare":
        for side, lo in (("left", first), ("right", None)):
            s = m[side]
            if side == "right":
                lo = max(d["left"]["points"][-1]["t"] + 1.2 if d["left"]["points"] else first + 2, first + 2)
            st = times[s["seg"]][0] if s.get("seg") is not None and s["seg"] < len(times) else lo
            st = max(st, lo if side == "right" else offset + 0.8)
            pts = _spread(s["points"], times, st + 0.5, max(st + 0.6, min(end, st + 0.9 * len(s["points"]) + 0.6)))
            d[side] = {"tag": s["tag"], "t": round(st, 3),
                       "points": [{"text": p["text"], "t": round(max(t, st + 0.4), 3)} for p, t in zip(s["points"], pts)]}
    elif m["type"] == "metrics":
        items = m["items"]
        ts = _spread(items, times, max(first, offset + 1.0), min(end - 2, first + 1.2 * len(items)))
        top = max([abs(x["value"]) for x in items] + [1.0])
        d["items"] = [{"value": x["value"], "decimals": 0 if float(x["value"]).is_integer() else 1,
                       "prefix": x["prefix"], "suffix": x["suffix"], "label": x["label"], "ratio": x["ratio"],
                       "rel": abs(x["value"]) / top, "t": round(t, 3)} for x, t in zip(items, ts)]
    else:
        d.update(type="opener", title=m.get("title") or d["headline"], subtitle=m.get("subtitle", ""),
                 title_t=round(offset + 0.3, 3))
    return d


# ---------------------------------------------------------------------------
# colours of the deck

async def palette(cfg: Config, image: Path, style: str) -> dict[str, str]:
    """Accent = the most frequent saturated colour of the slide (falls back to IBM blue)."""
    from .ai.audio import find_ffmpeg

    base = {"a": "#0f62fe", "warn": "#da1e28", "ok": "#198038"}
    try:
        exe, env = find_ffmpeg(cfg)
        proc = await asyncio.create_subprocess_exec(
            exe, "-hide_banner", "-loglevel", "error", "-i", str(image), "-vf", "scale=96:54", "-f", "rawvideo",
            "-pix_fmt", "rgb24", "-", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw, _ = await proc.communicate()
        buckets: dict[int, list[tuple[int, int, int]]] = {}
        for i in range(0, len(raw) - 2, 3):
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            mx, mn = max(r, g, b), min(r, g, b)
            if mx < 60 or mx - mn < 70:
                continue  # grey, white, black
            if mx == r:
                h = ((g - b) / (mx - mn)) % 6
            elif mx == g:
                h = (b - r) / (mx - mn) + 2
            else:
                h = (r - g) / (mx - mn) + 4
            buckets.setdefault(int(h * 2) % 12, []).append((r, g, b))
        if buckets:
            best = max(buckets.values(), key=len)
            if len(best) > 20:
                r = sum(c[0] for c in best) // len(best)
                g = sum(c[1] for c in best) // len(best)
                b = sum(c[2] for c in best) // len(best)
                lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
                if lum > 0.42:  # light tints (card backgrounds) are no good for text: darken to a usable accent
                    k = 0.42 / lum
                    r, g, b = int(r * k), int(g * k), int(b * k)
                base["a"] = f"#{r:02x}{g:02x}{b:02x}"
    except Exception as e:  # noqa: BLE001 - default colours are fine
        log.info("palette failed: %s", e)
    if style == "dark":
        base.update(DARK)
    return base


# ---------------------------------------------------------------------------
# render

def npx() -> str | None:
    for p in (shutil.which("npx"), shutil.which("npx.cmd"), r"C:\Program Files\nodejs\npx.cmd"):
        if p and Path(p).exists():
            return p
    return None


def _command(exe: str, args: list[str]) -> list[str]:
    """node + npx-cli.js when possible: going through cmd.exe /c breaks quoted paths with spaces
    (the project folder is named after the PPT)."""
    base = Path(exe).parent
    node = base / "node.exe"
    cli = base / "node_modules" / "npm" / "bin" / "npx-cli.js"
    if node.exists() and cli.exists():
        return [str(node), str(cli), *args]
    import os

    comspec = os.environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe"
    return [comspec, "/d", "/s", "/c", subprocess.list2cmdline([exe, *args])]


async def render(ctx: TaskContext, data: dict[str, Any], folder: Path, out: Path, label: str,
                 lo: float, hi: float) -> Path:
    """index.html from the template + data -> MP4 (cached by the data)."""
    exe = npx()
    if not exe:
        raise RuntimeError("没有找到 Node.js 的 npx（HyperFrames 需要 Node 18 以上）")
    key = hashlib.sha1((json.dumps(data, ensure_ascii=False, sort_keys=True) + TEMPLATE.read_text(encoding="utf-8"))
                       .encode()).hexdigest()[:16]
    stamp = out.with_suffix(".key")
    if out.exists() and stamp.exists() and stamp.read_text() == key:
        return out
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("/*HF_DATA*/", "window.HF = " + json.dumps(data, ensure_ascii=False) + ";")
    html = html.replace('data-start="0"', f'data-start="0" data-duration="{data["duration"]}"', 1)
    write_project(folder, html)
    return await render_project(ctx, folder, out, key, label, lo, hi)


def write_project(folder: Path, html: str) -> None:
    """A minimal HyperFrames project: index.html + hyperframes.json + package.json + meta.json."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(html, encoding="utf-8")
    (folder / "hyperframes.json").write_text(json.dumps({
        "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
        "registry": "https://raw.githubusercontent.com/heygen-com/hyperframes/main/registry",
        "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
        "media": {"autoProxy": True}}, indent=2), encoding="utf-8")
    (folder / "package.json").write_text(json.dumps({"name": folder.name.lower(), "private": True, "type": "module"},
                                                    indent=2), encoding="utf-8")
    (folder / "meta.json").write_text(json.dumps({"id": folder.name, "name": folder.name}), encoding="utf-8")


async def render_project(ctx: TaskContext, folder: Path, out: Path, key: str, label: str, lo: float,
                         hi: float) -> Path:
    """Renders folder/index.html to out (skipped when out was rendered from the same key)."""
    exe = npx()
    if not exe:
        raise RuntimeError("没有找到 Node.js 的 npx（HyperFrames 需要 Node 18 以上）")
    stamp = out.with_suffix(".key")
    if out.exists() and stamp.exists() and stamp.read_text() == key:
        return out
    out.unlink(missing_ok=True)
    tmp_out = folder / "render.mp4"  # a plain name inside the project; moved next to it afterwards
    tmp_out.unlink(missing_ok=True)
    ctx.progress(lo, f"{label}：HyperFrames 渲染中（第一次会下载渲染组件）…")
    import os

    env = dict(os.environ)
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    cmd = _command(exe, ["--yes", f"hyperframes@{HF_VERSION}", "render", "--quality", "high", "--fps", "30",
                         "--output", "render.mp4"])
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(folder), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        limit=1 << 22, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lines: list[str] = []
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            for part in re.split(r"[\r\n]+", raw.decode("utf-8", "replace")):
                line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", part).strip()
                if not line:
                    continue
                lines.append(line)
                m = re.search(r'"pct":\s*(\d{1,3})', line) or re.search(r"(\d{1,3})%", line)
                if m:
                    ctx.progress(lo + (hi - lo) * min(100, int(m.group(1))) / 100,
                                 f"{label}：HyperFrames 渲染 {m.group(1)}%")
        await asyncio.wait_for(proc.wait(), 30)
    except asyncio.CancelledError:
        proc.kill()
        raise
    finally:
        (folder / "render.log").write_text(" ".join(cmd) + "\n" + "\n".join(lines[-400:]), encoding="utf-8")
    if proc.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size < 20000:
        tail = [ln for ln in lines if not ln.startswith(("[INFO]", "@hf-progress"))][-4:] or lines[-3:]
        log.warning("hyperframes render failed (exit %s) in %s: %s", proc.returncode, folder, " | ".join(lines[-15:]))
        raise RuntimeError(f"HyperFrames 渲染失败（exit {proc.returncode}，日志 {folder / 'render.log'}）："
                           + " | ".join(tail)[-300:])
    shutil.move(str(tmp_out), str(out))
    stamp.write_text(key)
    return out
