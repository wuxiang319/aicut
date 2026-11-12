"""重配解说句: after the user (or the AI) changes narration lines of a generated commentary,
synthesize just those lines again and swap them into the timeline.

Lines to redo come either from the "解说字幕" subtitle track (edited by hand in Shotcut's
Subtitles panel: a long line is shown as several cues; a line whose cues, read together, differ
from the line it was made from counts as changed) or from explicit
changes [{line: n (1-based narration line) | at_sec, text}]. A new line that is longer than its
slot is spoken a little faster so it fits; if it still does not fit, it is skipped with a note.
Everything is one undo step; report.json is updated so later runs see the new text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..ai import tts
from ..ai.audio import wav_duration
from ..ai.voiceconv import VoiceConverter, enabled as vc_enabled
from ..client import ShotcutClient
from ..config import Config
from ..tasks import TaskContext

SUB_TRACK = "解说字幕"
NARR_TRACK = "解说"
MAX_SPEEDUP = 40.0  # percent points on top of the line's rate


def _norm(s: str) -> str:
    return re.sub(r"[\s，。！？、,.!?；;：:“”\"'‘’（）()…—-]+", "", s or "")


def layout(units: list[dict[str, Any]], fps: float) -> list[tuple[dict[str, Any], float, float]]:
    """(unit, start_sec, slot_sec) on the timeline, as the pipeline laid them out."""
    out, pos = [], 0
    for u in units:
        length = max(1, int(round(u["src_out"] * fps)) - int(round(u["src_in"] * fps)))
        out.append((u, pos / fps, length / fps))
        pos += length
    return out


EDGE = 0.05  # s; subtitle times are whole milliseconds, slots are whole frames


def cue_range(start: float, slot: float) -> tuple[float, float]:
    """[from, to) of the subtitles that belong to a line laid out at start..start+slot."""
    return max(0.0, start - EDGE), start + slot - EDGE / 2


def line_cues(start: float, slot: float, cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A narration line is shown as one or more cues (long lines are split); these are they."""
    a, b = cue_range(start, slot)
    return sorted((c for c in cues if a <= c["start_sec"] < b), key=lambda c: c["start_sec"])


def _join(parts: list[str]) -> str:
    out = ""
    for p in (p.strip() for p in parts):
        if out and p and out[-1].isascii() and out[-1].isalnum() and p[0].isascii() and p[0].isalnum():
            out += " "
        out += p
    return out


