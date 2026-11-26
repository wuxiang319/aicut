"""PPT 转解说视频 (AI > PPT 转解说视频): any .pptx -> a narrated video with motion, even when the
slides themselves are plain.

    PowerPoint (COM, pptvideo_worker.ps1): slide images, shapes (text, bounds), speaker notes
    units: the shapes that appear one after another (big groups are split into their cards)
    script: the language model looks at every slide and writes the narration per unit, in the chosen
            style (or aligns the speaker notes to the units)
    voice: TTS per sentence (Azure / Edge), so subtitles and cues are exact
    engine "powerpoint": native PowerPoint entrance effects for every unit at the moment the
            narration reaches it, emphasis on key numbers, varied slide transitions -> CreateVideo
    engine "aicut": cumulative slide states (unit by unit) cross-dissolved on the timeline, varied
            wipes between slides (fast, no PowerPoint video export)
    both: a camera that follows the narration (zooms to the unit being explained), colour look,
          flash accents at chapter slides, an intro title card and an outro, music under the voice,
          subtitles, export MP4 - as a normal editable AICut project.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from . import effects
from .client import ShotcutClient
from .config import Config
from .subtitles import segments_to_cues, split_sentences, to_srt
from .tasks import TaskContext

log = logging.getLogger("aicut.pptvideo")

WORKER = Path(__file__).with_name("pptvideo_worker.ps1")
FPS = 30
STYLES = {
    "formal": ("正式汇报", "面向领导和客户的正式汇报，稳重、有条理、用词准确，先结论后展开"),
    "casual": ("轻松讲解", "像一位经验丰富的同事在讲解，口语化、亲切、偶尔设问"),
    "launch": ("发布会激情", "像产品发布会主讲人，节奏感强、有感染力、突出亮点和数字，适当用短句制造高潮"),
    "story": ("讲故事", "用讲故事的方式串起内容，有场景、有冲突、有转折，让人想听下去"),
    "training": ("培训课程", "像培训讲师，循序渐进、解释概念、举例说明，最后小结要点"),
}
LENGTHS = {"short": (50, 90), "medium": (100, 160), "long": (170, 240)}  # chars per slide
CAMERA = {"off": 1.0, "gentle": 1.18, "medium": 1.35, "strong": 1.6}
LOOKS = ["none", "vibrant", "cinematic", "warm", "cool", "dreamy", "cyberpunk", "vintage", "black_white"]

# PowerPoint entrance effects (MsoAnimEffect) and directions (MsoAnimDirection)
FX_FADE, FX_FLY, FX_WIPE, FX_ZOOM, FX_FLOAT, FX_RISEUP, FX_ASCEND, FX_FADEDZOOM, FX_EXPAND, FX_SWIVEL, \
    FX_BOUNCE, FX_SPLIT, FX_CENTER = 10, 2, 22, 23, 30, 34, 39, 48, 50, 19, 26, 16, 40
DIR_UP, DIR_RIGHT, DIR_DOWN, DIR_LEFT = 1, 2, 3, 4
ANIM_SETS = {
    "varied": None,
    "fade": [(FX_FADE, 0)],
    "fly": [(FX_FLY, DIR_LEFT), (FX_FLY, DIR_RIGHT), (FX_FLY, DIR_DOWN)],
    "zoom": [(FX_FADEDZOOM, 0), (FX_ZOOM, 0)],
    "wipe": [(FX_WIPE, DIR_LEFT), (FX_WIPE, DIR_DOWN)],
}
# PpEntryEffect
TR_FADE, TR_PUSH_L, TR_PUSH_U, TR_WIPE_L, TR_COVER_L, TR_UNCOVER_L, TR_SPLIT, TR_ZOOM, TR_REVEAL, TR_CUBE, \
    TR_GALLERY, TR_FLIP, TR_VORTEX, TR_RIPPLE, TR_HONEYCOMB, TR_SHRED, TR_SWITCH, TR_DOORS, TR_FERRIS, \
    TR_FLYTHROUGH, TR_ORBIT, TR_PAN = (3849, 3853, 3855, 2817, 1281, 2049, 3585, 3349, 3894, 3914, 3880, 3905,
                                       3863, 3867, 3898, 3910, 3901, 3885, 3899, 3890, 3926, 3930)
PPT_TRANSITIONS = {
    "varied": [TR_PUSH_L, TR_REVEAL, TR_GALLERY, TR_PAN, TR_SWITCH, TR_COVER_L, TR_PUSH_U, TR_FLIP, TR_ORBIT,
               TR_UNCOVER_L, TR_SPLIT, TR_FLYTHROUGH],
    "fade": [TR_FADE], "push": [TR_PUSH_L, TR_PUSH_U], "wipe": [TR_WIPE_L, TR_REVEAL],
    "zoom": [TR_ZOOM, TR_FLYTHROUGH], "none": [0],
}
PPT_STRONG = [TR_VORTEX, TR_CUBE, TR_RIPPLE, TR_HONEYCOMB, TR_SHRED, TR_DOORS, TR_FERRIS]
AICUT_TRANSITIONS = {
    "varied": ["barn_door_horizontal", "diagonal_top_left", "bar_vertical", "barn_door_vertical",
               "diagonal_top_right", "matrix_waterfall_horizontal", "bar_horizontal", "barn_v_up"],
    "fade": ["dissolve"], "push": ["bar_vertical", "bar_horizontal"], "wipe": ["diagonal_top_left", "bar_vertical"],
    "zoom": ["barn_door_horizontal", "barn_door_vertical"], "none": [],
}
AICUT_STRONG = ["matrix_snake_horizontal", "matrix_waterfall_vertical", "barn_door_diagonal_sw_ne"]

LEAD_IN, SENT_GAP, SEG_GAP, TAIL = 0.7, 0.12, 0.4, 1.0
REVEAL_DISSOLVE = 0.35


class PptError(RuntimeError):
    pass


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _safe(name: str, n: int = 40) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:n] or "PPT视频"


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_range(text: str, n: int) -> list[int]:
    """'1-5, 8' -> [1, 2, 3, 4, 5, 8] (1-based, clipped to n); '' -> all."""
    text = (text or "").strip()
    if not text:
        return list(range(1, n + 1))
    out: list[int] = []
    for part in re.split(r"[,，\s]+", text):
        m = re.fullmatch(r"(\d+)\s*[-~到]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out += list(range(min(a, b), max(a, b) + 1))
        elif part.isdigit():
            out.append(int(part))
    return [i for i in dict.fromkeys(out) if 1 <= i <= n]


# ---------------------------------------------------------------------------
# PowerPoint worker

async def run_worker(ctx: TaskContext | None, request: dict[str, Any], work: Path, lo: float = 0, hi: float = 100,
                     label: str = "PowerPoint") -> dict[str, Any]:
    work.mkdir(parents=True, exist_ok=True)
    tag = request["action"]
    req_path = work / f"_req_{tag}.json"
    res_path = work / f"_res_{tag}.json"
    res_path.unlink(missing_ok=True)
    req_path.write_text(json.dumps({**request, "result": str(res_path)}, ensure_ascii=False), encoding="utf-8")
    exe = str(Path(__import__("os").environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
              / "powershell.exe")
    proc = await asyncio.create_subprocess_exec(
        exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(WORKER), str(req_path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    tail: list[str] = []
    try:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            tail = (tail + [line])[-10:]
            m = re.match(r"PROGRESS ([\d.]+) (.*)", line)
            if m and ctx:
                ctx.progress(lo + (hi - lo) * float(m.group(1)) / 100.0, f"{label}… {m.group(2)}")
        await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        raise
    if not res_path.exists():
        raise PptError(f"PowerPoint 处理没有完成（exit {proc.returncode}）：" + " | ".join(t for t in tail if t)[-500:])
    res = json.loads(res_path.read_text(encoding="utf-8-sig"))
    if not res.get("ok"):
        raise PptError(res.get("error") or "PowerPoint 处理失败")
    return res


# ---------------------------------------------------------------------------
# units: what appears together

def _area(b: dict[str, Any]) -> float:
    return max(0.0, float(b["w"])) * max(0.0, float(b["h"]))


def _union(items: list[dict[str, Any]]) -> dict[str, float]:
    x0 = min(i["x"] for i in items)
    y0 = min(i["y"] for i in items)
    x1 = max(i["x"] + i["w"] for i in items)
    y1 = max(i["y"] + i["h"] for i in items)
    return {"x": max(0.0, x0), "y": max(0.0, y0), "w": min(1.0, x1) - max(0.0, x0), "h": min(1.0, y1) - max(0.0, y0)}


def _inside(c: dict[str, Any], box: dict[str, Any]) -> bool:
    cx, cy = c["x"] + c["w"] / 2, c["y"] + c["h"] / 2
    return box["x"] - 0.002 <= cx <= box["x"] + box["w"] + 0.002 and box["y"] - 0.002 <= cy <= box["y"] + box["h"] + 0.002


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> float:
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(0.0, w) * max(0.0, h)


def _split_group(g: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Cards of a big group: containers (no text, containing text items) with everything inside them;
    loose text items on their own; decorations to the unit they overlap most."""
    kids = [k for k in g.get("children") or [] if k["w"] > 0 and k["h"] > 0]
    texts = [k for k in kids if _clean(k.get("text"))]
    if len(kids) < 3 or len(texts) < 2:
        return None
    containers = sorted((k for k in kids if not _clean(k.get("text")) and _area(k) >= 0.012
                         and sum(1 for t in texts if _inside(t, k)) >= 1 and _area(k) < 0.8 * _area(g)),
                        key=_area)
    owner: dict[int, int] = {}
    for k in kids:  # smallest container that holds the item's centre
        if any(k["id"] == c["id"] for c in containers):
            continue
        for c in containers:
            if _inside(k, c):
                owner[k["id"]] = c["id"]
                break
    # containers nested in a bigger container stay their own card only if they hold text
    units: dict[int, list[dict[str, Any]]] = {c["id"]: [c] for c in containers}
    for k in kids:
        if k["id"] in owner:
            units[owner[k["id"]]].append(k)
    for k in texts:
        if k["id"] not in owner and k["id"] not in units:
            units[k["id"]] = [k]
    rest = [k for k in kids if k["id"] not in owner and k["id"] not in units]
    for k in rest:
        best = max(units, key=lambda u: _overlap(k, _union(units[u])), default=None)
        if best is not None and _overlap(k, _union(units[best])) > 0:
            units[best].append(k)
        else:
            units.setdefault(-1, []).append(k)  # static decoration of the group
    real = [v for u, v in units.items() if u != -1 and any(_clean(i.get("text")) for i in v)]
    if len(real) < 2:
        return None
    out = []
    for items in real:
        out.append({"ids": [i["id"] for i in items], "text": "\n".join(_clean(i.get("text")) for i in items
                                                                          if _clean(i.get("text"))),
                    "kind": "card", **_union(items), "ungroup": g["id"]})
    static = units.get(-1) or []
    if static:
        out.append({"ids": [i["id"] for i in static], "text": "", "kind": "static", **_union(static),
                    "ungroup": g["id"]})
    return out


