"""Smoke test of the MCP server over stdio, against a running AICut/Shotcut.

    uv run python tests/smoke_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SIDECAR = Path(__file__).resolve().parents[1]
SAMPLES = SIDECAR.parent / "samples"


async def main() -> int:
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "aicut_agent.mcp_server"], cwd=str(SIDECAR),
        env={"PYTHONPATH": str(SIDECAR / "src"), "PYTHONIOENCODING": "utf-8",
             "LOCALAPPDATA": __import__("os").environ["LOCALAPPDATA"],
             "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", r"C:\Windows")},
    )
    ok = True
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = [t.name for t in (await session.list_tools()).tools]
            print(f"{len(tools)} tools: {', '.join(tools)}")

            async def tool(name: str, **args):
                res = await session.call_tool(name, args)
                if res.isError:
                    raise RuntimeError(f"{name}: {res.content[0].text}")
                return res

            await tool("new_project", discard_unsaved=True)
            await tool("add_media", path=str(SAMPLES / "clip_a.mp4"), source_in_sec=2, source_out_sec=7)
            await tool("add_media", path=str(SAMPLES / "clip_b.mp4"))
            await tool("add_text", text="由智能体添加的标题", start_sec=0.5, duration_sec=4,
                       box="10%/10%:80%x20%", color="#ffffd700")
            tl = json.loads((await tool("get_timeline")).content[0].text)
            video = [t for t in tl["tracks"] if t["type"] == "video"]
            main_clips = video[-1]["clips"]
            print("timeline duration", tl["duration"], "main clips",
                  [(c["name"], c["start"], c["end"]) for c in main_clips])
            ok &= abs(main_clips[0]["duration"] - 5.0) < 0.05 and abs(tl["duration"] - 11.0) < 0.05

            snap = await tool("snapshot", at_sec=1.0, width=480)
            kinds = [c.type for c in snap.content]
            print("snapshot content types", kinds)
            ok &= "image" in kinds

            await tool("undo")
            tl2 = json.loads((await tool("get_timeline")).content[0].text)
            ok &= not any(c.get("filters") for t in tl2["tracks"] for c in t["clips"])
            print("undo removed the title:", ok)

            try:
                await tool("split_clip", clip_uuid="00000000-0000-0000-0000-000000000000", at_sec=1)
                ok = False
            except RuntimeError as e:
                print("error surfaced to agent:", str(e)[:90])
    print("MCP SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
