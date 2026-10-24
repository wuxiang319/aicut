"""Replay the commentary visual-track build against a running AICut to reproduce
the bulk-placement crash.

    python tests/repro_place.py [plan.json] [sleep_sec]

plan.json is the timeline-visuals.json the commentary pipeline writes into its
work folder. Without it, synthetic clips are used.
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent.client import ShotcutClient

SRC = r"C:\WuXiang\Dev\OpenMontage\downloads\Human_Traffickers_Kidnapped_Girl_Trained_Killer_Mother_Chinese_Dubbed_1080p.mp4"
PLAN = Path(SRC).with_suffix(".aicut解说") / "timeline-visuals.json"


async def main():
    plan_path = Path(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] != "-" else PLAN
    pause = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    async with ShotcutClient(timeout=120) as sc:
        await sc.call("project.new", force=True)
        a, b = plan["first"]
        first = await sc.call("timeline.insert", path=SRC, in_sec=a, out_sec=b)
        r = await sc.call("timeline.place_clips", track=first["track"], clips=plan["visuals"])
        print("placed", r, flush=True)
        if pause:
            await asyncio.sleep(pause)
        for _ in range(3):
            st = await sc.call("timeline.state", blanks=False, verbose=False)
            if sum(t["type"] == "audio" for t in st["tracks"]) >= 3:
                break
            print("added", await sc.call("timeline.add_track", type="audio"), flush=True)
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        print("tracks", [(t["index"], t["type"], len(t["clips"])) for t in st["tracks"]])
        await sc.call("player.seek", position_sec=5)
        await asyncio.sleep(3)
        info = await sc.call("project.info")
        print("alive", info["tracks"])


asyncio.run(main())
