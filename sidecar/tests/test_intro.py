"""Opening-song / recap detection: the classification rules offline, and the audio match on a
synthetic pair of episodes built with ffmpeg (needs ffmpeg and the local Whisper Python)."""

import asyncio
from pathlib import Path

import pytest

from aicut_agent.ai.audio import run_ffmpeg
from aicut_agent.commentary import intro
from aicut_agent.config import Config


def test_classify():
    segs = [
        # recap clips taken from late in the previous episode
        {"a_start": 0.0, "a_end": 6.0, "b_start": 1200.0, "b_end": 1206.0, "score": 0.9},
        {"a_start": 9.0, "a_end": 14.5, "b_start": 1500.0, "b_end": 1505.5, "score": 0.9},
        # opening song: same music near the start of both episodes
        {"a_start": 30.0, "a_end": 75.0, "b_start": 12.0, "b_end": 57.0, "score": 0.95},
        # a lone short match much later: not enough for a recap range
        {"a_start": 300.0, "a_end": 304.0, "b_start": 900.0, "b_end": 904.0, "score": 0.85},
    ]
    assert intro.classify(segs, 480.0) == [(0.0, 14.5, "recap"), (30.0, 75.0, "opening")]
    assert intro.describe([[0.0, 14.5, "recap"], [30.0, 75.0, "opening"]]) == "前情提要 0:00-0:14、片头曲 0:30-1:15"


cfg = Config()
SAMPLES = Path(__file__).resolve().parents[2] / "samples"


@pytest.mark.skipif(not Path(cfg.get("asr", "local_python") or "-").exists()
                    or not (SAMPLES / "speech_zh.mp4").exists(), reason="needs local Python and samples")
def test_detect_on_synthetic_episodes(tmp_path):
    speech = SAMPLES / "speech_zh.mp4"  # distinct talk for the episodes' own content
    music = SAMPLES / "tone.wav"

    async def build():
        # "opening song": a 25 s melody (pitched tone sweep + noise bursts) shared by both episodes
        song = tmp_path / "song.wav"
        await run_ffmpeg(cfg, "-f", "lavfi", "-i",
                         "aevalsrc='0.3*sin(2*PI*(220+110*floor(mod(t,4)))*t)+0.2*sin(2*PI*330*t)*gt(mod(t,0.5),0.25)':s=11025:d=25",
                         "-ac", "1", str(song))
        # previous episode: song at 10 s, then 120 s of its own content (speech looped + tone)
        prev = tmp_path / "ep1.wav"
        await run_ffmpeg(cfg, "-f", "lavfi", "-t", "10", "-i", "anullsrc=r=11025:cl=mono", "-i", str(song),
                         "-stream_loop", "3", "-i", str(speech), "-filter_complex",
                         "[2:a]aresample=11025,pan=mono|c0=c0,atrim=0:120[s];[0:a][1:a][s]concat=n=3:v=0:a=1",
                         "-ac", "1", str(prev))
        # current episode: 12 s recap = ep1 70..82 s, then the song, then new content (a tone)
        cur = tmp_path / "ep2.wav"
        await run_ffmpeg(cfg, "-ss", "70", "-t", "12", "-i", str(prev), "-i", str(song), "-i", str(music),
                         "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1", "-ac", "1", "-ar", "11025", str(cur))
        return await intro.detect_repeats(cfg, cur, prev, window=60.0)

    res = asyncio.run(build())
    kinds = {k: (a, b) for a, b, k in res["ranges"]}
    assert "opening" in kinds and "recap" in kinds, res
    a, b = kinds["opening"]
    assert abs(a - 12) <= 2 and abs(b - 37) <= 2, res["ranges"]
    a, b = kinds["recap"]
    assert a <= 1 and abs(b - 12) <= 2, res["ranges"]
