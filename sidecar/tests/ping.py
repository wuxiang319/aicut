"""Print the pid of the AICut instance answering on the remote API (exit 1 if none)."""
import asyncio
import sys

from aicut_agent.client import ShotcutClient


async def main() -> int:
    try:
        async with ShotcutClient(timeout=5) as sc:
            print((await sc.call("system.ping"))["pid"])
            return 0
    except Exception as e:  # noqa: BLE001 - dev probe
        print(e, file=sys.stderr)
        return 1


sys.exit(asyncio.run(main()))