def build_units(slide: dict[str, Any], max_units: int = 8) -> dict[str, Any]:
    """-> {units: [{n, ids, text, kind, x, y, w, h}], static: [ids], ungroup: [group ids]}"""
    static: list[int] = []
    units: list[dict[str, Any]] = []
    ungroup: set[int] = set()
    for s in slide.get("shapes") or []:
        text = _clean(s.get("text"))
        area = _area(s)
        if area > 0.75 and not text and s["kind"] in ("shape", "picture"):
            static.append(s["id"])  # background
            continue
        if s["y"] > 0.9 and s["h"] < 0.08:
            static.append(s["id"])  # footer / page number
            continue
        if s["kind"] == "group" and area > 0.12:
            parts = _split_group(s)
            if parts:
                ungroup.add(s["id"])
                for p in parts:
                    if p["kind"] == "static":
                        static += p["ids"]
                    else:
                        units.append(p)
                continue
        if not text and area < 0.004:
            static.append(s["id"])  # tiny decoration
            continue
        kind = "title" if s.get("title") or (text and s["y"] < 0.18 and s["h"] < 0.2 and s["w"] < 0.95) else s["kind"]
        units.append({"ids": [s["id"]], "text": text, "kind": kind, "x": s["x"], "y": s["y"], "w": s["w"], "h": s["h"]})
    units.sort(key=lambda u: (0 if u["kind"] == "title" else 1, round(u["y"] / 0.07), u["x"]))
    while len(units) > max_units:  # merge the two closest neighbours (reading order) with the least text
        k = min(range(1, len(units)), key=lambda i: len(units[i]["text"]) + len(units[i - 1]["text"]))
        a, b = units[k - 1], units[k]
        merged = {"ids": a["ids"] + b["ids"], "text": (a["text"] + "\n" + b["text"]).strip(), "kind": "merged",
                  **_union([a, b])}
        units[k - 1:k + 1] = [merged]
    for n, u in enumerate(units, 1):
        u["n"] = n
    return {"units": units, "static": static, "ungroup": sorted(ungroup)}


# ---------------------------------------------------------------------------
# narration script

SYSTEM = "你是演示文稿解说词撰稿人和视频编导，写的是要朗读出来的口播稿。只输出 JSON。"

SPOKEN = ("口播要求：纯口语，不要 markdown、编号、括号注释、表情；数字、年份、百分比按口语写（例如“百分之三十五”、"
          "“二零二四年”、“小于五百毫秒”），英文缩写保持原样；不要说“这一页”“如图所示”“幻灯片”；"
          "每段以句号、问号或感叹号结尾；不要编造幻灯片里没有的数据。")


def _units_text(units: list[dict[str, Any]]) -> str:
    rows = []
    for u in units:
        where = f"位置 x{u['x']:.2f} y{u['y']:.2f} 宽{u['w']:.2f} 高{u['h']:.2f}"
        rows.append(f"[{u['n']}] {u['kind']}，{where}：{u['text'][:400] or '（无文字，看图）'}")
    return "\n".join(rows) or "（这一页没有可单独出现的元素）"