def changed_lines(narr: list[tuple[dict[str, Any], float, float]], cues: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """(narration index, new text) for lines whose cues no longer read like the line."""
    out = []
    for k, (u, start, slot) in enumerate(narr):
        mine = line_cues(start, slot, cues)
        text = _join([c["text"] for c in mine])
        if _norm(text) and _norm(text) != _norm(u["text"]):
            out.append((k, text))
    return out


def new_cues(text: str, start: float, dur: float, slot: float, max_chars: float) -> list[dict[str, Any]]:
    """Cues for a re-voiced line, split like the pipeline does, kept inside the line's range."""
    from ..subtitles import segments_to_cues

    a, b = cue_range(start, slot)
    out = []
    for c in segments_to_cues([{"start": start, "end": start + dur, "text": text}], max_chars):
        s, e = max(a, round(c["start"], 3)), min(b, round(c["end"], 3))
        if e - s > 0.05:
            out.append({"start_sec": s, "end_sec": e, "text": c["text"]})
    return out


async def revoice(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *,
                  changes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from .pipeline import OUTRO_RATE_DELTA, _hash

    info = await sc.call("project.info")
    project = Path(info.get("file") or "")
    report_path = project.parent / "report.json"
    if not project.name or not report_path.exists():
        raise RuntimeError("当前工程不是“一键生成解说”生成的（工程旁边没有 report.json）")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    fps = float(info["profile"]["fps"])
    units = report["units"]
    lay = layout(units, fps)
    narr = [(u, a, b) for (u, a, b) in lay if u["kind"] == "narr"]

    subs = await sc.call("subtitles.list", items=True)
    track = next((t for t in subs["tracks"] if t["name"] == SUB_TRACK), None)
    cues = track.get("list", []) if track else []

    todo: list[tuple[int, str]] = []
    if changes:
        for ch in changes:
            text = str(ch.get("text") or "").strip()
            if not text:
                continue
            if ch.get("line"):
                k = int(ch["line"]) - 1
            else:
                at = float(ch.get("at_sec", -1))
                k = next((i for i, (_u, a, slot) in enumerate(narr) if a <= at < a + slot), -1)
            if not 0 <= k < len(narr):
                raise ValueError(f"找不到要改的解说句：{ch}")
            todo.append((k, text))
    else:
        todo = changed_lines(narr, cues)
    if not todo:
        return {"summary": "没有需要重配的句子：字幕轨“解说字幕”里的文字和原解说一致。\n"
                           "在“字幕”面板里改好要换的句子，再运行一次。", "revoiced": 0}

    s = report.get("settings", {})
    engine = s.get("engine") or cfg.get("tts", "engine")
    voice = s.get("voice") or (cfg.get("commentary", "voice") if engine == "azure" else tts.default_voice(cfg, engine))
    work = project.parent
    (work / "tts").mkdir(exist_ok=True)
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    a_track = next((t for t in state["tracks"] if t["type"] == "audio" and t["name"] == NARR_TRACK), None)
    if a_track is None:
        raise RuntimeError(f"时间线上没有名为“{NARR_TRACK}”的音频轨")

    max_chars = float(cfg.get("asr", "max_line_chars") or 18)
    done, notes, calls, sub_calls = [], [], [], []
    # Voice conversion (AI 设置 > 配音 > 声纹换声): when it is on, every new line is converted too before it goes into the
    # timeline - a line in the Azure voice between lines in the user's voice is not acceptable. If the converter cannot run, nothing
    # is changed. When it is off, the lines keep the plain voice (a note says so if the commentary was made with conversion).
    vc = None
    if vc_enabled(cfg):
        vc, why = VoiceConverter.create(cfg, work)
        if vc is None:
            raise RuntimeError("声纹换声已开启但现在用不了，所以没有重配（不会把没换声的配音放进时间线）："
                               + (why or "原因不明").replace("，这次用原配音", "")
                               + "。修好换声设置，或在 AI 设置里关掉换声后再试。")
    elif (report.get("voice_convert") or {}).get("swapped"):
        notes.append("这个解说原来用了声纹换声，但现在换声没有开启，重配的句子是原配音的声音")
    try:
        for n, (k, text) in enumerate(todo):
            u, start, slot = narr[k]
            ctx.progress(100 * n / len(todo), f"重配第 {k + 1} 句（{engine} / {voice}）…")
            base_rate = float(s.get("rate", 0)) + (OUTRO_RATE_DELTA if u.get("role") == "outro" else 0)
            rate, path, dur = base_rate, None, 0.0
            for _attempt in range(3):
                path = work / "tts" / f"{_hash(engine, voice, rate, s.get('style', ''), text)}.wav"
                if not path.exists():
                    tmp = path.with_suffix(".part.wav")
                    await tts.synthesize_to_wav(cfg, engine, text, voice, rate, tmp, s.get("style") or None)
                    tmp.replace(path)
                dur = wav_duration(path)
                if dur <= slot - 0.05:
                    break
                need = (100 + rate) * dur / max(0.5, slot - 0.1) - 100 + 2
                if need > base_rate + MAX_SPEEDUP:
                    break
                rate = need
            if dur > slot - 0.05:
                notes.append(f"第 {k + 1} 句比原位置长 {dur - slot:.1f} 秒，没有替换（请缩短文字后再试）")
                continue
            if vc is not None:   # the fit above was measured on the plain voice; the converted file is measured again
                ctx.progress(100 * n / len(todo), f"第 {k + 1} 句换成你的声音（第一句要先加载模型，约半分钟）…")
                converted = await vc.submit(path)
                if converted is None:
                    notes.append(f"第 {k + 1} 句换声失败，没有替换（不会放进没换声的配音）")
                    continue
                path, dur = converted, wav_duration(converted)
                if dur > slot - 0.05:
                    notes.append(f"第 {k + 1} 句换声后比原位置长 {dur - slot:.1f} 秒，没有替换（请缩短文字后再试）")
                    continue
            clip = next((c for c in a_track["clips"] if abs(c["start"]["sec"] - start) < 0.15), None)
            if clip:
                calls.append({"method": "timeline.remove", "params": {"uuid": clip["uuid"], "ripple": False}})
            calls.append({"method": "timeline.place_clips", "params": {
                "track": a_track["index"], "label": "重配解说",
                "clips": [{"path": str(path), "in_sec": 0, "out_sec": round(dur, 3), "position_sec": round(start, 3)}]}})
            if track is not None:
                a, b = cue_range(start, slot)
                sub_calls.append({"name": SUB_TRACK, "from_sec": round(a, 3), "to_sec": round(b, 3),
                                  "items": new_cues(text, start, dur, slot, max_chars), "label": "重配解说字幕"})
            done.append((k, u, text, str(path), dur, rate))
    finally:
        if vc is not None:
            await vc.close()
    if calls:
        await sc.call("edit.batch", label=f"重配 {len(done)} 句解说", calls=calls)
        for p in sub_calls:
            await sc.call("subtitles.replace_range", p)
    for k, u, text, path, dur, rate in done:
        u.setdefault("revoiced_from", u["text"])
        u.update(text=text, audio=path, audio_dur=round(dur, 3))
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"第 {k + 1} 句：{text}" + (f"（语速 {rate:+.0f}%）" if abs(rate - float(s.get('rate', 0))) > 1 else "")
             for k, _u, text, _p, _d, rate in done]
    summary = (f"已重配 {len(done)} 句解说（可 Ctrl+Z 撤销）：\n" + "\n".join(lines)
               + ("\n" + "\n".join(notes) if notes else "")
               + ("" if track is not None or not done else f"\n没有找到字幕轨“{SUB_TRACK}”，字幕没有更新。")
               + "\n记得保存工程。")
    return {"summary": summary, "revoiced": len(done), "skipped": notes}
