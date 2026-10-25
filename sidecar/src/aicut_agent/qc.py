"""成片质检: render the timeline (or take a finished file) and measure it.

One ffmpeg pass: EBU R128 loudness (integrated, range, true peak, and the 400 ms momentary
curve to find sudden jumps), silence, black frames and frozen video. Problems are listed with
times and, when the timeline itself was rendered, put on the timeline as markers ("AI质检").
Optionally fixes the overall loudness with an undoable Gain filter on every audio track.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from .ai.audio import find_ffmpeg
from .client import ShotcutClient
from .config import Config, work_dir
from .tasks import TaskContext

MARKER_PREFIX = "AI质检"
TARGETS = {"web": (-14.0, "网络平台（抖音/B站/YouTube 约 -14 LUFS）"),
           "broadcast": (-23.0, "广播电视（-23 LUFS）")}


def parse_ffmpeg_log(log: str) -> dict[str, Any]:
    """Pulls ebur128 / silencedetect / blackdetect / freezedetect results out of ffmpeg's log."""
    out: dict[str, Any] = {"momentary": [], "silence": [], "black": [], "freeze": []}
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""
    m = re.search(r"I:\s*(-?[\d.]+|-inf)\s*LUFS", summary)
    out["integrated"] = float(m.group(1)) if m and m.group(1) != "-inf" else None
    m = re.search(r"LRA:\s*(-?[\d.]+)\s*LU", summary)
    out["lra"] = float(m.group(1)) if m else None
    m = re.search(r"True peak:\s*Peak:\s*(-?[\d.]+|-inf)", summary, re.S)
    out["true_peak"] = float(m.group(1)) if m and m.group(1) != "-inf" else None
    for t, mom in re.findall(r"t:\s*([\d.]+)\s+TARGET:.*?M:\s*(-?[\d.]+|-inf)", log):
        if mom != "-inf":
            out["momentary"].append((float(t), float(mom)))
    start = None
    for line in log.splitlines():
        if "silence_start:" in line:
            start = float(line.rsplit("silence_start:", 1)[1].split()[0])
        elif "silence_end:" in line and start is not None:
            end = float(line.split("silence_end:", 1)[1].split()[0])
            out["silence"].append((start, end))
            start = None
        elif "black_start:" in line:
            b = re.search(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)", line)
            if b:
                out["black"].append((float(b.group(1)), float(b.group(2))))
    fs = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", log)]
    fe = [float(x) for x in re.findall(r"freeze_end:\s*([\d.]+)", log)]
    out["freeze"] = list(zip(fs, fe + [None] * (len(fs) - len(fe))))
    return out


def loudness_jumps(momentary: list[tuple[float, float]], integrated: float | None,
                   above: float = 9.0, min_sec: float = 0.8) -> list[tuple[float, float, float]]:
    """Stretches where the momentary loudness is `above` LU over the programme loudness
    (sudden loud bits: a shout in the original audio, a BGM drop). (start, end, peak M)."""
    if integrated is None:
        return []
    runs, cur = [], None
    for t, m in momentary:
        if m >= integrated + above:
            cur = [t, t, m] if cur is None else [cur[0], t, max(cur[2], m)]
        elif cur:
            if cur[1] - cur[0] >= min_sec:
                runs.append(tuple(cur))
            cur = None
    if cur and cur[1] - cur[0] >= min_sec:
        runs.append(tuple(cur))
    return [(round(a, 1), round(b, 1), round(m, 1)) for a, b, m in runs]


def assess(stats: dict[str, Any], duration: float, target: float, kind: str = "video") -> list[dict[str, Any]]:
    """Issues as {level: error|warn|info, what, start?, end?, fix?}."""
    issues: list[dict[str, Any]] = []
    i, tp = stats.get("integrated"), stats.get("true_peak")
    if i is None:
        issues.append({"level": "error", "what": "整片没有声音"})
    else:
        delta = target - i
        if abs(delta) > 2:
            issues.append({"level": "warn", "what": f"整体响度 {i:.1f} LUFS，比目标 {target:g} LUFS "
                                                     f"{'低' if delta > 0 else '高'} {abs(delta):.1f} dB",
                           "fix": "gain"})
    if tp is not None and tp > -1.0:
        issues.append({"level": "error" if tp > 0 else "warn",
                       "what": f"真峰值 {tp:.1f} dBTP，{'已经削波（破音）' if tp > 0 else '接近削波'}，建议不超过 -1 dBTP"})
    for a, b, m in loudness_jumps(stats.get("momentary", []), i):
        issues.append({"level": "warn", "what": f"突然变响（瞬时 {m:.0f} LUFS，比整体高 {m - i:.0f} LU）",
                       "start": a, "end": b})
    for a, b in stats.get("silence", []):
        if b - a >= 2.0:
            edge = a < 0.5 or b > duration - 0.5
            issues.append({"level": "info" if edge else "warn",
                           "what": f"{b - a:.1f} 秒没有声音" + ("（片头/片尾）" if edge else ""), "start": a, "end": b})
    for a, b in stats.get("black", []):
        edge = a < 0.3 or b > duration - 0.3
        issues.append({"level": "info" if edge else "warn",
                       "what": f"{b - a:.1f} 秒黑屏" + ("（片头/片尾的淡入淡出）" if edge else ""), "start": a, "end": b})
    if kind == "video":
        for a, b in stats.get("freeze", []):
            b = duration if b is None else b
            if b - a >= 8.0:
                issues.append({"level": "info", "what": f"画面 {b - a:.0f} 秒没有变化（静止画面）", "start": a, "end": b})
    return issues


