"""Measured BGM mix (SOP "BGM 动态音量校对").

Instead of one loudness number per file, measure what the listener hears: the voice
(narration and quotes) and the BGM in 2-second windows along the timeline.
- each BGM file is first levelled (dynaudnorm + loudnorm to -23 LUFS) so it does not
  swing between quiet and loud passages;
- per act, the BGM gain is chosen so that the median gap "voice - BGM" over windows
  with speech is the target (17 dB, SOP range 14~20 dB);
- during quotes the BGM is ducked so it sits >= 18 dB under the original audio.
Pure Python on 8 kHz PCM; no numpy.
"""

from __future__ import annotations

import array
import asyncio
import hashlib
import math
import statistics
from pathlib import Path
from typing import Any

from ..ai.audio import find_ffmpeg
from ..config import Config
from .media import NO_WINDOW, _run

RATE = 8000           # analysis sample rate
STEP = 0.5            # envelope resolution (s)
WINDOW = 4            # steps per measuring window (2 s)
ROLL = 5              # windows in the rolling median (10 s)
TARGET_GAP = 17.0     # dB voice over BGM
GAP_RANGE = (14.0, 20.0)
QUOTE_GAP = 18.0      # dB original audio over BGM during quotes
MIN_DUCK = 6.0
SPEECH_DB = -45.0     # a window with less voice than this is a pause


async def level_bgm(cfg: Config, path: Path, out_dir: Path, lufs: float = -23.0, true_peak: float = -2.0) -> Path:
    """Levelled copy of a BGM file (cached by path, size, mtime and target)."""
    st = path.stat()
    tag = "v1" if (lufs, true_peak) == (-23.0, -2.0) else f"v1|{lufs}|{true_peak}"
    digest = hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}|{tag}".encode()).hexdigest()[:12]
    out = out_dir / f"{path.stem[:40]}-{digest}.wav"
    if out.exists():
        return out
    out_dir.mkdir(parents=True, exist_ok=True)
    exe, env = find_ffmpeg(cfg)
    tmp = out.with_suffix(".part.wav")
    rc, _, err = await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-vn",
                                  "-af", f"dynaudnorm=f=500:g=31:p=0.9:m=8,loudnorm=I={lufs:g}:TP={true_peak:g}:LRA=7",
                                  "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(tmp)], env)
    if rc != 0 or not tmp.exists():
        raise RuntimeError(f"BGM 电平整平失败：{err.strip()[-200:]}")
    tmp.replace(out)
    return out


async def envelope(cfg: Config, path: Path, start: float, dur: float) -> list[float]:
    """RMS level (dBFS) of a file section in STEP-second steps."""
    exe, env = find_ffmpeg(cfg)
    proc = await asyncio.create_subprocess_exec(
        exe, "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}",
        "-i", str(path), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env, creationflags=NO_WINDOW)
    data, _ = await proc.communicate()
    samples = array.array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    n = int(RATE * STEP)
    out = []
    for k in range(0, len(samples), n):
        chunk = samples[k:k + n]
        if len(chunk) < n // 4:
            break
        acc = sum(x * x for x in chunk) / len(chunk)
        out.append(10 * math.log10(acc / 32768 ** 2) if acc > 0 else -120.0)
    return out


def _power(db: float) -> float:
    return 10 ** (db / 10)


def _db(power: float) -> float:
    return 10 * math.log10(power) if power > 0 else -120.0


class Timeline:
    """Envelopes laid out on the commentary timeline (STEP-second slots)."""

    def __init__(self, seconds: float):
        n = int(math.ceil(seconds / STEP)) + 1
        self.voice = [0.0] * n      # summed power
        self.quote = [False] * n

    def add_voice(self, at: float, env: list[float], gain_db: float = 0.0, quote: bool = False) -> None:
        i0 = int(round(at / STEP))
        for k, db in enumerate(env):
            i = i0 + k
            if 0 <= i < len(self.voice):
                self.voice[i] += _power(db + gain_db)
                self.quote[i] = self.quote[i] or quote


def gap_windows(tl: Timeline, bgm: list[float], lo: int, hi: int) -> list[tuple[int, float, bool]]:
    """(slot, voice dB - BGM dB, is_quote) per 2 s window with speech in slots [lo, hi)."""
    out = []
    for w0 in range(lo, hi - WINDOW + 1, WINDOW):
        v = sum(tl.voice[w0:w0 + WINDOW]) / WINDOW
        b = sum(_power(x) for x in bgm[w0:w0 + WINDOW]) / WINDOW
        if _db(v) < SPEECH_DB or b <= 0:
            continue
        out.append((w0, _db(v) - _db(b), any(tl.quote[w0:w0 + WINDOW])))
    return out


def plan_gain(windows: list[tuple[int, float, bool]], fallback: float,
              target: float = TARGET_GAP) -> dict[str, Any]:
    """BGM gain (dB) for an act so the median speech gap hits `target`. windows are
    measured with the BGM at 0 dB gain. Also returns how many windows stay outside the
    SOP range after applying the gain."""
    gaps = [g for _, g, q in windows if not q]
    if not gaps:
        return {"gain": round(fallback, 1), "measured": False}
    gain = statistics.median(gaps) - target
    gain = max(-40.0, min(6.0, gain))
    after = [g - gain for g in gaps]
    rolled = rolling_median(after, ROLL)
    outside = sum(1 for g in rolled if not GAP_RANGE[0] <= g <= GAP_RANGE[1])
    return {"gain": round(gain, 1), "measured": True, "windows": len(gaps),
            "median_gap": round(statistics.median(after), 1), "outside": outside,
            "outside_share": round(outside / len(gaps), 2),
            "spread": [round(min(rolled), 1), round(max(rolled), 1)]}


def rolling_median(values: list[float], n: int) -> list[float]:
    """Centered rolling median over n values (SOP: judge the gap on a 10 s rolling median)."""
    half = n // 2
    return [statistics.median(values[max(0, i - half):i + half + 1]) for i in range(len(values))]


def quote_duck(windows: list[tuple[int, float, bool]], gain: float) -> float:
    """Extra attenuation (dB) during quotes so the BGM sits QUOTE_GAP under the original audio."""
    gaps = [g - gain for _, g, q in windows if q]
    if not gaps:
        return 10.0
    need = QUOTE_GAP - min(gaps)
    return round(max(MIN_DUCK, min(30.0, need)), 1)
