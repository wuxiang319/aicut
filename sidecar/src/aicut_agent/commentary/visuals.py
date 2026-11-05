"""What happens where nobody talks: the transcript only has dialogue, so fights, discoveries, a look,
someone leaving, a twist told by the picture are invisible to the writer. Every dialogue-free stretch
of the film gets a few frames looked at by the vision model, and the description goes into the scene
text the writer reads (as "[画面 V012 · 18 秒] …"), where it can also be used as an anchor."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from ..config import Config

log = logging.getLogger("aicut.commentary.visuals")

# "此时画面中出现了…" / "镜头里，…" / "可以看到…": a description of the image, not of the story. Both the
# vision output and the narration written from it are stripped of (or rewritten away from) these.
META_LEAD = re.compile(
    r"^[\s，,：:]*(?:(?:此时|这时|此刻|随后|接着|然后|紧接着)[，,]?\s*)?"
    r"(?:(?:画面|图像|图片|镜头|屏幕|影像)(?:中|里|上|内|转到|切到|切换到|来到|给到|对准|聚焦)?|"
    r"(?:可以|能够|能)?(?:看到|看见|见到)|只见|映入眼帘的是)[，,：:]?\s*"
    r"(?:(?:出现|显示|展示|呈现)了?[，,：:]?\s*)?")
META_ANY = re.compile(r"(?:此时|这时|此刻)[，,]?(?:的)?(?:画面|图像|镜头|屏幕)|(?:画面|图像|镜头|屏幕)(?:中|里|上|内)"
                      r"(?:出现|显示|展示|呈现|是|有)|(?:可以|能够|能)看到|映入眼帘|画面(?:一转|切到|转向)|镜头(?:一转|切到|转向|拉)")


def plain(text: str) -> str:
    """Drop leading 'picture/camera' framing so the sentence starts with who does what."""
    t = " ".join((text or "").split())
    for _ in range(3):
        n = META_LEAD.sub("", t, count=1).lstrip("，,：:、 ")
        if n == t or len(n) < 6:
            break
        t = n
    return t


META_START = re.compile(r"^\s*(?:(?:此时|这时|此刻|随后|接着)[，,]?\s*)?(?:画面|图像|图片|镜头|屏幕|影像|只见)")


def is_meta(text: str) -> bool:
    """True when a narration line talks about the picture/camera instead of the story."""
    return bool(META_START.match(text or "") or META_ANY.search(text or ""))

MIN_GAP = 8.0       # s without dialogue before the picture is described
CHUNK = 30.0        # long silent stretches are described in parts of this length
MAX_ITEMS = 60      # per film / episode (the longest stretches first)
BATCH = 6           # stretches per vision request


def find_gaps(segments: list[dict[str, Any]], start: float, cutoff: float,
              excluded: list[tuple[float, float]] | None, min_gap: float = MIN_GAP) -> list[tuple[float, float]]:
    """Dialogue-free stretches between start and cutoff, outside the excluded ranges, split into
    parts of at most CHUNK seconds."""
    marks = [(start, start)] + [(float(s["start"]), float(s["end"])) for s in segments] + [(cutoff, cutoff)]
    gaps: list[tuple[float, float]] = []
    for (_a0, a1), (b0, _b1) in zip(marks, marks[1:]):
        a, b = max(start, a1 + 0.3), min(cutoff, b0 - 0.3)
        if b - a < min_gap:
            continue
        pieces = [(a, b)]
        for x0, x1 in excluded or []:  # cut the excluded ranges out
            nxt = []
            for p0, p1 in pieces:
                if x1 <= p0 or x0 >= p1:
                    nxt.append((p0, p1))
                    continue
                if x0 > p0:
                    nxt.append((p0, x0))
                if x1 < p1:
                    nxt.append((x1, p1))
            pieces = nxt
        for p0, p1 in pieces:
            if p1 - p0 < min_gap:
                continue
            n = max(1, round((p1 - p0) / CHUNK))
            step = (p1 - p0) / n
            gaps += [(round(p0 + k * step, 2), round(p0 + (k + 1) * step, 2)) for k in range(n)]
    return gaps


async def describe(cfg: Config, writer, src: Path, gaps: list[tuple[float, float]], cast: str,
                   progress=None) -> list[dict[str, Any]]:
    """-> [{id, start, end, text, important}] in time order."""
    from .media import strip_jpeg

    picked = sorted(sorted(gaps, key=lambda g: g[0] - g[1])[:MAX_ITEMS])
    items = []
    for k, (a, b) in enumerate(picked):
        times = [a + (b - a) * f for f in (0.15, 0.5, 0.85)]
        img = await strip_jpeg(cfg, src, times, 320)
        if img:
            items.append({"id": f"V{k + 1:03d}", "start": a, "end": b, "image": img})
    out: list[dict[str, Any]] = []
    for i in range(0, len(items), BATCH):
        batch = items[i:i + BATCH]
        if progress:
            progress(i / max(1, len(items)), len(items))
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "下面是一部影片里几段**没有台词**的段落，每段一张图，从左到右是这段的开头、中间、结尾三帧。"
            "解说编剧只拿到了台词，看不到这些画面，所以请你替他看：\n"
            "text：用 15~60 字把这一段**当成剧情事件**写成一句陈述——主语是人物（按人物表认人，认不出就写外貌，如“黑衣男子”），"
            "谓语是他做了什么、发现了什么、拿走了什么、打斗、受伤、离开、相遇、表情变化，再带上在哪、关键物件、字条或屏幕上的文字。"
            "像在给没看片的人讲剧情梗概：直接写“某人做了某事”，"
            "**不要**用“画面中/图像里/镜头/此时/出现了/可以看到/只见”这类描述图片的口吻（写“黑衣男子推开仓库门，发现地上有血迹”，"
            "不写“此时画面中出现一名男子和一扇门”）。只写看得到的，不猜测动机；多帧之间要写出先后变化。\n"
            "important：这段画面是否交代了推动剧情的事（行动、发现、冲突、生死、关系变化、反转、关键物件）——"
            "是 true；只是空镜、风景、转场、走路、片头片尾字幕是 false。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + '只输出 JSON：{"items": [{"id": "V001", "text": "…", "important": true}]}')}]
        for it in batch:
            content.append({"type": "text", "text": f"段落 {it['id']}（{it['end'] - it['start']:.0f} 秒）"})
            content.append({"type": "image_url", "image_url": {"url": it["image"]}})
        try:
            data = await writer.ask_json("你是细心的影视审片员，替看不到画面的编剧描述画面。只输出 JSON。", content,
                                         vision=True)
        except Exception as e:  # noqa: BLE001 - this batch stays undescribed
            log.warning("visual gaps batch failed: %s", e)
            continue
        got = {str(x.get("id")): x for x in (data.get("items") if isinstance(data, dict) else data) or []
               if isinstance(x, dict)}
        for it in batch:
            r = got.get(it["id"])
            text = plain(str((r or {}).get("text") or ""))
            if text:
                out.append({"id": it["id"], "start": it["start"], "end": it["end"], "text": text[:120],
                            "important": bool((r or {}).get("important"))})
    return out


def for_scenes(visuals: list[dict[str, Any]], scenes: list) -> dict[str, list[dict[str, Any]]]:
    """Each description goes to the scene it follows (or the first scene). Unimportant short stretches
    are left out so the writer is not flooded with scenery."""
    by: dict[str, list[dict[str, Any]]] = {}
    for v in visuals:
        if not v["important"] and v["end"] - v["start"] < 20:
            continue
        host = scenes[0]
        for sc in scenes:
            if sc.start <= v["start"]:
                host = sc
            else:
                break
        by.setdefault(host.id, []).append(v)
    return by