async def analyze_file(cfg: Config, path: Path, freeze: bool = True) -> dict[str, Any]:
    from .commentary.media import probe

    meta = await probe(cfg, path)
    kinds = ({"audio"} if meta["has_audio"] else set()) | ({"video"} if meta["width"] else set())
    if not kinds:
        raise RuntimeError(f"{path} 里没有音视频")
    exe, env = find_ffmpeg(cfg)
    graph, maps = [], []
    if "audio" in kinds:
        graph.append("[0:a:0]ebur128=peak=true:framelog=verbose,silencedetect=n=-50dB:d=1.5[a]")
        maps += ["-map", "[a]"]
    if "video" in kinds:
        vf = "blackdetect=d=0.5:pix_th=0.10" + (",freezedetect=n=-60dB:d=5" if freeze else "")
        graph.append(f"[0:v:0]{vf}[v]")
        maps += ["-map", "[v]"]
    args = [exe, "-hide_banner", "-nostats", "-i", str(path), "-filter_complex", ";".join(graph),
            *maps, "-f", "null", "-"]
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env,
                                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    log = err.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise RuntimeError(f"质检分析失败：{log.strip()[-400:]}")
    stats = parse_ffmpeg_log(log)
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", log)
    stats["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    return stats


def _fmt(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


async def check_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, path: str | None = None,
                      target: str = "web", fix: bool = False, markers: bool = True) -> dict[str, Any]:
    t0 = time.time()
    goal, goal_name = TARGETS.get(target, TARGETS["web"])
    rendered = path is None
    if rendered:
        from .pipelines import _require_timeline, wait_export

        await _require_timeline(sc)
        out = work_dir(cfg) / f"qc-{time.strftime('%Y%m%d-%H%M%S')}.mp4"
        ctx.progress(0, "渲染时间线（质检用）…")
        job = await sc.call("export.start", {"path": str(out), "kind": "video", "crf": 28, "preset": "veryfast"})
        await wait_export(ctx, sc, job["job"], 0, 70, "渲染")
        file = out
    else:
        file = Path(path)
        if not file.exists():
            raise FileNotFoundError(f"找不到文件：{path}")
    ctx.progress(72, "测量响度、峰值、静音、黑屏…")
    stats = await analyze_file(cfg, file)
    duration = stats["duration"]
    issues = assess(stats, duration, goal)

    fixed = None
    if fix and stats.get("integrated") is not None:
        delta = goal - stats["integrated"]
        if stats.get("true_peak") is not None:
            delta = min(delta, -1.0 - stats["true_peak"])
        if abs(delta) >= 0.5 and rendered:
            state = await sc.call("timeline.state", blanks=False, verbose=False)
            tracks = [t["index"] for t in state["tracks"] if t["type"] == "audio" and not t.get("mute")]
            # video tracks carry audio too (unless muted)
            tracks += [t["index"] for t in state["tracks"] if t["type"] == "video" and not t.get("mute")
                       and any(c.get("service", "").startswith("avformat") for c in t["clips"])]
            calls = [{"method": "filter.add", "params": {"track": tr, "id": "audioGain",
                                                         "properties": {"level": round(delta, 1)}}}
                     for tr in tracks]
            if calls:
                await sc.call("edit.batch", label=f"AI 质检：整体音量 {delta:+.1f} dB", calls=calls)
                fixed = {"gain_db": round(delta, 1), "tracks": tracks}

    placed = 0
    if markers and rendered:
        await sc.call("markers.remove", prefix=MARKER_PREFIX)
        ms = [{"start_sec": x["start"], "end_sec": max(x["start"], x["end"] - 1 / 30),
               "text": f"{MARKER_PREFIX}：{x['what']}", "color": "#e53935" if x["level"] == "error" else "#fb8c00"}
              for x in issues if "start" in x and x["level"] != "info"]
        if ms:
            await sc.call("markers.add", markers=ms[:100])
            placed = len(ms[:100])
    if rendered:
        file.unlink(missing_ok=True)

    i, tp = stats.get("integrated"), stats.get("true_peak")
    head = (f"时长 {_fmt(duration)}；整体响度 {'无声' if i is None else f'{i:.1f} LUFS'}"
            f"（目标 {goal:g}，{goal_name}）；响度范围 {stats.get('lra') or 0:.1f} LU；"
            f"真峰值 {'—' if tp is None else f'{tp:.1f} dBTP'}。")
    lines = []
    for x in issues:
        when = f"{_fmt(x['start'])}~{_fmt(x['end'])} " if "start" in x else ""
        tag = {"error": "问题", "warn": "注意", "info": "提示"}[x["level"]]
        lines.append(f"[{tag}] {when}{x['what']}")
    if fixed:
        lines.append(f"已在 {len(fixed['tracks'])} 条有声音的轨道上加了“增益 / 音量”{fixed['gain_db']:+.1f} dB"
                     "（可撤销，滤镜面板里可改）")
    elif any(x.get("fix") == "gain" for x in issues):
        lines.append("可以重新质检并勾选“自动调整整体音量”，或在 AI 助手里说“把整体音量调到 -14 LUFS”")
    summary = ("质检完成：" + head + "\n" + ("\n".join(lines) if lines else "没有发现问题。")
               + (f"\n时间线上标了 {placed} 处（文字以“{MARKER_PREFIX}”开头，“标记点”面板里点击跳转）。" if placed else "")
               + f"\n用时 {time.time() - t0:.0f} 秒。")
    return {"summary": summary, "integrated": i, "true_peak": tp, "lra": stats.get("lra"),
            "duration": duration, "issues": issues, "fixed": fixed, "markers": placed}