async def _slide_script(writer, slide: dict[str, Any], units: list[dict[str, Any]], *, page: int, total: int,
                        outline: str, prev: str, style: str, length: str, extra: str, notes: str,
                        opening: bool, closing: bool, motion: bool = True) -> dict[str, Any]:
    lo, hi = LENGTHS.get(length, LENGTHS["medium"])
    label, how = STYLES.get(style, STYLES["formal"])
    if notes:
        task = ("这一页有演讲者备注，解说以备注为准：保留原意和措辞，只做口语化的必要修改（删掉提示语、补全半句），"
                "再按讲到的内容切成段，分配给对应的元素。\n演讲者备注：\n" + notes[:3000])
    else:
        task = f"根据画面和元素文字为这一页写解说词，{lo}~{hi} 字。"
    ask = (f"整份演示共 {total} 页，这是第 {page} 页。各页标题：\n{outline}\n"
           + (f"上一页讲到：{prev}\n" if prev else "")
           + f"解说风格：{label}——{how}。\n" + (f"补充要求：{extra}\n" if extra else "")
           + ("这是第一页：先用一两句话抓住观众（点出主题和价值），再讲这一页。\n" if opening else "")
           + ("这是最后一页：讲完后用一两句话收尾、总结全片。\n" if closing else "")
           + f"{task}\n{SPOKEN}\n\n"
           "这一页可单独出现的元素（编号、类型、位置、文字）：\n" + _units_text(units) + "\n\n"
           "讲解顺序就是元素出现的顺序：把解说切成若干段，每段对应它正在讲的元素（units 填元素编号，一个元素只出现在一段里；"
           "标题通常放在第一段；装饰性的元素可以和它旁边的内容放在一起；没提到的元素会在第一段出现）。"
           "每段 15~70 字。emphasis 填值得强调的元素编号（关键数字、结论，最多 2 个）。"
           "chapter：这一页是不是新章节的开始（封面、目录后第一页、章节页为 true）。\n"
           "输出 JSON：{\"title\": \"这一页的简短标题\", \"chapter\": false, \"emphasis\": [编号], "
           "\"segments\": [{\"units\": [编号], \"text\": \"口播\"}]}"
           + ("\n\n" + __import__("aicut_agent.hfmotion", fromlist=["x"]).prompt_extra() if motion else ""))
    content: Any = ask
    img = Path(slide["image"])
    if img.exists():
        content = [{"type": "text", "text": ask},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                                                       + base64.b64encode(img.read_bytes()).decode()}}]
    data = await writer.ask_json(SYSTEM, content, vision=img.exists(), max_tokens=3000)
    return normalize_script(data, len(units))


def normalize_script(data: Any, n_units: int) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    used: set[int] = set()
    segs = []
    for s in data.get("segments") or []:
        text = _clean(s.get("text") if isinstance(s, dict) else s)
        if not text:
            continue
        us = []
        for x in (s.get("units") if isinstance(s, dict) else []) or []:
            try:
                k = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= k <= n_units and k not in used:
                used.add(k)
                us.append(k)
        segs.append({"units": us, "text": text})
    missing = [k for k in range(1, n_units + 1) if k not in used]
    if segs and missing:
        segs[0]["units"] = sorted(segs[0]["units"] + missing)
    emph = []
    for x in data.get("emphasis") or []:
        try:
            if 1 <= int(x) <= n_units:
                emph.append(int(x))
        except (TypeError, ValueError):
            pass
    from .hfmotion import normalize as motion_normalize

    return {"title": _clean(data.get("title")), "chapter": bool(data.get("chapter")), "emphasis": emph[:2],
            "segments": segs, "motion": motion_normalize(data.get("motion"), len(segs))}


async def _deck_title(writer, outline: str, first_text: str) -> dict[str, str]:
    try:
        data = await writer.ask_json(SYSTEM, f"演示文稿各页标题：\n{outline}\n封面文字：{first_text[:300]}\n"
                                             "为这个解说视频写片头：title 主标题（6~16 字），subtitle 副标题（8~24 字，可以为空）。"
                                             "输出 JSON：{\"title\": \"\", \"subtitle\": \"\"}")
        return {"title": _clean(data.get("title"))[:24], "subtitle": _clean(data.get("subtitle"))[:40]}
    except Exception as e:  # noqa: BLE001 - the intro then uses the first slide's text
        log.warning("deck title failed: %s", e)
        return {"title": "", "subtitle": ""}


def script_to_text(script: dict[str, Any]) -> str:
    """Editable form: one block per slide, one line per segment."""
    from .hfmotion import TYPES

    out = []
    for s in script["slides"]:
        m = s.get("motion") or {}
        typ = s.get("motion_override") or m.get("type", "none")
        mark = f" [动效：{TYPES[typ]}]" if typ in TYPES and typ != "none" else ""
        out.append(f"=== 第 {s['index']} 页 {s.get('title') or ''}".rstrip() + mark)
        out += [seg["text"] for seg in s["segments"]] or ["（不解说）"]
        out.append("")
    return "\n".join(out).strip() + "\n"


def apply_text(script: dict[str, Any], text: str) -> dict[str, Any]:
    """Edited text back into the script: segments keep their units by line order."""
    from .hfmotion import NAMES

    blocks: dict[int, list[str]] = {}
    marks: dict[int, str | None] = {}
    cur = None
    for line in (text or "").splitlines():
        m = re.match(r"\s*=+\s*第\s*(\d+)\s*页", line)
        if m:
            cur = int(m.group(1))
            blocks[cur] = []
            mk = re.search(r"[\[【]\s*动效\s*[:：]\s*([^\]】]+?)\s*[\]】]", line)
            marks[cur] = NAMES.get(mk.group(1).strip(), "none") if mk else None
        elif cur is not None and line.strip():
            blocks[cur].append(line.strip())
    for s in script["slides"]:
        if s["index"] not in blocks:
            continue
        # the [动效：…] mark decides; no mark = no motion page
        s["motion_override"] = marks.get(s["index"]) or "none"
        lines = [ln for ln in blocks[s["index"]] if ln not in ("（不解说）", "(不解说)")]
        old = s["segments"]
        if not lines:
            units = sorted({u for seg in old for u in seg["units"]})
            s["segments"] = []
            s["silent_units"] = units
            continue
        new = []
        for k, ln in enumerate(lines):
            units = old[k]["units"] if k < len(old) else []
            new.append({"units": list(units), "text": ln})
        for seg in old[len(lines):]:  # fewer lines: their units appear with the last line
            new[-1]["units"] = sorted(set(new[-1]["units"]) | set(seg["units"]))
        s["segments"] = new
    return script


async def make_script(ctx: TaskContext, cfg: Config, deck: dict[str, Any], pages: list[int], *, source: str,
                      style: str, length: str, extra: str, lo: float, hi: float) -> dict[str, Any]:
    from .commentary.writer import Writer

    slides = {s["index"]: s for s in deck["slides"]}
    outline = "\n".join(f"{i}. {_clean(slides[i].get('title')) or _clean((slides[i]['shapes'] or [{}])[0].get('text', ''))[:30]}"
                        for i in pages)
    writer = Writer(cfg) if source != "none" else None
    out_slides = []
    prev = ""
    for k, i in enumerate(pages):
        s = slides[i]
        u = build_units(s)
        notes = _clean(s.get("notes")) if source in ("auto", "notes") else ""
        if source == "notes" and not notes:
            notes = ""
        ctx.progress(lo + (hi - lo) * k / len(pages), f"AI 写解说词：第 {i} 页（{k + 1}/{len(pages)}）…")
        if source == "none":
            sc = {"title": _clean(s.get("title")), "chapter": k == 0, "emphasis": [],
                  "segments": [{"units": [x["n"]], "text": ""} for x in u["units"]] or []}
        elif source == "notes" and not notes:
            sc = {"title": _clean(s.get("title")), "chapter": False, "emphasis": [], "segments": [],
                  "silent_units": [x["n"] for x in u["units"]]}
        else:
            sc = await _slide_script(writer, s, u["units"], page=k + 1, total=len(pages), outline=outline, prev=prev,
                                     style=style, length=length, extra=extra, notes=notes, opening=k == 0,
                                     closing=k == len(pages) - 1)
        prev = "；".join(seg["text"] for seg in sc["segments"])[-120:]
        out_slides.append({"index": i, "image": s["image"], **u, **sc,
                           "title": sc.get("title") or _clean(s.get("title"))})
    head = await _deck_title(writer, outline, _clean(" ".join(x.get("text", "") for x in slides[pages[0]]["shapes"]))) \
        if writer else {"title": "", "subtitle": ""}
    return {"version": 1, "slides": out_slides, "intro": head, "llm_calls": writer.calls if writer else 0}


