"""智能粗剪 for talking-head footage (口播、讲解、采访) on the open timeline:

    silence   cut pauses longer than min_silence (ffmpeg silencedetect)
    retakes   speech recognition, then drop earlier takes of a repeated sentence and false
              starts ("我们今天…我们今天来讲") - the last take is kept
    script    keep only what matches the user's script (文稿), the last take of each line

All modes can also cut filler words (嗯 / 呃 / 额) and always cut long pauses. Every cut is
made on all tracks at once (timeline.remove_ranges, ripple, one undo step), so video, audio
and overlays stay in sync. dry_run only reports and marks the ranges.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import time
from difflib import SequenceMatcher
from typing import Any

from .ai import asr
from .ai.audio import find_ffmpeg
from .config import Config, work_dir
from .subtitles import split_sentences
from .tasks import TaskContext

MARKER_PREFIX = "AI粗剪"
FILLERS = {"嗯", "呃", "额", "啊", "唔", "嗯嗯", "呃呃", "um", "uh", "erm", "hmm"}
MIN_CUT = 0.25     # s; shorter cuts are not worth a jump
KEEP_GAP = 0.35    # s; pauses this short between kept speech stay
_PUNCT = re.compile(r"[\W_]+")  # every kind of punctuation and space (Whisper also writes ﹔ ﹐ etc.)

Range = tuple[float, float]


def norm(text: str) -> str:
    return _PUNCT.sub("", (text or "").lower())


def similarity(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def coverage(part: str, whole: str) -> float:
    """How much of 'part' appears (in order) in 'whole', 0..1."""
    a, b = norm(part), norm(whole)
    if not a or not b:
        return 0.0
    m = sum(x.size for x in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return m / len(a)


def merge(ranges: list[Range], min_len: float = 0.0, join_gap: float = 0.0) -> list[Range]:
    out: list[list[float]] = []
    for a, b in sorted(r for r in ranges if r[1] > r[0]):
        if out and a <= out[-1][1] + join_gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(round(a, 3), round(b, 3)) for a, b in out if b - a >= min_len]


def complement(keep: list[Range], duration: float) -> list[Range]:
    out, t = [], 0.0
    for a, b in merge(keep):
        if a > t:
            out.append((t, a))
        t = max(t, b)
    if t < duration:
        out.append((t, duration))
    return out


# --- silence ----------------------------------------------------------------------

def parse_silences(log: str) -> list[Range]:
    out, start = [], None
    for line in log.splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end:\s*([\d.]+)", line)
        if m and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    return out, start  # type: ignore[return-value]


def silence_cuts(silences: list[Range], duration: float, *, min_silence: float, pad: float,
                 open_start: float | None = None) -> list[Range]:
    """Pauses longer than min_silence, keeping 'pad' of quiet next to the speech; leading and
    trailing silence go entirely (bar the pad)."""
    s = list(silences)
    if open_start is not None:  # silence that runs to the end of the file
        s.append((open_start, duration))
    cuts = []
    for a, b in s:
        if b - a < min_silence:
            continue
        lo = 0.0 if a <= 0.05 else a + pad
        hi = duration if b >= duration - 0.05 else b - pad
        if hi - lo >= MIN_CUT:
            cuts.append((lo, hi))
    return merge(cuts, MIN_CUT)


# --- speech -----------------------------------------------------------------------

def speech_spans(seg: dict[str, Any]) -> Range:
    """Segment start/end, tightened to its words when Whisper gave word times."""
    words = [w for w in seg.get("words") or [] if norm(w.get("w", ""))]
    if words:
        return float(words[0]["s"]), float(words[-1]["e"])
    return float(seg["start"]), float(seg["end"])


def drop_retakes(segments: list[dict[str, Any]], window: int = 3, window_sec: float = 25.0,
                 same: float = 0.6) -> tuple[list[int], list[tuple[int, int, str]]]:
    """Indexes to keep, and (dropped, replaced_by, why) for earlier takes / false starts."""
    drop: dict[int, tuple[int, str]] = {}
    for i, seg in enumerate(segments):
        a = norm(seg["text"])
        if not a:
            continue
        for j in range(i + 1, min(len(segments), i + 1 + window)):
            nxt = segments[j]
            if float(nxt["start"]) - float(seg["end"]) > window_sec:
                break
            b = norm(nxt["text"])
            if not b:
                continue
            if similarity(a, b) >= same:
                drop[i] = (j, "重说")
                break
            # false start: this one is (nearly) the beginning of a later one
            if len(a) >= 2 and len(a) < len(b) and b.startswith(a[: max(2, len(a) - 1)]) and \
                    coverage(a, b[: len(a) + 2]) >= 0.8:
                drop[i] = (j, "说了一半")
                break
    keep = [i for i in range(len(segments)) if i not in drop and norm(segments[i]["text"])]
    return keep, [(i, j, why) for i, (j, why) in sorted(drop.items())]


def match_script(segments: list[dict[str, Any]], script: str, min_cov: float = 0.55
                 ) -> tuple[list[int], list[int], list[str]]:
    """(kept segment indexes, unmatched segment indexes, script lines never said).
    Each segment goes to the script line it covers best; of several runs of segments for the
    same line, the last run (the last take) is kept."""
    lines = [s for s in split_sentences(script) if norm(s)]
    if not lines:
        raise ValueError("文稿是空的")
    owner: list[int] = []
    for seg in segments:
        best, k = 0.0, -1
        for n, line in enumerate(lines):
            c = coverage(seg["text"], line)
            if c > best:
                best, k = c, n
        owner.append(k if best >= min_cov and len(norm(seg["text"])) >= 2 else -1)
    runs: list[tuple[int, list[int]]] = []  # (line, segment indexes)
    for i, k in enumerate(owner):
        if k < 0:
            continue
        if runs and runs[-1][0] == k and runs[-1][1][-1] == i - 1:
            runs[-1][1].append(i)
        else:
            runs.append((k, [i]))
    last: dict[int, list[int]] = {}
    for k, idx in runs:
        last[k] = idx
    keep = sorted(i for idx in last.values() for i in idx)
    # a false start inside the last take ("首先…首先要准备") still goes
    sub_keep, _ = drop_retakes([segments[i] for i in keep])
    keep = [keep[j] for j in sub_keep]
    unmatched = [i for i, k in enumerate(owner) if k < 0 and norm(segments[i]["text"])]
    missing = [lines[k] for k in range(len(lines)) if k not in last]
    return keep, unmatched, missing


def filler_cuts(segments: list[dict[str, Any]], keep: set[int] | None = None) -> list[Range]:
    out = []
    for i, seg in enumerate(segments):
        if keep is not None and i not in keep:
            continue
        for w in seg.get("words") or []:
            if norm(w.get("w", "")) in FILLERS and float(w["e"]) - float(w["s"]) >= 0.12:
                out.append((float(w["s"]), float(w["e"])))
    return out


def speech_cuts(segments: list[dict[str, Any]], keep: list[int], duration: float, pad: float) -> list[Range]:
    """Everything outside the kept speech (with 'pad' around it); short gaps stay."""
    spans = []
    for i in keep:
        a, b = speech_spans(segments[i])
        spans.append((max(0.0, a - pad), min(duration, b + pad)))
    spans = merge(spans, join_gap=KEEP_GAP)
    return merge(complement(spans, duration), MIN_CUT)


# --- pipeline -----------------------------------------------------------------------

def _hms(sec: float) -> str:
    s = int(sec)
    return f"{s // 60}:{s % 60:02d}"


async def _silences(cfg: Config, wav, threshold_db: float, min_len: float) -> tuple[list[Range], float | None]:
    exe, env = find_ffmpeg(cfg)
    proc = await asyncio.create_subprocess_exec(
        exe, "-hide_banner", "-nostats", "-i", str(wav), "-af",
        f"silencedetect=n={threshold_db:g}dB:d={min_len:g}", "-f", "null", "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _, err = await proc.communicate()
    return parse_silences(err.decode("utf-8", "replace"))


async def rough_cut(ctx: TaskContext, cfg: Config, sc, *, mode: str = "silence", script: str = "",
                    min_silence: float = 0.6, threshold_db: float = -35.0, pad: float = 0.12,
                    fillers: bool = True, speech_tracks: list[int] | None = None,
                    language: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    from .pipelines import _require_timeline, wait_export

    if mode not in ("silence", "retakes", "script"):
        raise ValueError("mode 只能是 silence / retakes / script")
    if mode == "script" and not norm(script):
        raise ValueError("按文稿粗剪需要文稿（script）")
    state = await _require_timeline(sc)
    duration = float(state["duration"]["sec"])
    subs = (await sc.call("subtitles.list")).get("tracks", [])
    t0 = time.time()
    work = work_dir(cfg) / f"roughcut-{time.strftime('%Y%m%d-%H%M%S')}"
    work.mkdir(parents=True, exist_ok=True)
    wav = work / "audio.wav"
    params: dict[str, Any] = {"path": str(wav), "kind": "audio", "ar": 16000, "ac": 1}
    if speech_tracks:
        params["tracks"] = speech_tracks
    ctx.progress(0, "导出时间线音频…")
    job = await sc.call("export.start", params)
    await wait_export(ctx, sc, job["job"], 0, 15, "导出时间线音频")

    ctx.progress(16, "找停顿…")
    silences, open_start = await _silences(cfg, wav, threshold_db, min(min_silence, 0.3))
    cuts = silence_cuts(silences, duration, min_silence=min_silence, pad=pad, open_start=open_start)
    notes: list[str] = []
    detail: dict[str, Any] = {"pauses": len(cuts)}
    if mode != "silence" or fillers:
        def on_progress(p: float, msg: str) -> None:
            ctx.progress(-1 if p < 0 else 20 + 0.6 * p, msg)

        lang = language or cfg.get("asr", "language")
        if (cfg.get("asr", "engine") or "local") == "local":
            result = await asr.transcribe_local(cfg, wav, lang, on_progress, word_timestamps=True, vad_filter=False)
        else:
            result = await asr.transcribe(cfg, wav, None, lang, on_progress)
            if fillers:
                notes.append("语音识别用的是 API，没有逐字时间，没去口头禅")
        segs = [s for s in result.get("segments", []) if norm(s.get("text", ""))]
        if mode != "silence" and not segs:
            raise RuntimeError("没有识别到语音（语言设置不对，或选的轨道里没有人声）")
        keep = list(range(len(segs)))
        if mode == "retakes":
            keep, dropped = drop_retakes(segs)
            detail["retakes"] = [{"text": segs[i]["text"].strip(), "why": why, "at": round(float(segs[i]["start"]), 1)}
                                 for i, _j, why in dropped]
        elif mode == "script":
            keep, unmatched, missing = match_script(segs, script)
            detail["unmatched"] = [segs[i]["text"].strip() for i in unmatched]
            detail["missing"] = missing
            detail["dropped_takes"] = len(segs) - len(keep) - len(unmatched)
        if mode != "silence":
            cuts += speech_cuts(segs, keep, duration, pad)
        if fillers:
            fc = filler_cuts(segs, set(keep))
            detail["fillers"] = len(fc)
            cuts += fc
    cuts = merge(cuts, MIN_CUT, join_gap=0.05)
    removed = sum(b - a for a, b in cuts)
    if removed >= duration - 0.5:
        raise RuntimeError("按这个设置会把整段都剪掉：检查文稿、静音阈值或选的轨道")

    if not cuts:
        summary = "没有需要剪掉的部分。"
    elif dry_run:
        await sc.call("markers.remove", prefix=MARKER_PREFIX)
        await sc.call("markers.add", label="AI 粗剪：预览", markers=[
            {"start_sec": a, "end_sec": b, "text": f"{MARKER_PREFIX}·剪掉 {b - a:.1f}s", "color": "#e53935"}
            for a, b in cuts[:500]])
        summary = (f"预览：会剪掉 {len(cuts)} 段，共 {removed:.1f} 秒（{_hms(duration)} → {_hms(duration - removed)}）。"
                   f"已在时间线上用红色标记（“{MARKER_PREFIX}”开头），确认后再运行一次（不勾“只预览”）。")
    else:
        await sc.call("markers.remove", prefix=MARKER_PREFIX)
        res = await sc.call("timeline.remove_ranges", label="AI 粗剪",
                            ranges=[{"start_sec": a, "end_sec": b} for a, b in cuts])
        summary = (f"粗剪完成：剪掉 {len(cuts)} 段，共 {removed:.1f} 秒，"
                   f"{_hms(duration)} → {_hms(float(res['duration']['sec']))}（可 Ctrl+Z 一步撤销）。")
    lines = [summary]
    if detail.get("pauses"):
        lines.append(f"停顿：{detail['pauses']} 处超过 {min_silence:g} 秒。")
    if detail.get("fillers"):
        lines.append(f"口头禅（嗯 / 呃）：{detail['fillers']} 处。")
    if detail.get("retakes"):
        lines.append(f"重说 / 说了一半：去掉 {len(detail['retakes'])} 处，保留最后一遍：")
        lines += [f"  {_hms(r['at'])} {r['text'][:30]}（{r['why']}）" for r in detail["retakes"][:8]]
    if mode == "script":
        lines.append(f"按文稿：去掉 {detail.get('dropped_takes', 0)} 段重复的说法，"
                     f"{len(detail.get('unmatched', []))} 段文稿里没有的话。")
        if detail.get("missing"):
            lines.append("文稿里这些句子没找到对应的录音：" + "；".join(m[:20] for m in detail["missing"][:5]))
    if subs and cuts and not dry_run:
        lines.append("注意：已有的字幕轨不会跟着移动，建议剪完后重新生成字幕。")
    lines += notes
    lines.append(f"用时 {time.time() - t0:.0f} 秒。")
    return {"summary": "\n".join(lines), "cuts": [[a, b] for a, b in cuts], "removed_sec": round(removed, 2),
            "duration_before": duration, "dry_run": dry_run, **detail}
