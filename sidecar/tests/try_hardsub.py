"""Run the hard-subtitle detector on a video with a cached commentary transcript.

    python tests/try_hardsub.py <video> [out.png]

Writes a frame with the detected band outlined in red when out.png is given.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.commentary import hardsub
from aicut_agent.commentary.media import probe
from aicut_agent.config import Config


async def main():
    src = Path(sys.argv[1])
    cfg = Config()
    work = src.parent / f"{src.stem}.aicut解说"
    tr = next(work.glob("transcript-*.json"))
    segments = json.loads(tr.read_text(encoding="utf-8"))["segments"]
    meta = await probe(cfg, src)
    r = await hardsub.detect(cfg, src, segments, meta["width"], meta["height"], 0, meta["duration"])
    print(json.dumps(r, ensure_ascii=False))
    if len(sys.argv) > 2 and r.get("band"):
        y0, y1 = r["band"]
        t = next(s for s in segments[len(segments) // 3:] if s["end"] - s["start"] > 1.5)
        exe, env = find_ffmpeg(cfg)
        subprocess.run([exe, "-y", "-loglevel", "error", "-ss", str((t["start"] + t["end"]) / 2), "-i", str(src),
                        "-frames:v", "1", "-vf",
                        f"drawbox=x=0:y=ih*{y0}:w=iw:h=ih*{y1 - y0}:color=red@0.9:t=4,scale=640:-2",
                        sys.argv[2]], env=env, check=True)


asyncio.run(main())