# ---------------------------------------------------------------------------
# voice and timing

VOICE_STYLES = {"news_male": "narration-professional", "calm_male": "narration-relaxed",
                "deep_male": "", "sunny_male": "", "warm_female": "", "intellectual_female": "", "lively_female": ""}


async def voice_script(ctx: TaskContext, cfg: Config, script: dict[str, Any], out: Path, *, engine: str | None,
                       voice: str, voice_name: str | None, rate: float | None, lo: float, hi: float) -> dict[str, Any]:
    """TTS per sentence (cached by text + voice), then local timing per slide:
    slide['cues'] = [{t, units, bounds}], slide['audio'] = [{path, t, dur, text}], slide['length']."""
    from .ai import tts
    from .ai.audio import wav_duration
    from .shortvideo import VOICES, _voice

    engine = engine or cfg.get("tts", "engine")
    rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
    candidates = await _voice(cfg, engine, voice, voice_name)
    style = VOICE_STYLES.get(voice, "") if engine == "azure" and not voice_name else None
    voice_used = ""
    tdir = out / "voice"
    tdir.mkdir(parents=True, exist_ok=True)
    jobs = [(s, seg, sent) for s in script["slides"] for seg in s["segments"] for sent in split_sentences(seg["text"])]
    done = 0

    async def say(text: str) -> tuple[Path, float]:
        nonlocal voice_used
        last: Exception | None = None
        for name in ([voice_used] if voice_used else candidates):
            key = hashlib.sha1(f"{engine}|{name}|{rate}|{style}|{text}".encode()).hexdigest()[:16]
            wav = tdir / f"{key}.wav"
            try:
                if not wav.exists():
                    await tts.synthesize_to_wav(cfg, engine, text, name, rate, wav, style or None)
                voice_used = name
                return wav, wav_duration(wav)
            except Exception as e:  # noqa: BLE001 - next voice of the preset
                last = e
        raise PptError(f"配音失败：{str(last)[:200]}")

    for s in script["slides"]:
        t = LEAD_IN
        cues, audio = [], []
        units = {u["n"]: u for u in s["units"]}
        for seg in s["segments"]:
            seg["t0"] = round(t, 3)
            sentences = split_sentences(seg["text"]) if seg["text"] else []
            ids = [x for x in seg["units"] if x in units]
            if ids:
                cues.append({"t": round(max(0.25, t - 0.15), 3), "units": ids, "bounds": _union([units[x] for x in ids])})
            if not sentences:
                t += 1.4  # no narration: a unit every 1.4 s
                seg["t1"] = round(t, 3)
                continue
            for sent in sentences:
                done += 1
                ctx.progress(lo + (hi - lo) * done / max(1, len(jobs)), f"配音 {done}/{len(jobs)}（第 {s['index']} 页）…")
                wav, dur = await say(sent)
                audio.append({"path": str(wav), "t": round(t, 3), "dur": round(dur, 3), "text": sent})
                t += dur + SENT_GAP
            seg["t1"] = round(t - SENT_GAP, 3)
            t += SEG_GAP - SENT_GAP
        silent = [x for x in s.get("silent_units") or [] if x in units]
        if silent:
            cues.insert(0, {"t": 0.3, "units": silent, "bounds": _union([units[x] for x in silent])})
        s["cues"] = cues
        s["audio"] = audio
        s["length"] = round(max(t + TAIL, (cues[-1]["t"] + 2.5) if cues else 4.0, 3.5), 3)
    label = VOICES.get(voice, (voice,))[0] if not voice_name else voice_name
    return {"voice": voice_used, "label": label, "engine": engine, "style": style or ""}


# ---------------------------------------------------------------------------
# camera that follows the narration

def _rect(b: dict[str, float] | None, maxz: float, img_ratio: float) -> tuple[float, float, float]:
    """(x%, y%, size%) of the affine rect that zooms onto bounds b (fractions of the slide image)."""
    if not b or maxz <= 1.001:
        return 0.0, 0.0, 100.0
    x, y, w, h = b["x"], b["y"], b["w"], b["h"]
    if img_ratio < 0.999:  # pillarboxed (4:3 slides in a 16:9 frame)
        x, w = 0.5 + (x - 0.5) * img_ratio, w * img_ratio
    elif img_ratio > 1.001:
        y, h = 0.5 + (y - 0.5) / img_ratio, h / img_ratio
    z = min(maxz, 0.82 / max(w, h, 0.05))
    if z < 1.06:
        z = min(maxz, 1.06)
    S = 100.0 * z
    cx, cy = x + w / 2, y + h / 2
    X = min(0.0, max(100.0 - S, 50.0 - cx * S))
    Y = min(0.0, max(100.0 - S, 50.0 - cy * S))
    return X, Y, S


def _rs(r: tuple[float, float, float]) -> str:
    return f"{r[0]:.2f}%/{r[1]:.2f}%:{r[2]:.2f}%x{r[2]:.2f}%"


def camera_keys(length: float, events: list[tuple[float, dict | None]], maxz: float, img_ratio: float,
                start: dict | None = None, end_full: bool = True, move: float = 0.9) -> str | None:
    """Keyframe string for transition.rect: starts at 'start' (None = whole slide), moves to each
    event's bounds at its time, returns to the whole slide before the end."""
    if maxz <= 1.001:
        return None
    full = (0.0, 0.0, 100.0)
    cur = _rect(start, maxz, img_ratio) if start else full
    # the key where a move STARTS gets the smooth (eased) type; holds stay linear (no overshoot)
    keys = [[0.0, cur, "="]]
    for t, b in events:
        t = max(0.0, min(t, length - 0.3))
        r = _rect(b, maxz, img_ratio)
        if r == cur:
            continue
        if keys[-1][0] < t:
            keys.append([t, cur, "="])
        keys[-1][2] = "~="
        keys.append([min(length - 0.1, t + move), r, "="])
        cur = r
    if end_full and cur != full:
        back = max(keys[-1][0] + 0.2, length - 1.4)
        if back < length - 0.2:
            keys.append([back, cur, "~="])
            keys.append([length - 0.25, full, "="])
    if len(keys) == 1:  # nothing to follow: a slow push-in
        keys.append([length, (-2.0, -2.0, 104.0), "="])
    out, last_t = [], -1.0
    for t, r, op in keys:
        if t <= last_t:
            t = last_t + 0.04
        last_t = t
        out.append(f"{'0' if t == 0 else f':{t:.3f}'}{op}{_rs(r)}")
    return "; ".join(out)


def camera_filter(keys: str | None) -> list[dict[str, Any]]:
    if not keys:
        return []
    return [{"id": "affineSizePosition", "properties": {
        "transition.rect": keys, "transition.fill": 1, "transition.distort": 0,
        "transition.valign": "middle", "transition.halign": "center"}}]


# ---------------------------------------------------------------------------
# inspect + script (cached in the work folder next to the PPT)

def work_folder(pptx: Path) -> Path:
    return pptx.parent / f"{pptx.stem}-解说视频"


