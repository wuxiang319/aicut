"""Runs the local GPU Whisper path on a file with the current config.

    uv run python tests/try_local_whisper.py <audio-or-video>
"""

import asyncio
import sys
import time
from pathlib import Path

from aicut_agent.ai.asr import transcribe_local
from aicut_agent.config import Config


async def main() -> None:
    cfg = Config()
    t0 = time.time()
    res = await transcribe_local(cfg, Path(sys.argv[1]), "zh", lambda p, m: print(f"  {p:5.1f} {m}", flush=True))
    print(f"device={res['device']} language={res['language']} elapsed={time.time() - t0:.1f}s")
    for s in res["segments"]:
        print(f"{s['start']:6.2f}-{s['end']:6.2f} {s['text']}")


asyncio.run(main())
