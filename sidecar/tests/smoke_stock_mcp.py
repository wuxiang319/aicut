"""在线素材 MCP tools against a running AICut (REPLACES the open project): search_stock ->
preview_stock (empty timeline: refused; with a clip: opens in the Source player) -> add_stock
(video, then music onto an audio track) -> list_stock_library -> undo.

    uv run python tests/smoke_stock_mcp.py
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent import mcp_server as m
from aicut_agent.client import ShotcutClient


def payload(res):
    """search_stock returns [Image, text] or text."""
    if isinstance(res, list):
        return json.loads(res[-1]), True
    return json.loads(res), False


async def main() -> int:
    ok = True
    async with ShotcutClient() as sc:
        await sc.call("project.new", force=True, profile={"width": 1920, "height": 1080, "fps": 30})
    data, has_img = payload(await m.search_stock("city night rain", "video", orientation="landscape", count=6))
    print("search:", len(data["items"]), "sheet", data.get("path"), [i["id"] for i in data["items"]])
    ok &= has_img and len(data["items"]) >= 4 and Path(data["path"]).exists()
    first = data["items"][0]["id"]

    r = json.loads(await m.preview_stock(first))
    print("preview on empty timeline:", r.get("opened"), (r.get("note") or "")[:40])
    ok &= r.get("opened") is None  # would change the video mode
    added = json.loads(await m.add_stock(first, "sd"))
    print("add video:", added["path"], added.get("size"), added["credit"][:60])
    ok &= Path(added["path"]).exists() and bool(added["clip"]["uuid"])

    r = json.loads(await m.preview_stock(data["items"][1]["id"]))
    print("preview with a clip:", r.get("opened"))
    ok &= bool(r.get("opened"))
    async with ShotcutClient() as sc:
        info = await sc.call("project.info")
        print("profile after preview", info["profile"]["width"], info["profile"]["height"], "modified", info["modified"])
        ok &= info["profile"]["width"] == 1920

    music, _ = payload(await m.search_stock("upbeat ukulele", "music", count=4))
    print("music:", [(i["id"], i.get("duration_sec"), i["license"]) for i in music["items"]])
    pick = min(music["items"], key=lambda i: i.get("duration_sec") or 999)
    got = json.loads(await m.add_stock(pick["id"]))
    async with ShotcutClient() as sc:
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        kinds = {t["index"]: t["type"] for t in st["tracks"]}
        print("music clip on track", got["clip"]["track"], kinds.get(got["clip"]["track"]))
        ok &= kinds.get(got["clip"]["track"]) == "audio"
        lib = json.loads(await m.list_stock_library())
        print("library:", len(lib["items"]), lib["library"])
        ok &= any(i["path"] == got["path"] for i in lib["items"])
        await sc.call("project.new", force=True)
    print("STOCK MCP", "PASS" if ok else "FAIL")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