async def inspect(ctx: TaskContext, pptx: Path, work: Path, width: int, lo: float, hi: float) -> dict[str, Any]:
    st = pptx.stat()
    key = f"{pptx.resolve()}|{st.st_size}|{int(st.st_mtime)}|{width}"
    cache = work / "deck.json"
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("key") == key and all(Path(s["image"]).exists() for s in data["slides"]):
            return data
    ctx.progress(lo, "PowerPoint 打开文件、导出每页画面…")
    res = await run_worker(ctx, {"action": "inspect", "pptx": str(pptx.resolve()), "out_dir": str(work / "slides"),
                                 "width": width}, work, lo, hi, "读取 PPT")
    res["key"] = key
    cache.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def _pages(deck: dict[str, Any], slides: str) -> list[int]:
    n = len(deck["slides"])
    if slides.strip():
        pages = parse_range(slides, n)
    else:
        pages = [s["index"] for s in deck["slides"] if not s.get("hidden")]
    if not pages:
        raise PptError("没有要做的页（页码范围不对，或者全部是隐藏页）")
    return pages


async def get_script(ctx: TaskContext, cfg: Config, pptx: Path, work: Path, deck: dict[str, Any], pages: list[int], *,
                     source: str, style: str, length: str, extra: str, rewrite: bool, lo: float, hi: float
                     ) -> dict[str, Any]:
    key = hashlib.sha1(json.dumps([deck["key"], pages, source, style, length, extra], ensure_ascii=False)
                       .encode()).hexdigest()[:16]
    cache = work / "script.json"
    if cache.exists() and not rewrite:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("key") == key:
            return data
    data = await make_script(ctx, cfg, deck, pages, source=source, style=style, length=length, extra=extra, lo=lo, hi=hi)
    data["key"] = key
    cache.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


async def ppt_script(ctx: TaskContext, cfg: Config, sc=None, *, pptx: str, slides: str = "", source: str = "auto",
                     style: str = "formal", length: str = "medium", extra: str = "", rewrite: bool = False,
                     width: int = 1920) -> dict[str, Any]:
    """Step 1 (no editor needed): slide images + the narration script, as editable text."""
    p = Path(pptx.strip().strip('"'))
    if not p.exists() or p.suffix.lower() not in (".pptx", ".ppt", ".pptm", ".ppsx"):
        raise PptError(f"找不到 PPT 文件：{p}")
    work = work_folder(p)
    deck = await inspect(ctx, p, work, width, 0, 25)
    pages = _pages(deck, slides)
    script = await get_script(ctx, cfg, p, work, deck, pages, source=source, style=style, length=length, extra=extra,
                              rewrite=rewrite, lo=25, hi=98)
    chars = sum(len(seg["text"]) for s in script["slides"] for seg in s["segments"])
    return {"summary": f"解说词写好了：{len(pages)} 页，约 {chars} 字（大约 {chars / 4.6 / 60:.1f} 分钟）。",
            "text": script_to_text(script), "folder": str(work), "pages": pages, "chars": chars,
            "intro": script.get("intro") or {}}


# ---------------------------------------------------------------------------
# engines

def _entrance(u: dict[str, Any], k: int, anim: str) -> tuple[int, int]:
    fixed = ANIM_SETS.get(anim)
    if fixed:
        fx = fixed[k % len(fixed)]
        if fx[0] == FX_FLY:  # fly in from the side the element is on
            cx = u["x"] + u["w"] / 2
            return FX_FLY, DIR_LEFT if cx < 0.4 else DIR_RIGHT if cx > 0.6 else DIR_DOWN
        return fx
    if u["kind"] == "title":
        return [(FX_FADEDZOOM, 0), (FX_WIPE, DIR_LEFT), (FX_ASCEND, 0)][k % 3]
    if u["kind"] in ("picture", "chart", "smartart"):
        return [(FX_FADEDZOOM, 0), (FX_EXPAND, 0), (FX_ZOOM, 0)][k % 3]
    if u["kind"] == "table":
        return FX_WIPE, DIR_UP
    cx = u["x"] + u["w"] / 2
    side = DIR_LEFT if cx < 0.4 else DIR_RIGHT if cx > 0.6 else DIR_DOWN
    return [(FX_FLY, side), (FX_RISEUP, 0), (FX_FADEDZOOM, 0), (FX_FLOAT, 0), (FX_SWIVEL, 0), (FX_ASCEND, 0)][k % 6]


async def render_powerpoint(ctx: TaskContext, cfg: Config, pptx: Path, work: Path, script: dict[str, Any], *,
                            anim: str, transition: str, emphasis: bool, height: int, lo: float, hi: float
                            ) -> tuple[Path, list[dict[str, Any]]]:
    """Silent MP4 with native animations; -> (video, blocks [{in, out, offset}] in video seconds)."""
    from .commentary.media import probe

    plan, expected, k_fx = [], 0.0, 0
    normal, strong = PPT_TRANSITIONS.get(transition, PPT_TRANSITIONS["varied"]), PPT_STRONG
    seq_n = seq_s = 0
    for i, s in enumerate(script["slides"]):
        if transition == "none":
            tr, trd = 0, 0.0
        elif i == 0:
            tr, trd = TR_FADE, 1.0
        elif s.get("chapter") and transition == "varied":
            tr, trd = strong[seq_s % len(strong)], 1.4
            seq_s += 1
        else:
            tr, trd = normal[seq_n % len(normal)], 1.0
            seq_n += 1
        units = {u["n"]: u for u in s["units"]}
        effects_ = []
        for cue in s["cues"]:
            for j, n in enumerate(cue["units"]):
                u = units[n]
                fx, direction = _entrance(u, k_fx, anim)
                k_fx += 1
                effects_.append({"ids": u["ids"], "effect": fx, "direction": direction,
                                 "delay": round(cue["t"] + 0.12 * j, 3), "duration": 0.6 if fx != FX_FLY else 0.5,
                                 "emphasis": bool(emphasis and n in s.get("emphasis", []))})
        plan.append({"index": s["index"], "duration": s["length"], "transition": tr, "transition_duration": trd,
                     "effects": effects_, "ungroup": s.get("ungroup") or []})
        s["tr"] = trd
        expected += trd + s["length"]
    video = work / "powerpoint_animated.mp4"
    res = await run_worker(ctx, {"action": "video", "pptx": str(pptx.resolve()), "out": str(video),
                                 "save_copy": str(work / f"{pptx.stem}-视频版.pptx"), "height": height, "fps": FPS,
                                 "quality": 85, "expected_seconds": expected, "slides": plan}, work, lo, hi,
                           f"PowerPoint 导出动画视频（约 {expected / 60:.0f} 分钟的内容，导出时间差不多）")
    real = float((await probe(cfg, video)).get("duration") or 0)
    scale = real / expected if real > 1 and expected > 1 else 1.0
    if abs(scale - 1) > 0.03:
        log.warning("PowerPoint video is %.1fs, planned %.1fs (scale %.3f)", real, expected, scale)
    blocks, t = [], 0.0
    for s in script["slides"]:
        L = (s["tr"] + s["length"]) * scale
        blocks.append({"in": round(t, 3), "out": round(t + L, 3), "offset": round(s["tr"] * scale, 3), "scale": scale})
        t += L
    for w in res.get("warnings") or []:
        log.info("powerpoint: %s", w)
    return video, blocks


async def render_states(ctx: TaskContext, pptx: Path, work: Path, script: dict[str, Any], width: int,
                        lo: float, hi: float) -> None:
    """slide['states'] = [state_00.png (cue units hidden), state_01.png, ...]."""
    req = []
    for s in script["slides"]:
        units = {u["n"]: u for u in s["units"]}
        cues = [[i for n in c["units"] for i in units[n]["ids"]] for c in s["cues"]]
        req.append({"index": s["index"], "out_dir": str(work / "states" / f"slide_{s['index']:02d}"), "cues": cues,
                    "ungroup": s.get("ungroup") or []})
    res = await run_worker(ctx, {"action": "states", "pptx": str(pptx.resolve()), "width": width, "slides": req},
                           work, lo, hi, "PowerPoint 导出逐块出现的画面")
    files = {x["index"]: x["files"] for x in res["slides"]}
    for s in script["slides"]:
        s["states"] = files.get(s["index"]) or [s["image"]]


