"""What happens where nobody talks: the transcript only has dialogue, so fights, discoveries, a look,
someone leaving, a twist told by the picture are invisible to the writer. Every dialogue-free stretch
of the film gets a few frames looked at by the vision model, and the description goes into the scene
text the writer reads (as "[画面 V012 · 18 秒] …"), where it can also be used as an anchor."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..config import Config

log = logging.getLogger("aicut.commentary.visuals")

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
            "text：用 15~60 字写这一段画面里发生了什么——谁（按人物表认人，认不出就写外貌）、在哪、做了什么、"
            "有什么变化（发现了什么、拿走了什么、打斗、受伤、离开、相遇、表情变化、关键物件、字条或屏幕上的文字）。"
            "只写看得到的，不猜测动机，不写镜头术语。\n"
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
            text = " ".join(str((r or {}).get("text") or "").split())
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
