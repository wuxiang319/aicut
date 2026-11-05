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


def find_action_bursts(cuts: list[float] | None, segments: list[dict[str, Any]],
                       start: float, cutoff: float,
                       existing_gaps: list[tuple[float, float]] | None = None,
                       max_bursts: int = 15) -> list[tuple[float, float]]:
    """Detect dense clusters of short shots (0.8s - 3.8s) indicating action stunts, crashes, fights,
    or rapid cutaways that might fall between dialogue and be missed by the 8s silence gap."""
    if not cuts or len(cuts) < 3:
        return []
    valid_cuts = sorted(c for c in cuts if start <= c <= cutoff)
    if len(valid_cuts) < 3:
        return []

    # Identify individual short/action shots between cuts (action stunts/crashes can last up to 5.5s)
    shots = [(a, b) for a, b in zip(valid_cuts, valid_cuts[1:]) if 0.8 <= (b - a) <= 5.5]
    if not shots:
        return []

    # Find clusters where shots are consecutive or very close (gap between shots <= 2.2s)
    clusters: list[list[tuple[float, float]]] = []
    curr: list[tuple[float, float]] = [shots[0]]
    for s in shots[1:]:
        if s[0] - curr[-1][1] <= 2.2:
            curr.append(s)
        else:
            if len(curr) >= 2:
                clusters.append(curr)
            curr = [s]
    if len(curr) >= 2:
        clusters.append(curr)

    bursts: list[tuple[float, float]] = []
    for cl in clusters:
        t0, t1 = cl[0][0], cl[-1][1]
        t0 = max(start, t0 - 0.2)
        t1 = min(cutoff, t1 + 0.2)
        if t1 - t0 < 1.5:
            continue
        overlap = False
        for g0, g1 in (existing_gaps or []):
            inter = max(0.0, min(t1, g1) - max(t0, g0))
            # Only consider it duplicate if > 60% of the burst is already inside an existing gap
            if inter > 0.6 * (t1 - t0):
                overlap = True
                break
        if not overlap:
            bursts.append((round(t0, 2), round(t1, 2)))

    return bursts[:max_bursts]


def sample_gap_times(a: float, b: float, cuts: list[float] | None = None) -> list[float]:
    """Sample key timestamps for a gap. If hard cuts exist inside the gap, sample across individual
    shots so instantaneous stunt/crash actions are never missed."""
    dur = b - a
    in_cuts = [c for c in (cuts or []) if a + 0.4 < c < b - 0.4]
    if in_cuts:
        points = [a] + in_cuts + [b]
        shot_mids = [(p0 + p1) / 2 for p0, p1 in zip(points, points[1:]) if p1 - p0 >= 0.6]
        if 2 <= len(shot_mids) <= 4:
            return [round(t, 2) for t in shot_mids]
        if len(shot_mids) > 4:
            return [round(shot_mids[0], 2),
                    round(shot_mids[len(shot_mids) // 3], 2),
                    round(shot_mids[2 * len(shot_mids) // 3], 2),
                    round(shot_mids[-1], 2)]
    return [round(a + dur * f, 2) for f in (0.15, 0.5, 0.85)]


async def describe(cfg: Config, writer, src: Path, gaps: list[tuple[float, float]], cast: str,
                   progress=None, cuts: list[float] | None = None) -> list[dict[str, Any]]:
    """-> [{id, start, end, text, important}] in time order."""
    from .media import strip_jpeg

    picked = sorted(sorted(gaps, key=lambda g: g[0] - g[1])[:MAX_ITEMS])
    items = []
    for k, (a, b) in enumerate(picked):
        times = sample_gap_times(a, b, cuts)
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
            "谓语是他做了什么、发生了什么动作或意外（打斗、枪击、车辆撞击、受伤倒地、潜入搜寻、拿走物件、相遇逃跑、表情变化），再带上在哪、关键物件、字条或屏幕上的文字。"
            "特别注意动作戏与冲突戏：看清致命或致伤动作的真实原因（例如是车辆撞击还是开枪射击，是谁打倒了谁），写出动作真相，绝不臆测。"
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


def sample_recall_shots(cuts: list[float] | None, t0: float, t1: float,
                        max_shots: int = 4) -> list[tuple[float, float]]:
    """Find candidate short/insert shots between t0 and t1 that might carry non-dialogue plot points."""
    t0 = max(0.0, float(t0))
    t1 = max(t0 + 1.0, float(t1))
    dur = t1 - t0
    in_range = [c for c in (cuts or []) if t0 + 0.3 < c < t1 - 0.3]
    points = [t0] + in_range + [t1]
    shots = [(round(a, 2), round(b, 2)) for a, b in zip(points, points[1:]) if b - a >= 0.8]
    if not shots:
        step = min(4.0, dur / max_shots)
        n = max(1, min(max_shots, int(dur // step) or 1))
        shots = [(round(t0 + i * step, 2), round(min(t1, t0 + (i + 1) * step), 2)) for i in range(n)]

    def priority(s: tuple[float, float]) -> float:
        length = s[1] - s[0]
        # Insert/close-up shots typically last 1.2s to 5.5s
        return 0.0 if 1.2 <= length <= 5.5 else abs(length - 3.5)

    picked = sorted(sorted(shots, key=priority)[:max_shots], key=lambda s: s[0])
    return picked


async def build_recall_candidates(cfg: Config, src: Path,
                                  shots: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Generate 3-frame strip images for candidate shots."""
    from .media import strip_jpeg

    candidates = []
    for idx, (a, b) in enumerate(shots, 1):
        mid = (a + b) / 2
        times = [a + (b - a) * f for f in (0.15, 0.5, 0.85)]
        img = await strip_jpeg(cfg, src, times, 320)
        if img:
            candidates.append({"index": idx, "time": mid, "start": a, "end": b, "image": img})
    return candidates