# ---------------------------------------------------------------------------
# the AICut project

async def _place_v1(sc: ShotcutClient, clips: list[dict[str, Any]], *, margin_frames: float = 2.0
                    ) -> tuple[int, list[str]]:
    """clips: [{path, dur | in+out, trans: (resource, d) to the NEXT clip | None}] appended one after another;
    each clip is lengthened by its outgoing transition, so after the (ripple) transitions every clip starts
    exactly at the sum of the planned durations before it.

    margin_frames: how many frames before the end of the media file a section may still reach. The default
    keeps 2 frames of safety for sections cut out of a long video (PPT pages). A clip that uses the whole
    file on purpose (one rendered animation shot per file) passes 0: with the default every such clip lost
    2 frames, 296 shots of a long film drifted 17 s from the narration, which sits at the planned times."""
    # A section of a video ('max' = media length) cannot be lengthened past the end of the file: clamp
    # 'out', and shorten the outgoing transition to the material that is left (or cut when there is none).
    margin = max(0.0, float(margin_frames)) / FPS
    for c in clips:
        if "in" not in c or not c.get("max"):
            continue
        end = float(c["max"]) - margin
        d = float(c["trans"][1]) if c.get("trans") else 0.0
        if float(c["out"]) + d > end:
            # keep the dissolve and give up the last bit of the page (its tail is silence)
            if end - d > float(c["in"]) + 1.0:
                c["out"] = round(end - d, 3)
            else:
                c["out"] = round(min(float(c["out"]), end), 3)
                c["trans"] = None

    # A transition into a clip overlaps that clip's first d seconds, and the editor refuses a transition that
    # is not shorter than the clip's length left after the one before it (which is why a page state of
    # 0.3 s after a 0.35 s dissolve failed: "transition (11 frames) must be shorter than both clips (9 and
    # 350 frames)"). Short states are common (cues close together), so shorten the dissolve into a short
    # clip to what it can take, or cut when almost nothing is left; the planned durations do not change.
    def planned(c: dict[str, Any]) -> float:
        return float(c["dur"]) if "dur" in c else float(c["out"]) - float(c["in"])

    for j in range(1, len(clips)):
        prev = clips[j - 1]
        if not prev.get("trans"):
            continue
        res_, d = prev["trans"]
        room = planned(clips[j]) - 4.0 / FPS
        if float(d) > room:
            prev["trans"] = (res_, round(room, 3)) if room >= 0.12 else None

    def params(c: dict[str, Any]) -> dict[str, Any]:
        d = c["trans"][1] if c.get("trans") else 0.0
        if "in" in c:
            return {"path": c["path"], "in_sec": c["in"], "out_sec": round(c["out"] + d, 3)}
        return {"path": c["path"], "duration_sec": round(c["dur"] + d, 3)}
    first = await sc.call("timeline.insert", **params(clips[0]))
    track = first["track"]
    uuids = [first["uuid"]]
    for k in range(1, len(clips), 60):
        res = await sc.call("edit.batch", label="PPT 视频：画面", calls=[
            {"method": "timeline.insert", "params": {"track": track, **params(c)}} for c in clips[k:k + 60]])
        uuids += [r["uuid"] for r in res["results"]]
    calls = []
    for j, c in enumerate(clips[:-1]):
        if c.get("trans"):
            res_, d = c["trans"]
            p = {"uuid": uuids[j + 1], "duration_sec": d, "ripple": True, "resource": res_}
            if res_:
                p["softness"] = 0.2
            calls.append({"method": "timeline.add_transition", "params": p})
    for k in range(0, len(calls), 60):
        await sc.call("edit.batch", label="PPT 视频：转场", calls=calls[k:k + 60])
    return track, uuids


