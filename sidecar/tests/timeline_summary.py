"""Print the open AICut timeline: tracks, clip counts, gains, mute state, subtitles."""
import asyncio

from aicut_agent.client import ShotcutClient


async def main():
    async with ShotcutClient() as sc:
        info = await sc.call("project.info")
        print("project", info.get("path"), "modified", info.get("modified"), "duration", info["duration"])
        st = await sc.call("timeline.state", blanks=False, verbose=True)
        for t in st["tracks"]:
            gains = sorted({round(c.get("gain_db", 0) or 0, 1) for c in t["clips"]})
            print(f"track {t['index']} {t['type']} '{t['name']}': {len(t['clips'])} clips, "
                  f"{t['duration']['sec']}s{' (muted)' if t.get('mute') else ''} gains={gains[:8]}")
        subs = await sc.call("subtitles.list")
        print("subtitles", subs["tracks"])


asyncio.run(main())
