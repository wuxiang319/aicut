"""AI 助手 + 在线素材 with the configured LLM, against a running AICut (clears the project).

    uv run python tests/smoke_chat_stock.py

1. "find a few city night videos" -> search_stock, the contact sheet is shown, nothing added yet
2. "use number 2" -> add_stock with that id
3. "add some calm piano music under it, commercial use ok" -> search_stock(music) + add_stock on an audio track
"""

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_chat import PORT, TOKEN, turn  # noqa: E402


def calls(events, name):
    return [e for e in events if e["type"] == "tool_call" and e["name"] == name]


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    checks: list[tuple[str, bool]] = []
    try:
        async with ShotcutClient() as sc:
            await sc.call("project.new", force=True, profile={"width": 1920, "height": 1080, "fps": 30})
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            sid = (await http.post("/chat/sessions")).json()["session"]
            after, ev = await turn(http, sid, "我想要几段城市夜景的空镜视频，横屏的，先给我看看有哪些", True, 0)
            searched = calls(ev, "search_stock")
            shown = [e for e in ev if e["type"] == "tool_result" and e["name"] == "search_stock" and e.get("images")]
            checks.append(("1: search_stock called", bool(searched)))
            checks.append(("1: contact sheet shown in chat", bool(shown)))
            checks.append(("1: nothing added before the user chose", not calls(ev, "add_stock")))
            ids = []
            for e in ev:
                if e["type"] == "tool_result" and e["name"] == "search_stock":
                    # the event text is cut at 1500 chars, so read the ids in order
                    ids = re.findall(r'"id": "((?:pexels|pixabay)-video-\d+)"', e["text"]) or ids
            print("search args:", [c.get("args") for c in searched])

            after, ev = await turn(http, sid, "用第 2 个", True, after)
            added = calls(ev, "add_stock")
            checks.append(("2: add_stock called", bool(added)))
            if ids and added:
                checks.append(("2: picked number 2", added[0].get("args", {}).get("item_id") == ids[1]))
            async with ShotcutClient() as sc:
                st = await sc.call("timeline.state", blanks=False, verbose=False)
            vids = [c for t in st["tracks"] if t["type"] == "video" for c in t["clips"]]
            checks.append(("2: a stock clip on the timeline", any("aicut" in c["resource"] and "stock" in c["resource"] for c in vids)))

            after, ev = await turn(http, sid, "再配一段舒缓的钢琴配乐，要能商用的", True, after)
            music = [c for c in calls(ev, "search_stock") if c.get("args", {}).get("kind") == "music"]
            checks.append(("3: searched music", bool(music)))
            checks.append(("3: commercial_ok", any(c["args"].get("commercial_ok") for c in music)))
            if not calls(ev, "add_stock"):  # it lists candidates first, as the prompt says
                after, ev = await turn(http, sid, "就用你推荐的那首，从头开始放", True, after)
            async with ShotcutClient() as sc:
                st = await sc.call("timeline.state", blanks=False, verbose=False)
            auds = [c for t in st["tracks"] if t["type"] == "audio" for c in t["clips"]]
            checks.append(("3: music on an audio track", any("stock" in c["resource"] for c in auds)))
            checks.append(("no errors", not any(e["type"] == "error" for e in ev)))
            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
    finally:
        proc.terminate()
    for name, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