async def ppt_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, pptx: str, slides: str = "",
                    engine: str = "powerpoint", source: str = "auto", style: str = "formal", length: str = "medium",
                    extra: str = "", script_text: str | None = None, rewrite: bool = False,
                    voice: str = "news_male", voice_name: str | None = None, tts_engine: str | None = None,
                    rate: float | None = None, camera: str = "medium", anim: str = "varied",
                    transition: str = "varied", emphasis: bool = True, accents: bool = True, look: str = "vibrant",
                    look_strength: float = 0.35, intro: str = "ai", intro_title: str = "", intro_subtitle: str = "",
                    outro: str = "谢谢观看", subtitles: bool = True, subtitle_template: str = "",
                    bgm: dict[str, Any] | None = None, resolution: int = 1080, force: bool = False,
                    export: bool = True, hf: str = "auto", hf_max: int = 6, hf_style: str = "ppt",
                    hf_mode: str = "ai") -> dict[str, Any]:
    from .commentary import mix as mix_lib
    from .commentary.media import loudness
    from .pipelines import export_result, subtitle_style
    from .shortvideo import BGM_UNDER_VOICE, NARRATION_LUFS, _music, _subtitle_style

    t0 = time.time()
    if engine not in ("powerpoint", "aicut"):
        raise PptError("engine 只能是 powerpoint（PowerPoint 原生元素动画）或 aicut（AICut 逐块浮现，快）")
    if camera not in CAMERA:
        raise PptError(f"camera 只能是 {', '.join(CAMERA)}")
    if look not in LOOKS:
        raise PptError(f"look 只能是 {', '.join(LOOKS)}")
    W, H = (1920, 1080) if int(resolution) >= 1080 else (1280, 720)
    p = Path(pptx.strip().strip('"'))
    if not p.exists():
        raise PptError(f"找不到 PPT 文件：{p}")
    work = work_folder(p)
    notes: list[str] = []
    bgm = bgm or {"mode": "auto", "mood": "科技"}

    # 1. slides, script, voice ------------------------------------------------------------
    deck = await inspect(ctx, p, work, 1920, 0, 6)
    pages = _pages(deck, slides)
    script = await get_script(ctx, cfg, p, work, deck, pages, source=source, style=style, length=length, extra=extra,
                              rewrite=rewrite, lo=6, hi=22)
    if script_text:
        script = apply_text(script, script_text)
        (work / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    narrated = source != "none" and any(seg["text"] for s in script["slides"] for seg in s["segments"])
    vinfo = await voice_script(ctx, cfg, script, work, engine=tts_engine, voice=voice, voice_name=voice_name, rate=rate,
                               lo=22, hi=40)
    if not narrated:
        vinfo.update(voice="", label="无")
    img_ratio = (deck["slide_width"] / deck["slide_height"]) / (16 / 9)
    maxz = CAMERA[camera]

    # 2. picture ---------------------------------------------------------------------------
    if engine == "powerpoint":
        raw, blocks = await render_powerpoint(ctx, cfg, p, work, script, anim=anim, transition=transition,
                                              emphasis=emphasis, height=H, lo=40, hi=82)
    else:
        await render_states(ctx, p, work, script, W, 40, 60)
        raw, blocks = None, [{"offset": 0.0, "scale": 1.0} for _ in script["slides"]]

    # 2b. HyperFrames pages ---------------------------------------------------------------------
    hf_clips: dict[int, Path] = {}
    if hf not in ("off", "auto", "opener"):
        raise PptError("hf 只能是 off / auto / opener")
    if hf_mode not in ("ai", "template"):
        raise PptError("hf_mode 只能是 ai（AI 自由创作）或 template（固定模板）")
    chosen = __import__("aicut_agent.hfmotion", fromlist=["x"]).choose(script["slides"], hf, int(hf_max),
                                                                      ai=hf_mode == "ai") if hf != "off" else []
    if chosen:
        from . import hfmotion

        if not hfmotion.npx():
            notes.append("没有找到 Node.js（npx），HyperFrames 动态图形页没有做，用的是 PowerPoint 画面")
            chosen = []
        deck_title = _clean((script.get("intro") or {}).get("title")) or p.stem
        for j, k in enumerate(chosen):
            s, b = script["slides"][k], blocks[k]
            m = dict(s.get("motion") or {})
            if s.get("motion_override") and s["motion_override"] != "none":
                m["type"] = s["motion_override"]
            L = (b["out"] - b["in"]) if engine == "powerpoint" else s["length"]
            pal = await hfmotion.palette(cfg, Path(s["image"]), hf_style)
            lo_, hi_ = 82 + 6 * j / len(chosen), 82 + 6 * (j + 1) / len(chosen)
            label = f"第 {s['index']} 页动态图形（{hfmotion.TYPES.get(m['type'], m['type'])}）"
            base = work / "hyperframes" / f"slide_{s['index']:02d}"
            errors = []
            if hf_mode == "ai":  # the model designs the page itself
                from . import hfai

                try:
                    html_path = await hfai.create(ctx, cfg, s, base.with_name(base.name + "_ai"), duration=L + 1.0,
                                                  offset=b["offset"], page=s["index"], total=len(deck["slides"]),
                                                  deck=deck_title, palette=pal, kind=m["type"], label=label,
                                                  lo=lo_, hi=lo_ + (hi_ - lo_) * 0.6)
                    key = hashlib.sha1(html_path.read_bytes()).hexdigest()[:16]
                    hf_clips[k] = await hfmotion.render_project(ctx, html_path.parent, base.with_name(base.name + "_ai.mp4"),
                                                                key, label, lo_ + (hi_ - lo_) * 0.6, hi_)
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - fall back to the template
                    errors.append(f"AI 创作没成功（{str(e)[:120]}）")
            if (s.get("motion") or {}).get("type") == m["type"] and m["type"] != "none":
                try:
                    data = hfmotion.build_data(s, m, duration=L + 1.0, offset=b["offset"], page=s["index"],
                                               total=len(deck["slides"]), deck=deck_title, palette=pal)
                    hf_clips[k] = await hfmotion.render(ctx, data, base, base.with_suffix(".mp4"), label, lo_, hi_)
                    if errors:
                        notes.append(f"第 {s['index']} 页：{errors[0]}，用了固定模板")
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - this page stays a PowerPoint page
                    errors.append(f"模板渲染失败（{str(e)[:120]}）")
            notes.append(f"第 {s['index']} 页的动态图形没做成，用了 PowerPoint 画面：" + "；".join(errors))

    # real lengths of the rendered videos (a section must stay inside its file)
    from .commentary.media import probe as _probe

    raw_len = float((await _probe(cfg, raw)).get("duration") or 0) if raw else 0.0
    hf_len = {k: float((await _probe(cfg, v)).get("duration") or 0) for k, v in hf_clips.items()}

    # 3. timeline: picture -------------------------------------------------------------------
    ctx.progress(88, "在 AICut 里搭建时间线（镜头、转场、调色）…")
    await sc.call("project.new", force=force, profile={"width": W, "height": H, "fps": FPS})
    intro_len = 4.2 if intro != "none" else 0.0
    outro_len = 4.0 if outro.strip() else 0.0
    first_img, last_img = script["slides"][0]["image"], script["slides"][-1]["image"]
    clips: list[dict[str, Any]] = []
    plan_filters: list[list[dict[str, Any]]] = []
    rng = random.Random(7)
    kinds = AICUT_TRANSITIONS.get(transition, AICUT_TRANSITIONS["varied"])
    if intro_len:
        clips.append({"path": first_img, "dur": intro_len, "trans": ("", 0.8)})
        plan_filters.append(effects.build("blur", 0.45) + effects.build("ken_burns_in", 0.4)
                            + [{"id": "brightness", "properties": {"level": 0.62}}])
    starts: list[float] = []
    t = intro_len
    for i, (s, b) in enumerate(zip(script["slides"], blocks)):
        starts.append(t)
        sc_ = b["scale"]
        if i in hf_clips:  # a HyperFrames page: same start and length, dissolves in and out
            L = (b["out"] - b["in"]) if engine == "powerpoint" else s["length"]
            if clips and clips[-1].get("trans") is None:
                clips[-1]["trans"] = ("", 0.6)
            last_page = i == len(script["slides"]) - 1
            # the render is 1 s longer than the page: the outgoing dissolve plays over that tail
            clips.append({"path": str(hf_clips[i]), "in": 0.0, "out": round(L, 3), "max": hf_len.get(i, L + 1.0),
                          "trans": None if last_page else ("", 0.6)})
            plan_filters.append([])
            t += L
        elif engine == "powerpoint":
            L = b["out"] - b["in"]
            events = [(b["offset"] + c["t"] * sc_, c["bounds"]) for c in s["cues"]]
            clips.append({"path": str(raw), "in": b["in"], "out": b["out"], "max": raw_len, "trans": None})
            f = camera_filter(camera_keys(L, events, maxz, img_ratio))
            if accents and s.get("chapter") and i > 0:
                f = f + effects.build("flash", 0.5, 0.35)
            plan_filters.append(f)
            t += L
        else:
            L = s["length"]
            times = [0.0] + [c["t"] for c in s["cues"]]
            states = s["states"]
            prev_focus = None
            for k, st in enumerate(states):
                a = times[k] if k < len(times) else L
                e = times[k + 1] if k + 1 < len(times) else L
                if k == len(states) - 1:
                    e = L
                dur = max(0.2, e - a)
                last = k == len(states) - 1
                if not last:
                    tr = ("", REVEAL_DISSOLVE)
                elif i < len(script["slides"]) - 1 and kinds:
                    nxt = script["slides"][i + 1]
                    kind = rng.choice(AICUT_STRONG) if nxt.get("chapter") and transition == "varied" else \
                        kinds[i % len(kinds)]
                    tr = (effects.transition_resource(kind), 0.8)
                else:
                    tr = None
                focus = s["cues"][k - 1]["bounds"] if k > 0 else None
                ev = [(0.0, focus)] if k > 0 else []
                keys = camera_keys(dur, ev, maxz, img_ratio, start=prev_focus, end_full=last)
                clips.append({"path": st, "dur": dur, "trans": tr})
                f = camera_filter(keys)
                if k == 0 and accents and s.get("chapter") and i > 0:
                    f = f + effects.build("flash", 0.5, 0.35)
                plan_filters.append(f)
                prev_focus = focus
            t += L
    if outro_len:
        if clips[-1].get("trans") is None:
            clips[-1]["trans"] = ("", 0.8)
        clips.append({"path": last_img, "dur": outro_len, "trans": None})
        plan_filters.append(effects.build("blur", 0.45) + [{"id": "brightness", "properties": {"level": 0.6}}])
    total = t + outro_len
    v_track, uuids = await _place_v1(sc, clips)
    await sc.call("timeline.track", track=v_track, name="PPT 画面")
    calls = [{"method": "filter.add", "params": {"uuid": u, **spec}} for u, fs in zip(uuids, plan_filters) for spec in fs]
    for k in range(0, len(calls), 80):
        await sc.call("edit.batch", label="PPT 视频：镜头和点缀", calls=calls[k:k + 80])
    if look != "none":
        specs = effects.build(look, look_strength)
        await sc.call("edit.batch", label="PPT 视频：调色", calls=[
            {"method": "filter.add", "params": {"track": v_track, **spec}} for spec in specs])
    await sc.call("timeline.fade", uuid=uuids[0], in_sec=0.6)
    await sc.call("timeline.fade", uuid=uuids[-1], out_sec=1.2)

    # intro / outro text
    head = script.get("intro") or {}
    title = intro_title.strip() or head.get("title") or _clean(script["slides"][0].get("title")) or p.stem
    sub = intro_subtitle.strip() if intro_title.strip() or intro_subtitle.strip() else head.get("subtitle", "")
    if intro_len:
        txt = await sc.call("timeline.add_text", text=title, position_sec=0.35, duration_sec=intro_len - 0.5,
                            font="Microsoft YaHei", color="#ffffffff", outline_color="#cc000000", outline=3,
                            halign="center", valign="middle", geometry="10%/34%:80%x18%")
        await sc.call("edit.batch", label="PPT 视频：片头", calls=[
            {"method": "filter.add", "params": {"uuid": txt["uuid"], **spec}} for spec in effects.build("pop_in", 0.6, 0.6)])
        await sc.call("timeline.fade", uuid=txt["uuid"], out_sec=0.5)
        if sub:
            s2 = await sc.call("timeline.add_text", text=sub, position_sec=0.9, duration_sec=intro_len - 1.05,
                               font="Microsoft YaHei", color="#ffe8f0ff", outline_color="#aa000000", outline=2,
                               halign="center", valign="middle", geometry="15%/55%:70%x8%")
            await sc.call("edit.batch", label="PPT 视频：片头", calls=[
                {"method": "filter.add", "params": {"uuid": s2["uuid"], **spec}}
                for spec in effects.build("slide_in_bottom", 0.6, 0.6)])
            await sc.call("timeline.fade", uuid=s2["uuid"], out_sec=0.5)
    if outro_len:
        ot = await sc.call("timeline.add_text", text=outro.strip(), position_sec=round(total - outro_len + 0.5, 3),
                           duration_sec=outro_len - 0.7, font="Microsoft YaHei", color="#ffffffff",
                           outline_color="#cc000000", outline=3, halign="center", valign="middle",
                           geometry="15%/40%:70%x16%")
        await sc.call("edit.batch", label="PPT 视频：片尾", calls=[
            {"method": "filter.add", "params": {"uuid": ot["uuid"], **spec}} for spec in effects.build("pop_in", 0.6, 0.6)])
        await sc.call("timeline.fade", uuid=ot["uuid"], out_sec=0.8)

    # 4. narration + subtitles ---------------------------------------------------------------
    ctx.progress(88, "放解说和字幕…")
    segs = []
    if narrated:
        a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        first_wav = next((Path(a["path"]) for s in script["slides"] for a in s["audio"]), None)
        lufs = await loudness(cfg, first_wav) if first_wav else None
        gain = max(-12.0, min(12.0, NARRATION_LUFS - lufs)) if lufs is not None else 0.0
        aclips = []
        for s, b, st in zip(script["slides"], blocks, starts):
            for a in s["audio"]:
                pos = st + b["offset"] + a["t"] * b["scale"]
                aclips.append({"path": a["path"], "in_sec": 0, "out_sec": a["dur"], "position_sec": round(pos, 3),
                               "gain_db": round(gain, 1)})
                segs.append({"start": pos, "end": pos + a["dur"], "text": a["text"]})
        for k in range(0, len(aclips), 200):
            await sc.call("timeline.place_clips", track=a_track, clips=aclips[k:k + 200], label="PPT 视频：解说")
        await sc.call("timeline.track", track=a_track, name="解说")
    if subtitles and segs:
        cues = segments_to_cues(segs, float(cfg.get("asr", "max_line_chars") or 18) + 4)
        srt = work / "解说字幕.srt"
        srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
        imp = await sc.call("subtitles.import", path=str(srt), name="解说字幕", language="chi")
        style_ = await _subtitle_style(cfg, subtitle_template, "landscape", notes) if subtitle_template else \
            subtitle_style(cfg)
        style_["geometry"] = "6%/89%:88%x8%"
        await sc.call("subtitles.burn_in", name=imp["name"], **style_)

    # 5. music ---------------------------------------------------------------------------------
    credits: list[str] = []
    music, music_note = await _music(ctx, cfg, bgm, bgm.get("mood") or "科技", bgm.get("query") or "", total, notes,
                                     credits)
    if music:
        ctx.progress(91, "配乐整平电平、压在解说下面…")
        if narrated:
            levelled = await mix_lib.level_bgm(cfg, music, work)
            mgain = NARRATION_LUFS - BGM_UNDER_VOICE - (-23.0)
        else:
            levelled, mgain = await mix_lib.level_bgm(cfg, music, work, lufs=-14.5, true_peak=-1.5), 0.0
        from .commentary.media import probe

        mdur = (await probe(cfg, levelled))["duration"] or total
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        mclips, pos = [], 0.0
        while pos < total - 0.05:
            seg = min(mdur, total - pos)
            mclips.append({"path": str(levelled), "in_sec": 0, "out_sec": round(seg, 3), "position_sec": round(pos, 3),
                           "gain_db": round(mgain, 1)})
            pos += seg
        await sc.call("timeline.place_clips", track=m_track, clips=mclips, label="PPT 视频：配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        placed = st["tracks"][m_track]["clips"]
        if placed:
            await sc.call("timeline.fade", uuid=placed[0]["uuid"], in_sec=1.0)
            await sc.call("timeline.fade", uuid=placed[-1]["uuid"], out_sec=min(3.0, total / 4))

    # 6. save + export -----------------------------------------------------------------------------
    name = _safe(f"{p.stem}-解说视频")
    project = work / f"{name}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    if credits:
        (work / "素材署名.txt").write_text("\n".join(credits), encoding="utf-8")
    video, export_line = None, "满意后 AI > 快速导出 MP4。"
    if export:
        video, export_line = await export_result(ctx, sc, work / f"{name}.mp4", 92, 99.5, cfg)
    chars = sum(len(a["text"]) for s in script["slides"] for a in s.get("audio", []))
    eng = "PowerPoint 原生元素动画" if engine == "powerpoint" else "AICut 逐块浮现"
    summary = (f"PPT 解说视频完成：{len(pages)} 页，{total / 60:.1f} 分钟（{eng}，镜头{camera}，调色 {look}）。\n"
               f"解说：{STYLES.get(style, STYLES['formal'])[0]}，{chars} 字，配音 {vinfo['label']}"
               f"{'（' + vinfo['voice'] + '）' if vinfo['voice'] else ''}；配乐：{music_note}。\n"
               f"片头：{title if intro_len else '无'}；片尾：{outro.strip() or '无'}；字幕：{'有' if subtitles and segs else '无'}。\n"
               + (f"HyperFrames 动态图形页：第 {'、'.join(str(script['slides'][k]['index']) for k in sorted(hf_clips))} 页。\n"
                  if hf_clips else "")
               + "".join(f"注意：{x}\n" for x in notes)
               + (f"带动画的 PPT 副本：{work / (p.stem + '-视频版.pptx')}\n" if engine == "powerpoint" else "")
               + f"工程已保存：{project}\n用时 {time.time() - t0:.0f} 秒。\n{export_line}\n"
               "改解说：AI > PPT 转解说视频，勾“先看解说词”改好再生成（只重新配改过的句子）。")
    return {"summary": summary, "project": str(project), "video": video, "folder": str(work),
            "duration_sec": round(total, 2), "pages": pages, "chars": chars, "notes": notes,
            "hyperframes_pages": [script["slides"][k]["index"] for k in sorted(hf_clips)],
            "llm_calls": script.get("llm_calls", 0)}
