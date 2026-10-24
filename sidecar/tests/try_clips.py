"""Debug helper: transcribe two short sections of a video with transcribe_clips and print
the raw words per clip.   python tests/try_clips.py <video> <start1> <start2> [dur]"""
import asyncio
import sys
import tempfile
from pathlib import Path

from aicut_agent.commentary.checks import _read_pcm, transcribe_clips
from aicut_agent.commentary.media import extract_wav
from aicut_agent.config import Config


async def main():
    src = Path(sys.argv[1])
    starts = [float(x) for x in sys.argv[2:4]]
    dur = float(sys.argv[4]) if len(sys.argv) > 4 else 4.0
    cfg = Config()
    with tempfile.TemporaryDirectory() as tmp:
        clips = []
        for i, a in enumerate(starts):
            wav = Path(tmp) / f"c{i}.wav"
            print("extract", a, await extract_wav(cfg, src, a, dur, wav), wav.stat().st_size)
            clips.append(_read_pcm(wav))
        print("rates", [r for _, r in clips], "lens", [len(s) for s, _ in clips])
        for lang in ("zh", None):
            out = await transcribe_clips(cfg, clips, Path(tmp), lang, cfg.get("asr", "local_model"))
            print(lang, [[w for w in c][:6] for c in out])


asyncio.run(main())
