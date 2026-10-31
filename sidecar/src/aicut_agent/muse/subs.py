"""Subtitles for Muse clips: the text comes from the script (exact wording), the timing from
local Whisper word timestamps. Script characters are aligned to the recognised characters with
difflib, so recognition typos do not matter (from the skill's subtitle_sync.py)."""

from __future__ import annotations

import difflib
import logging
import re
from pathlib import Path
from typing import Any

from ..config import Config

log = logging.getLogger("aicut.muse")

PUNCT = "，。？！；：、,.?!;:…—“”\"'（）()《》 "
STRONG = "。？！；?!;"
MIN_CUE_DUR = 0.8
TAIL_PAD = 0.15


def strip_punct(s: str) -> str:
    return "".join(ch for ch in s if ch not in PUNCT)


def display(c: str) -> str:
    return c.rstrip("，。；：、,.;:").strip()


def split_cues(text: str, max_chars: int) -> list[str]:
    raw = [p for p in re.split(r"(?<=[，。？！；：,.?!;:])", text) if p.strip()]
    clauses, carry = [], ""
    for c in raw:
        if len(strip_punct(c)) <= 2 and c[-1] in "，,：:":
            carry += c
            continue
        clauses.append(carry + c)
        carry = ""
    if carry:
        clauses.append(carry)
    cues, cur = [], ""
    for c in clauses:
        if cur and len(strip_punct(cur + c)) > max_chars:
            cues.append(cur)
            cur = ""
        while len(strip_punct(c)) > max_chars:
            cues.append(c[:max_chars])
            c = c[max_chars:]
        cur += c
        if cur and cur[-1] in STRONG and len(strip_punct(cur)) >= 6:
            cues.append(cur)
            cur = ""
    if cur:
        cues.append(cur)
    return [c.strip() for c in cues if c.strip()]


def align(script: str, rec: list[tuple[str, float, float]], clip_dur: float):
    n = len(script)
    times: list[tuple[float, float] | None] = [None] * n
    if rec and n:
        sm = difflib.SequenceMatcher(None, script, "".join(c for c, _, _ in rec), autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                for k in range(i2 - i1):
                    times[i1 + k] = (rec[j1 + k][1], rec[j1 + k][2])
            elif op == "replace" and j2 > j1:
                t0, t1 = rec[j1][1], rec[j2 - 1][2]
                step = (t1 - t0) / (i2 - i1)
                for k in range(i2 - i1):
                    times[i1 + k] = (t0 + k * step, t0 + (k + 1) * step)
    known = [i for i, t in enumerate(times) if t]
    if not known:
        step = clip_dur / max(n, 1)
        return [(i * step, (i + 1) * step) for i in range(n)], 0.0
    for i in range(n):
        if times[i]:
            continue
        prev = max((k for k in known if k < i), default=None)
        nxt = min((k for k in known if k > i), default=None)
        if prev is not None and nxt is not None:
            a, b = times[prev][1], times[nxt][0]
            t = a + (b - a) * (i - prev) / (nxt - prev)
            times[i] = (t, t)
        elif prev is not None:
            t = times[prev][1] + 0.18 * (i - prev)
            times[i] = (min(t, clip_dur), min(t + 0.18, clip_dur))
        else:
            t = max(times[nxt][0] - 0.18 * (nxt - i), 0.0)
            times[i] = (t, t + 0.18)
    return times, len(known) / n


async def _recognised(cfg: Config, clip: Path, dur: float, work: Path) -> list[tuple[str, float, float]]:
    from ..ai.asr import transcribe_local
    from ..commentary.media import extract_wav

    wav = work / f"{clip.stem}-16k.wav"
    if not await extract_wav(cfg, clip, 0, dur + 0.5, wav):
        return []
    res = await transcribe_local(cfg, wav, "zh", lambda *_: None, word_timestamps=True, vad_filter=False,
                                 prompt="以下是普通话的句子。")
    chars = []
    for s in res.get("segments", []):
        for w in s.get("words") or []:
            t = strip_punct(w["w"])
            if not t:
                continue
            step = (w["e"] - w["s"]) / len(t)
            for k, ch in enumerate(t):
                chars.append((ch, w["s"] + k * step, w["s"] + (k + 1) * step))
    return chars


async def clip_cues(cfg: Config, clips: list[dict[str, Any]], work: Path, max_chars: int,
                    progress=None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """clips: [{path, offset, duration, lines: [{speaker, text}]}] in timeline order.
    -> (cues with absolute times, per-clip speaker segments for voice unify, notes)."""
    cues: list[dict[str, Any]] = []
    segs: list[dict[str, Any]] = []
    notes: list[str] = []
    whisper_ok = True
    work.mkdir(parents=True, exist_ok=True)
    for k, c in enumerate(clips):
        lines = [ln for ln in c.get("lines") or [] if strip_punct(ln.get("text", ""))]
        if not lines:
            segs.append({"clip": Path(c["path"]).name, "segments": []})
            continue
        if progress:
            progress(k, len(clips))
        dur = float(c["duration"])
        rec: list[tuple[str, float, float]] = []
        if whisper_ok:
            try:
                rec = await _recognised(cfg, Path(c["path"]), dur, work)
            except Exception as e:  # noqa: BLE001 - fall back to even spacing
                whisper_ok = False
                notes.append(f"本地 Whisper 不可用，字幕按台词长度平均分配时间（{str(e)[:120]}）")
        script = "".join(strip_punct(ln["text"]) for ln in lines)
        times, coverage = align(script, rec, dur)
        if whisper_ok and coverage < 0.6:
            notes.append(f"第 {k + 1} 段的声音和台词只对上 {coverage:.0%}，字幕时间可能不准（Muse 可能改了台词）")
        pos = 0
        clip_segs = []
        for ln in lines:
            n_line = len(strip_punct(ln["text"]))
            if n_line == 0:
                continue
            l0, l1 = times[pos][0], times[pos + n_line - 1][1]
            clip_segs.append({"speaker": ln.get("speaker") or "", "start": round(l0, 3), "end": round(l1, 3)})
            for cue in split_cues(ln["text"], max_chars):
                n = len(strip_punct(cue))
                if n == 0:
                    continue
                st = times[pos][0]
                en = times[pos + n - 1][1] + TAIL_PAD
                pos += n
                cues.append({"start": round(c["offset"] + st, 3),
                             "end": round(c["offset"] + min(max(en, st + MIN_CUE_DUR), dur), 3),
                             "text": display(cue), "speaker": ln.get("speaker") or ""})
        segs.append({"clip": Path(c["path"]).name, "segments": clip_segs, "aligned": round(coverage, 2)})
    for a, b in zip(cues, cues[1:]):
        if a["end"] > b["start"] - 0.02:
            a["end"] = round(max(b["start"] - 0.02, a["start"] + 0.3), 3)
    return cues, segs, notes
