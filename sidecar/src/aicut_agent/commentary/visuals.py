"""What happens where nobody talks: the transcript only has dialogue, so fights, discoveries, a look,
someone leaving, a twist told by the picture are invisible to the writer. Every dialogue-free stretch
of the film gets a few frames looked at by the vision model, and the description goes into the scene
text the writer reads (as "[画面 V012 · 18 秒] …"), where it can also be used as an anchor."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from pathlib import Path
from typing import Any

from ..config import Config
from . import tuning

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

# The narration talking about the text it was made from: "旁白道出…", "字幕显示…", "画面显示…", "台词里提到…". A line written from the
# subtitles or from a description of the picture sometimes keeps the words of its source; the narrator IS the narration, and the
# viewer sees the picture, so none of these belong in it.
_SOURCE = r"(?:旁白|画外音|解说员?|字幕|屏幕|画面|台词|对白)"
_SAYS = (r"(?:道出|说道|说出|说到|提到|提及|交代|讲述|讲到|点明|解释|透露|表示|写着|写道|显示|提示|告诉(?:我们|观众|大家)?|"
         r"揭示|揭晓|呈现|展示|给出|介绍)")
META_NARRATOR = re.compile(_SOURCE + r"(?:里|中|上|下方|上方)?[，,]?" + _SAYS + r"|解说员?(?:说|讲|认为|指出|提醒)")
# the same words at the very start of a line, taken off with what follows them kept: "旁白道出，他早已…" -> "他早已…"
NARRATOR_LEAD = re.compile(r"^[\s，,：:]*(?:(?:此时|这时|此刻|随后|接着|然后|紧接着)[，,]?\s*)?" + _SOURCE + r"(?:里|中|上|下方|上方)?[，,]?"
                           + _SAYS + r"[，,：:]?\s*(?:了|着)?[，,：:]?\s*")


# The tags the event chain puts in front of storyline facts ("【结局】…"). They are notes for the writer: the model sometimes
# copies one into the line it writes, and it was then voiced and subtitled.
EVENT_LABEL = re.compile(
    r"[【\[](?:规则|身份|叙事层次|真相|结局|动机|推断|推测|背景|转折|反转|高潮|伏笔|线索|细节|行动|危机|揭秘|悬念|高光)[】\]]\s*[:：]?"
)
LEADING_TAG = re.compile(r"^[\s，,：:]*[【\[][^】\]]{1,8}[】\]]\s*[:：]?\s*")
LEADING_COLON_TAG = re.compile(r"^[\s，,：:]*(?:真相|结局|背景|动机|身份|规则|叙事层次|反转|伏笔|推测|推断)[:：]\s*")


def strip_tags(text: str) -> str:
    """Only the classification tags of the event chain ("【结局】…", "真相：…") are taken off. For every line of the narration:
    plain() also takes off a leading "看到 / 见到 / 能看到", which is picture talk in a description but part of the
    sentence in a narration ("见到布伦南，莉娜转身就跑" must not become "布伦南，莉娜转身就跑")."""
    t = " ".join((text or "").split())
    for _ in range(3):
        n = LEADING_COLON_TAG.sub("", LEADING_TAG.sub("", EVENT_LABEL.sub("", t).strip()).strip()).strip()
        if n == t or not n:
            break
        t = n
    return t


def plain(text: str) -> str:
    """Drop leading 'picture/camera' framing so the sentence starts with who does what (and the event-chain tags)."""
    t = " ".join((text or "").split())
    for _ in range(3):
        t = EVENT_LABEL.sub("", t).strip()
        t = LEADING_TAG.sub("", t).strip()
        t = LEADING_COLON_TAG.sub("", t).strip()
        n = META_LEAD.sub("", t, count=1).lstrip("，,：:、 ")
        n = NARRATOR_LEAD.sub("", n, count=1).lstrip("，,：:、 ")
        if n == t or len(n) < 6:
            break
        t = n
    return t


META_START = re.compile(r"^\s*(?:(?:此时|这时|此刻|随后|接着)[，,]?\s*)?(?:画面|图像|图片|镜头|屏幕|影像|只见)")


def is_meta(text: str) -> bool:
    """True when a narration line talks about the picture/camera instead of the story."""
    return bool(META_START.match(text or "") or META_ANY.search(text or "") or META_NARRATOR.search(text or ""))

MIN_GAP = 8.0       # s without dialogue before the picture is described
CHUNK = 30.0        # long silent stretches are described in parts of this length
MAX_ITEMS = 90      # silent stretches per film / episode (the longest first)
BATCH = 6           # stretches per vision request
SEQ_BATCH = 4       # windows per request when a sequence is read in order
SEQ_MIN = 45.0      # a wordless run at least this long is read once more as a whole sequence
SEQ_CHUNK = 100.0   # ... in chunks of at most this many seconds (one frame per second)
MAX_GAP = 1.5       # seconds between the frames of a window, at most (the cut detector finds almost no cuts in
                    # dark montages: a 2 minute fight had one 'cut' and was looked at every 4 seconds)
PROPS = re.compile(r"螺丝刀|小刀|刀|匕首|枪|发烟筒|发焰筒|打火机|钥匙|撬棍|剪刀|针筒|注射|绳|铁棍|扳手|锤")
LIFT = 1.35         # gamma lift for the frames that are looked at (dark, one-coloured light)


def item_key(anchor: Any) -> str:
    """The id an anchor names ("V012", "[画面 V012]", "字幕 Z003", "[画面文字 Z003]") or "" when it is a quotation."""
    s = str(anchor or "").strip().strip("[]").strip()
    for word in ("画面文字", "画面", "字幕"):
        s = s.replace(word, "")
    return s.strip()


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


CLIMAX_FRAC = 0.12     # the last 12% of the story is the showdown: its wordless picture is never dropped by a cap
CLIMAX_MIN_GAP = 3.0   # ... and wordless stretches of 3 s (not 8 s) are looked at there: the kill is a few seconds long


def climax_from(start: float, cutoff: float) -> float:
    """Where the showdown zone begins (the last CLIMAX_FRAC of the story between start and cutoff)."""
    return round(cutoff - CLIMAX_FRAC * max(0.0, cutoff - start), 2)


def add_climax_gaps(gaps: list[tuple[float, float]], segments: list[dict[str, Any]], start: float, cutoff: float,
                    excluded: list[tuple[float, float]] | None) -> list[tuple[float, float]]:
    """The showdown of a creature feature / thriller is a run of short wordless beats between screams and shots (a
    snake swallowing a man is three seconds). Stretches of CLIMAX_MIN_GAP+ seconds in the last part of the story are
    added to the gaps (those that are mostly inside a gap already are not)."""
    cf = climax_from(start, cutoff)
    extra = find_gaps(segments, cf, cutoff, excluded, min_gap=CLIMAX_MIN_GAP)
    out = list(gaps)
    for e0, e1 in extra:
        inside = sum(max(0.0, min(e1, g1) - max(e0, g0)) for g0, g1 in gaps)
        if inside < 0.5 * (e1 - e0):
            out.append((e0, e1))
    return sorted(out, key=lambda g: g[0])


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


WINDOW_MIN = 5.0    # a silent stretch is described in windows that end at a cut after at least this long
WINDOW_MAX = 12.0   # ... and are never longer than this (a long single take is cut into even pieces)
MAX_FRAMES = 10     # frames per window image
MAX_WINDOWS = 220   # per film / episode; the shortest windows are dropped first
SHORT_SHOT = 3.5    # shots up to this long get two frames (the key event of an action shot is often brief)


def _split_even(a: float, b: float, limit: float) -> list[tuple[float, float]]:
    n = max(1, math.ceil((b - a) / limit - 1e-6))
    step = (b - a) / n
    return [(round(a + i * step, 2), round(a + (i + 1) * step, 2)) for i in range(n)]


def plan_windows(gaps: list[tuple[float, float]], cuts: list[float] | None) -> list[tuple[float, float]]:
    """Cuts every silent stretch into windows of WINDOW_MIN..WINDOW_MAX seconds that begin and end on shot cuts, so
    that each window can be looked at shot by shot. (A 34 s stretch described from four frames lost the one
    second in which a car ran down a detective.)"""
    marks = sorted(cuts or [])
    out: list[tuple[float, float]] = []
    for a, b in sorted(gaps):
        wins: list[tuple[float, float]] = []
        start = a
        for c in [m for m in marks if a + 0.5 < m < b - 0.5] + [b]:
            if c - start < WINDOW_MIN and c != b:
                continue
            if c == b and c - start < 2.5 and wins:
                wins[-1] = (wins[-1][0], b)  # a short remainder joins the window before it
            else:
                wins.append((start, c))
            start = c
        for s, e in wins:
            out += _split_even(s, e, WINDOW_MAX) if e - s > WINDOW_MAX * 1.3 else [(round(s, 2), round(e, 2))]
    return out


def frame_times(s: float, e: float, cuts: list[float] | None, max_frames: int = MAX_FRAMES) -> list[float]:
    """Frame times for a window: every shot gets a frame (thinned evenly when there are more shots than frames);
    spare frames go to short shots (a second frame near their end, where the sudden event usually is) and then to
    long takes. One frame per shot at the middle is not enough for a 2 s shot in which something drives into view."""
    pts = [s] + [c for c in (cuts or []) if s + 0.3 < c < e - 0.3] + [e]
    shots = [(p0, p1) for p0, p1 in zip(pts, pts[1:]) if p1 - p0 >= 0.4] or [(s, e)]
    if len(shots) > max_frames:
        step = len(shots) / max_frames
        shots = [shots[int(i * step)] for i in range(max_frames)]
    fracs: list[list[float]] = [[0.5] for _ in shots]
    spare = max_frames - len(shots)
    order = sorted(range(len(shots)), key=lambda i: (shots[i][1] - shots[i][0] > SHORT_SHOT,
                                                     -(shots[i][1] - shots[i][0]) if shots[i][1] - shots[i][0] > SHORT_SHOT
                                                     else shots[i][1] - shots[i][0]))
    for i in order:
        length = shots[i][1] - shots[i][0]
        if length <= SHORT_SHOT and spare >= 1:
            fracs[i] = [0.25, 0.9]
            spare -= 1
        elif length > 6 and spare >= 2:
            fracs[i] = [0.15, 0.5, 0.85]
            spare -= 2
    times = [round(p0 + (p1 - p0) * f, 2) for (p0, p1), fs in zip(shots, fracs) for f in fs]
    # an even grid on top of the shots: the cuts found by the detector are not all the cuts there are
    n = int((e - s) / MAX_GAP)
    grid = [round(s + (e - s) * (i + 0.5) / n, 2) for i in range(n)] if n >= 2 else []
    for g in grid:
        if all(abs(g - t) >= 0.5 for t in times):
            times.append(g)
    times.sort()
    if len(times) > max_frames:  # thin out the densest places first
        while len(times) > max_frames:
            k = min(range(1, len(times)), key=lambda i: times[i] - times[i - 1])
            del times[k]
    if len(times) < 3 and e - s >= 3.0:  # one long take: look at its beginning, middle and end
        times = [round(s + (e - s) * f, 2) for f in (0.15, 0.5, 0.85)]
    return times


async def describe(cfg: Config, writer, src: Path, gaps: list[tuple[float, float]], cast: str,
                   progress=None, cuts: list[float] | None = None, known: list[dict[str, Any]] | None = None,
                   stats: dict[str, Any] | None = None, segments: list[dict[str, Any]] | None = None,
                   sequence: bool = True, seer=None, climax_from: float | None = None, faces=None,
                   portraits: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """-> [{id, start, end, text, important}] in time order. Every silent stretch is looked at in windows, shot by
    shot (see plan_windows / frame_times).

    known: results of an earlier, interrupted run (windows with the same start / end are not asked again).
    stats is filled with {"windows": n, "failed": windows whose request kept failing, "items": the result}: a result
    with failed windows must not be cached as complete (a network drop once left the second half of an episode
    undescribed, and every later run reused that).

    The windows of a wordless sequence are read in order, a few at a time, each batch told what the dialogue said just
    before and what the earlier windows showed (with their names for the people): windows described one by one,
    each without the others, gave the same man three different names ("留胡须的男子", "绿衣男子", "同伴") and
    turned a villain being dragged into a car to be burned into a rescue.
    segments: the dialogue (for the lines before a sequence).
    seer: the video model of the run (video.Seer) or None (the old, still-frame way): with it, the long sequences are
    read as video and the "sudden" windows get a second look at the clip.
    faces: the face clusters of the file (faces.Faces) or None: every window is told which faces are on which of its frames
    ("F03=姜在熙（第1、3帧）"), a face without a name is written "〔F07:黑衣男子〕" (resolved after the storyline), and the
    portraits of the named people of a batch are shown with it.
    portraits: [(name, data url)] of the main cast (castphotos.py), shown with every batch when there are no face clusters."""
    from .media import strip_jpeg
    from .faces import RULE as FACE_RULE

    # The caps drop the shortest stretches first. Nothing from the showdown (climax_from..end) is dropped: a 10 s wordless
    # stretch in the last fight was cut by the cap, and with it the one shot in which the snake swallows the man.
    def late(x: tuple[float, float]) -> bool:
        return climax_from is not None and x[1] > climax_from

    keep_gaps = [g for g in gaps if late(g)]
    rest_gaps = sorted((g for g in gaps if not late(g)), key=lambda g: g[0] - g[1])[:max(0, MAX_ITEMS - len(keep_gaps))]
    picked = sorted(keep_gaps + rest_gaps)
    windows = plan_windows(picked, cuts)
    if len(windows) > MAX_WINDOWS:
        keep_wins = [w for w in windows if late(w)]
        rest_wins = sorted((w for w in windows if not late(w)), key=lambda w: w[0] - w[1])[:max(0, MAX_WINDOWS - len(keep_wins))]
        windows = sorted(keep_wins + rest_wins)
    have = {(round(float(v["start"]), 1), round(float(v["end"]), 1)): v for v in (known or [])}
    items = []
    no_image: set[str] = set()
    done_before: list[dict[str, Any]] = []
    for k, (a, b) in enumerate(windows):
        old = have.get((round(a, 1), round(b, 1)))
        if old is not None:
            done_before.append(dict(old, id=f"V{k + 1:03d}"))
            continue
        times = frame_times(a, b, cuts)
        img = await strip_jpeg(cfg, src, times, 256, lift=LIFT)
        if img:
            items.append({"id": f"V{k + 1:03d}", "start": a, "end": b, "image": img,
                          "marks": [round(t - a, 1) for t in times]})
        else:
            no_image.add(f"V{k + 1:03d}")  # counted as failed below: a window must never go missing silently
    out: list[dict[str, Any]] = list(done_before)
    sem = asyncio.Semaphore(tuning.number(cfg, "gaps_concurrency", 6))
    done = 0
    failed_ids: set[str] = set(no_image)

    def refs_for(batch: list[dict[str, Any]]) -> list[tuple[str, str]]:
        if faces is not None:
            return faces.portraits_for([(it["start"], it["end"]) for it in batch])
        return list(portraits or [])

    def context_for(batch: list[dict[str, Any]]) -> str:
        t0 = batch[0]["start"]
        parts = []
        lines = [s for s in (segments or []) if t0 - 120 < s["end"] <= t0 + 0.5][-4:]
        if lines:
            parts.append("这一批之前最后说的台词（交代了处境，可以据此理解画面）：\n"
                         + "\n".join(f"- {s['text'].strip()}" for s in lines))
        prior = sorted((v for v in out if t0 - 45 < v["end"] <= t0 + 0.5), key=lambda v: v["start"])[-4:]
        if prior:
            parts.append("紧接在这之前的几段（已经看过，沿用其中对同一个人的称呼）：\n"
                         + "\n".join(f"- {v['text']}" for v in prior))
        return "\n".join(parts) + ("\n" if parts else "")

    async def ask(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        nonlocal done
        content: list[dict[str, Any]] = [{"type": "text", "text": context_for(batch) + (
            "下面是一部影片里几段**没有台词**的段落。每段一张图，从左到右是按时间先后抽的若干帧，每段下面写了每一帧距这段开头的秒数。"
            "每个镜头至少抽了一帧；很短的镜头抽了两帧，因为短镜头里常有一闪而过的关键事件。"
            "解说编剧只拿到了台词，看不到这些画面，所以请你替他看：\n"
            "先逐帧对比：相邻两帧里谁出现了、谁不见了、车辆或人物是不是突然冲进画面、有没有人倒下或被击中、物件有没有换手，"
            "这些变化就是剧情事件。同一段里出现几个持枪者、几辆车、几个差不多的人时，分别写清各是谁（按人物表认人，认不出就写外貌），"
            "不要把不同的人合并成一个人。\n"
            "text：用 20~90 字按先后顺序写这一段发生的事（两三件连着发生的事也要都写）——主语是人物（认不出就写外貌，如“黑衣男子”），"
            "谓语是他做了什么、发生了什么动作或意外（打斗、枪击、车辆撞击、受伤倒地、潜入搜寻、拿走物件、相遇逃跑、表情变化），"
            "再带上在哪、关键物件、字条或屏幕上的文字。特别留意手里的小物件（刀、螺丝刀、枪、钥匙、手机、打火机）："
            "谁在什么时候拿出来、拿在哪只手、之后用在谁身上；被压制、被掐住的人慢慢摸索或伸手去够东西，往往就是反击的开始。"
            "看清致命或致伤动作的真实原因和谁对谁做的，写出动作真相，绝不臆测；"
            "帧里没拍到的过程不要编，只写能确定的结果：一个人站在车辆冲过的位置、车过之后他不见了，就是被撞倒或撞飞了，"
            "写“被越野车撞倒”；只是看不清时写他“在原地消失，一辆黑色越野车冲过”。"
            "像在给没看片的人讲剧情梗概：直接写“某人做了某事”，"
            "**不要**用“画面中/图像里/镜头/此时/出现了/可以看到/只见”这类描述图片的口吻（写“黑衣男子推开仓库门，发现地上有血迹”，"
            "不写“此时画面中出现一名男子和一扇门”）。只写看得到的，不猜测动机。\n"
            "不要下没有依据的结论：人物之间的关系和意图（同伴、朋友、敌人、营救、保护、报复）没有被台词或前文明确交代时不要写，"
            "只写动作本身——谁抱着谁、谁把谁往哪里拖、谁拿着什么、谁倒在哪里；前文已经交代清楚的关系可以沿用"
            "（前文说她被绑走、被关进后备箱，那么车里的人就是绑她的人）。拖拽、追赶的方向要看相邻帧里位置的变化，"
            "往里还是往外、追还是逃，看不清就写“拖动”。\n"
            "同一个人在前后段里用同一个称呼（外貌一致就是同一个人，光线变了衣服颜色会变）；新出现的人才起新称呼，"
            "前文已经出现过的人要认出来。夹在动作戏里、光线和地点明显不同的短镜头多半是闪回或幻觉，写成“闪回：……”，"
            "不要当成现在发生的事。\n"
            "认不出名字的人，看得出身份就写身份（保镖、警察、医生、秘书），看不出才写外貌。\n"
            + (FACE_RULE + "\n" if faces is not None else "")
            + ("附的“参考照”是人物的样子，用来认人（参考照不是段落）。\n" if refs_for(batch) else "")
            + "important：这段画面是否交代了推动剧情的事（行动、发现、冲突、生死、关系变化、反转、关键物件）——"
            "是 true；只是空镜、风景、转场、走路、片头片尾字幕是 false。\n"
            "sudden：这段里有没有一闪而过的突发事件（撞击、枪响、爆炸、有人闯入、有人突然倒下或消失）——有 true，没有 false。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + '只输出 JSON：{"items": [{"id": "V001", "text": "…", "important": true, "sudden": false}]}')}]
        for name, url in refs_for(batch):
            content.append({"type": "text", "text": f"参考照：{name}"})
            content.append({"type": "image_url", "image_url": {"url": url}})
        for it in batch:
            marks = "、".join(f"{m:g}" for m in it.get("marks", []))
            seen = faces.note(it["start"], it["end"], [it["start"] + m for m in it.get("marks", [])]) if faces is not None else ""
            content.append({"type": "text", "text": f"段落 {it['id']}（{it['end'] - it['start']:.0f} 秒；各帧距段首 {marks} 秒）"
                                                    + (f"｜{seen}" if seen else "")})
            content.append({"type": "image_url", "image_url": {"url": it["image"]}})
        data = None
        failed_batch = True
        for attempt in range(3):  # a network blip must not leave a hole in the film
            async with sem:
                try:
                    data = await writer.ask_json("你是细心的影视审片员，替看不到画面的编剧描述画面。只输出 JSON。", content,
                                                 vision=True)
                    failed_batch = False
                    break
                except Exception as e:  # noqa: BLE001
                    log.warning("visual gaps batch %s failed (try %d/3): %s", batch[0]["id"], attempt + 1, e)
            await asyncio.sleep(5 * (attempt + 1) ** 2)
        if failed_batch:
            failed_ids.update(it["id"] for it in batch)
        done += len(batch)
        if progress:
            progress(done / max(1, len(items)), len(items))
        got = {str(x.get("id")): x for x in (data.get("items") if isinstance(data, dict) else data) or []
               if isinstance(x, dict)}
        res = []
        for it in batch:
            r = got.get(it["id"])
            text = plain(str((r or {}).get("text") or ""))
            if text:
                sudden = bool((r or {}).get("sudden"))
                res.append({"id": it["id"], "start": it["start"], "end": it["end"], "text": text[:160],
                            "important": bool((r or {}).get("important")) or sudden, "sudden": sudden})
        return res

    # runs of windows that follow each other are read in order; different runs at the same time
    items.sort(key=lambda it: it["start"])
    runs: list[list[dict[str, Any]]] = []
    for it in items:
        if runs and it["start"] - runs[-1][-1]["end"] <= 3.0:
            runs[-1].append(it)
        else:
            runs.append([it])

    async def read_run(run: list[dict[str, Any]]) -> None:
        for i in range(0, len(run), SEQ_BATCH):
            out.extend(await ask(run[i:i + SEQ_BATCH]))

    await asyncio.gather(*(read_run(r) for r in runs))
    out.sort(key=lambda v: v["start"])
    if sequence:
        await read_sequences(cfg, writer, src, out, segments or [], cast, progress=None, stats=stats, seer=seer, faces=faces)
        out.sort(key=lambda v: v["start"])
    if seer is not None and seer.usable:
        looked = await second_look(seer, writer, out, segments or [], cast, faces=faces)
        if stats is not None:
            stats["second_look"] = looked
    if stats is not None:
        stats.update({"windows": len(windows), "failed": len(failed_ids), "reused": len(done_before), "items": out})
    return out


SECOND_LOOK_MAX = 40   # "sudden" windows outside the long sequences that get a second look at the clip
# A long wordless run is often a drive or a walk, which the stills describe well enough; the video model is for the
# chunks where something happens (it takes 20-60 s a chunk, and a text that was fine should not be rewritten).
ACTION = re.compile("死亡|死去|已死|吊死|吊起|上吊|悬吊|悬挂|绳|勒|掐|踢|蹬|踹|撞|枪|血|拖|拽|刺|砍|摔|坠|爬行|追|逃|扑|挣扎|燃|烧|爆|闯入|尖叫|搏斗|打斗|扭打|殴打|倒下|倒地|昏迷|窒息|悬空")


def has_action(chunk: list[dict[str, Any]]) -> bool:
    """A chunk of windows is worth the video model when one of its windows is a sudden event or its descriptions tell of
    violence, a chase, a fall, blood."""
    return any(v.get("sudden") for v in chunk) or bool(ACTION.search(" ".join(str(v.get("text", "")) for v in chunk)))


def with_faces(cast: str, faces, a: float, b: float) -> str:
    """The cast text of a request about a's..b's picture, with what the face clusters say about it (faces.py)."""
    if faces is None:
        return cast
    from .faces import RULE

    note = faces.note(a, b)
    return "\n".join(x for x in (cast, RULE, note) if x)


async def second_look(seer, writer, out: list[dict[str, Any]], segments: list[dict[str, Any]], cast: str = "",
                      faces=None) -> int:
    """The windows marked "sudden" (a collision, someone bursting in or falling) that no long sequence covers: the clip is
    watched once more by the video model and its description merged with the one written from the stills (a transient
    detail - a pair of feet in a car window - is what a few stills miss). A failure leaves the window as it was.
    Returns how many windows were rewritten."""
    targets = [v for v in out if v.get("sudden") and not v.get("seq")][:SECOND_LOOK_MAX]
    if not targets:
        return 0

    async def one(v: dict[str, Any]):
        a, b = float(v["start"]), float(v["end"])
        s0 = max(0.0, a - 1.0)
        lines = [s for s in segments if a - 120 < s["end"] <= a + 0.5][-3:]
        before = "\n".join(f"- {s['text'].strip()}" for s in lines)
        try:
            text = await seer.run("sudden", s0, min(b + 1.0 - s0, 40.0),
                                  lambda url: writer.look_video(url, a, b, before, with_faces(cast, faces, a, b)))
        except Exception:  # noqa: BLE001 - the still-frame description stays
            seer.fell_back("sudden")
            return None
        return (v, text) if text else None

    got = [r for r in await asyncio.gather(*(one(v) for v in targets)) if r]
    if not got:
        return 0
    try:
        merged = await writer.merge_visual_views([{"id": v["id"], "a": v["text"], "b": text} for v, text in got])
    except Exception as e:  # noqa: BLE001
        log.warning("merging the two descriptions failed: %s", e)
        merged = {}
    n = 0
    for v, _text in got:
        m = plain(merged.get(v["id"], ""))
        if m:
            v["text"], v["video"] = m[:160], True
            n += 1
    return n


async def read_sequences(cfg: Config, writer, src: Path, out: list[dict[str, Any]], segments: list[dict[str, Any]],
                         cast: str = "", progress=None, stats: dict[str, Any] | None = None, seer=None,
                         faces=None) -> int:
    """Second reading of every long wordless run, as a whole: one frame per second of up to SEQ_CHUNK seconds at once,
    with the dialogue before it and the synopsis of the chunk before. Rewrites the windows' texts in place so that they
    agree with the sequence (see Writer.read_sequence). Returns how many windows were rewritten."""
    from .media import grid_jpeg

    out.sort(key=lambda v: v["start"])
    runs: list[list[dict[str, Any]]] = []
    for v in out:
        if runs and v["start"] - runs[-1][-1]["end"] <= 3.0:
            runs[-1].append(v)
        else:
            runs.append([v])
    jobs: list[list[list[dict[str, Any]]]] = []
    for run in runs:
        if run[-1]["end"] - run[0]["start"] < SEQ_MIN:
            continue
        chunks: list[list[dict[str, Any]]] = [[]]
        for v in run:
            if chunks[-1] and v["end"] - chunks[-1][0]["start"] > SEQ_CHUNK:
                chunks.append([])
            chunks[-1].append(v)
        jobs.append(chunks)
    changed = 0
    synopses: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(2)

    async def read_run(chunks: list[list[dict[str, Any]]]) -> None:
        nonlocal changed
        earlier = ""
        for ch in chunks:
            a, b = ch[0]["start"], ch[-1]["end"]
            lines = [s for s in segments if a - 120 < s["end"] <= a + 0.5][-4:]
            before = "\n".join(f"- {s['text'].strip()}" for s in lines)
            # objects that came into the story earlier (a screwdriver taken from a first-aid kit is what the heroine later
            # feels for on the ground; without it the model called it "a stone")
            seen = [v for v in out if a - 900 < v["end"] <= a + 0.5 and PROPS.search(v["text"])][-6:]
            props = "\n".join(f"- {v['start']:.0f} 秒：{v['text']}" for v in seen)
            ccast = with_faces(cast, faces, a, b)
            res = None
            if seer is not None and seer.usable and has_action(ch):  # the whole chunk as one continuous clip
                try:
                    res = await seer.run("sequence", a, b - a,
                                         lambda url: writer.read_sequence_video(ch, url, before, earlier, ccast, props))
                    if not res["windows"]:
                        raise ValueError("视频模型没有给出任何窗口")
                except Exception:  # noqa: BLE001 - read from stills below, as without the video model
                    seer.fell_back("sequence")
                    res = None
                else:
                    for w in res["windows"]:
                        w["video"] = True
            if res is None:
                sheets = []
                t = a
                while t < b - 0.5 and len(sheets) < 6:
                    dur = min(30.0, b - t)
                    img = await grid_jpeg(cfg, src, t, dur, lift=LIFT)
                    if img:
                        sheets.append({"start": t, "end": t + dur, "image": img})
                    t += dur
                if not sheets:
                    continue
                async with sem:
                    try:
                        res = await writer.read_sequence(ch, sheets, before, earlier, ccast, props)
                    except Exception as e:  # noqa: BLE001 - the windows keep their own descriptions
                        log.warning("sequence %s-%s failed: %s", f"{a:.0f}", f"{b:.0f}", e)
                        continue
            by = {w["id"]: w for w in ch}
            for w in res["windows"]:
                v = by.get(str(w.get("id")))
                text = plain(str(w.get("text") or ""))
                if v is not None and text:
                    v["text"] = text[:160]
                    v["important"] = bool(w.get("important", v["important"])) or bool(w.get("sudden"))
                    v["sudden"] = bool(w.get("sudden", v.get("sudden")))
                    v["seq"] = True
                    if w.get("video"):
                        v["video"] = True
                    changed += 1
            if res["synopsis"]:
                earlier = res["synopsis"]
                synopses.append({"start": a, "end": b, "text": res["synopsis"]})

    await asyncio.gather(*(read_run(c) for c in jobs))
    if stats is not None:
        stats["sequences"] = sorted(synopses, key=lambda s: s["start"])
        stats["sequence_windows"] = changed
    return changed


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
