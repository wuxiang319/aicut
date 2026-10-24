"""AI 助手 (chat agent) over HTTP with the configured LLM, against a running AICut/Shotcut.
Clears the current project.

    uv run python tests/smoke_chat.py
"""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
PORT, TOKEN = 47897, "chat-test"


async def turn(http: httpx.AsyncClient, sid: str, text: str, approve: bool, after: int) -> tuple[int, list]:
    print(f"\n>>> {text}")
    r = await http.post(f"/chat/{sid}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    seen: list = []
    t0 = time.time()
    while time.time() - t0 < 300:
        data = (await http.get(f"/chat/{sid}/events", params={"after": after})).json()
        for e in data["events"]:
            after = e["seq"]
            seen.append(e)
            if e["type"] == "tool_call":
                print(f"  [tool] {e['name']} {str(e['args'])[:120]}")
            elif e["type"] == "tool_result":
                print(f"  [{'ok' if e['ok'] else 'ERR'}] {e['text'][:100].replace(chr(10), ' ')}"
                      + (f" images={e['images']}" if e.get("images") else ""))
            elif e["type"] == "confirm":
                print(f"  [confirm?] {e['text']} -> {'approve' if approve else 'reject'}")
                await http.post(f"/chat/{sid}/confirm", json={"id": e["id"], "approve": approve})
            elif e["type"] in ("assistant", "error"):
                print(f"  <{e['type']}> {e['text'][:400]}")
        if not data["running"] and any(e["type"] == "done" for e in seen):
            break
        await asyncio.sleep(0.4)
    return after, seen


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    ok = True
    try:
        async with ShotcutClient() as sc:
            await sc.call("project.new", force=True)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            sid = (await http.post("/chat/sessions")).json()["session"]
            after, ev = await turn(http, sid,
                                   f"把 {SAMPLES / 'clip_a.mp4'} 和 {SAMPLES / 'clip_b.mp4'} 依次放到时间线上，"
                                   "然后在第 1 秒加一个标题“你好 AICut”，持续 3 秒，放在画面上方，截一帧看看效果。",
                                   True, 0)
            names = [e["name"] for e in ev if e["type"] == "tool_call"]
            ok &= "add_media" in names and "add_text" in names and "snapshot" in names
            ok &= not any(e["type"] == "error" for e in ev)

            after, ev = await turn(http, sid, "把第二个视频片段删掉。", False, after)
            ok &= any(e["type"] == "confirm" for e in ev)
            async with ShotcutClient() as sc:
                state = await sc.call("timeline.state", blanks=False, verbose=False)
            video = [t for t in state["tracks"] if t["type"] == "video"][-1]
            ok &= len(video["clips"]) == 2  # rejected -> still there
            print("main track clips after rejection:", [c["name"] for c in video["clips"]])

            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
    finally:
        proc.terminate()
    print("\nCHAT SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
