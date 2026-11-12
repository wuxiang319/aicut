"""换声 for a commentary that is already made: the narration of the open project (made by 一键解说 / 主题解说) is changed
into the user's own voice with the local Seed-VC (ai/voiceconv.py), the project is saved under a new name and the video is
exported again. Nothing of the original is overwritten: the project keeps its voice, the new video gets the suffix -换声.

The narration clips of the 解说 track are found by their files (report.json knows which TTS file is which line); the
converted files are as long as the originals, so every clip is swapped in place (remove + place at the same position).
Everything is cached next to the project (tts_vc\\), so a second run with the same reference and settings converts nothing.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ..ai.audio import wav_duration
from ..ai.voiceconv import Forced, VoiceConverter
from ..client import ShotcutClient
from ..config import Config
from ..tasks import TaskContext

NARR_TRACK = "解说"
CHUNK = 25   # clips swapped per batch (one undo step each)


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def original_of(audio: str, work: Path) -> Path:
    """The TTS file of a line: the line's own audio, or - when it already is a converted file - the file it was made from."""
    p = Path(audio)
    if p.parent.name == "tts_vc":
        cand = work / "tts" / (p.name.split(".")[0] + ".wav")
        if cand.exists():
            return cand
    return p


async def change_voice(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, export: bool = True,
                       voice_reference: str | None = None, steps: int | None = None, ref_sec: float | None = None,
                       max_shift: float | None = None, output: str | None = None) -> dict[str, Any]:
    from ..pipelines import export_result

    info = await sc.call("project.info")
    project = Path(info.get("file") or "")
    report_path = project.parent / "report.json"
    if not project.name or not report_path.exists():
        raise RuntimeError("当前工程不是“一键生成解说”生成的（工程旁边没有 report.json）。请先用 open_project 打开解说工程")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    work = project.parent
    units = [u for u in report.get("units", []) if u.get("kind") == "narr" and u.get("audio")]
    if not units:
        raise RuntimeError("report.json 里没有解说句")

    forced = Forced(cfg, vc_reference=voice_reference, vc_steps=steps, vc_ref_sec=ref_sec, vc_max_shift=max_shift)
    vc, why = VoiceConverter.create(forced, work)
    if vc is None:
        raise RuntimeError(why.replace("，这次用原配音", "") or "换声无法开始")

    state = await sc.call("timeline.state", blanks=False, verbose=False)
    track = next((t for t in state["tracks"] if t["type"] == "audio" and t["name"] == NARR_TRACK), None)
    if track is None:
        raise RuntimeError(f"时间线上没有名为“{NARR_TRACK}”的音频轨")
    by_audio = {_norm(u["audio"]): u for u in units}
    jobs: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
    unmatched = 0
    for c in track["clips"]:
        if c.get("blank"):
            continue
        u = by_audio.get(_norm(c.get("resource") or ""))
        if u is None:
            unmatched += 1
            continue
        jobs.append((c, u, original_of(u["audio"], work)))
    if not jobs:
        await vc.close()
        raise RuntimeError("在“解说”轨上没有找到和 report.json 对得上的配音片段（时间线被改过，或不是这个工程的报告）")

    t0 = time.time()
    ctx.progress(1, f"把 {len(jobs)} 句解说换成你的声音（第一句要先加载模型，约半分钟）…")
    for _c, _u, orig in jobs:
        vc.submit(orig)
    await vc.drain(lambda d, n: ctx.progress(1 + 69 * d / max(1, n), f"换声 {d}/{n} 句…"))
    convert_sec = time.time() - t0

    swapped: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
    failed = 0
    for c, u, orig in jobs:
        out = vc.converted(orig)
        if out is None:
            failed += 1
        else:
            swapped.append((c, u, out))
    stats = vc.stats()
    await vc.close()
    if not swapped:
        raise RuntimeError("所有句子换声都失败了：" + "；".join(stats.get("errors") or ["原因不明"])[:400])

    for i in range(0, len(swapped), CHUNK):
        part = swapped[i:i + CHUNK]
        ctx.progress(70 + 10 * i / len(swapped), f"替换时间线上的配音 {i + len(part)}/{len(swapped)}…")
        calls: list[dict[str, Any]] = []
        for c, _u, out in part:
            dur = wav_duration(out)
            calls.append({"method": "timeline.remove", "params": {"uuid": c["uuid"], "ripple": False}})
            calls.append({"method": "timeline.place_clips", "params": {
                "track": track["index"], "label": "换声",
                "clips": [{"path": str(out), "in_sec": 0, "out_sec": round(dur, 3),
                           "position_sec": round(c["start"]["sec"], 3)}]}})
        await sc.call("edit.batch", label=f"声纹换声 {i // CHUNK + 1}", calls=calls, timeout=300.0)

    for _c, u, out in swapped:
        u.setdefault("voice_from", u["audio"])
        u["audio"], u["audio_dur"] = str(out), round(wav_duration(out), 3)
    report["voice_convert"] = {**stats, "swapped": len(swapped), "narration_lines": len(units), "convert_sec": round(convert_sec),
                               "changed_after_the_fact": True}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    new_project = project.with_name(project.stem + "-换声" + project.suffix) if "-换声" not in project.stem else project
    await sc.call("project.save", path=str(new_project))

    video, export_line = None, ""
    if export:
        src = Path((report.get("settings") or {}).get("source") or project)
        target = Path(output) if output else src.parent / f"{src.stem}-解说-换声.mp4"
        video, export_line = await export_result(ctx, sc, target, 82, 99.5)

    lines = [f"已把 {len(swapped)}/{len(units)} 句解说换成你的声音（{stats['steps']} 步，参考 {stats['reference']}，"
             f"换声用时 {convert_sec / 60:.1f} 分钟）。"]
    if failed:
        lines.append(f"{failed} 句换声失败，保留了原配音：" + "；".join(stats.get("errors") or [])[:200])
    if unmatched:
        lines.append(f"{unmatched} 个片段不在报告里（可能被手动改过），没有动。")
    lines.append(f"工程另存为 {new_project}（原工程 {project.name} 没有改）。")
    lines.append(export_line or "没有导出视频；需要的话用 AI > 快速导出 MP4。")
    return {"summary": "\n".join(lines), "swapped": len(swapped), "failed": failed, "project": str(new_project),
            "video": video, "convert_sec": round(convert_sec)}
