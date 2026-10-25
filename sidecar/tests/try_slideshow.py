"""Build a small slideshow with the MCP tool functions (no LLM): images, random wipes,
alternating pans and a flash at the start. Replaces the open project.

    python tests/try_slideshow.py <image> <image> [<image> ...]
"""
import asyncio
import json
import sys

from aicut_agent import mcp_server as m

PANS = ["pan_left", "pan_right", "pan_up", "pan_down", "ken_burns_in", "ken_burns_out"]


async def main() -> None:
    await m.new_project(discard_unsaved=True)
    uuids = []
    for path in sys.argv[1:]:
        clip = json.loads(await m.add_media(path, duration_sec=3))
        uuids.append(clip["uuid"])
    print(await m.add_transition(uuids[1:], duration_sec=0.8, type="random"))
    for i, uuid in enumerate(uuids):
        await m.add_effect(PANS[i % len(PANS)], clip_uuid=uuid)
    await m.add_effect("flash", clip_uuid=uuids[0], duration_sec=0.4)
    print(await m.get_timeline())


asyncio.run(main())
