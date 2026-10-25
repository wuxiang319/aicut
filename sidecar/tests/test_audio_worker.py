"""Beat tracking on synthetic click tracks with the local Whisper Python (numpy).
Skipped when that Python is not configured."""

import array
import asyncio
import math
import random
import wave
from pathlib import Path

import pytest

from aicut_agent import beats
from aicut_agent.config import Config

cfg = Config()
pytestmark = pytest.mark.skipif(not Path(cfg.get("asr", "local_python") or "-").exists(),
                                reason="local Whisper Python not configured")


def clicks(path: Path, bpm: float, dur: float, sr: int = 22050, offset: float = 0.3, swing_noise: float = 0.0):
    rng = random.Random(1)
    n = int(sr * dur)
    buf = array.array("h", [0] * n)
    step = 60.0 / bpm
    t = offset
    k = 0
    while t < dur - 0.05:
        start = int(t * sr)
        accent = 1.0 if k % 4 == 0 else 0.6
        for i in range(int(0.03 * sr)):
            if start + i < n:
                env = math.exp(-i / (0.004 * sr))
                buf[start + i] = int(20000 * accent * env * math.sin(2 * math.pi * 1500 * i / sr))
        k += 1
        t = offset + k * step + rng.uniform(-swing_noise, swing_noise)
    for i in range(n):  # quiet noise floor
        buf[i] = max(-32768, min(32767, buf[i] + rng.randint(-200, 200)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(buf.tobytes())


@pytest.mark.parametrize("bpm", [90.0, 128.0])
def test_click_track_tempo_and_beats(tmp_path, bpm):
    wav = tmp_path / f"c{bpm}.wav"
    clicks(wav, bpm, 30.0)
    r = asyncio.run(beats.run_worker(cfg, "beats", wav=str(wav)))
    assert abs(r["tempo"] - bpm) / bpm < 0.03, r["tempo"]
    step = 60.0 / bpm
    expected = [0.3 + k * step for k in range(int((30.0 - 0.35) / step) + 1)]
    hits = sum(1 for e in expected if any(abs(b - e) < 0.02 for b in r["beats"]))
    assert hits >= 0.9 * len(expected), (hits, len(expected))
    # accented beats come out stronger
    strong = [b for b, s in zip(r["beats"], r["strength"]) if s > 0.85]
    assert strong and all(round((b - 0.3) / step) % 4 == 0 for b in strong)
