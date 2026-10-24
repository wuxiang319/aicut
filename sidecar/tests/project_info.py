"""Print a short summary of the open AICut project (path, modified flag, tracks)."""
import asyncio
import json

from aicut_agent.client import ShotcutClient


async def main():
    async with ShotcutClient() as sc:
        info = await sc.call("project.info")
        print(json.dumps({k: info.get(k) for k in ("path", "modified", "tracks", "duration", "source_clip")},
                         ensure_ascii=False, indent=1))


asyncio.run(main())
