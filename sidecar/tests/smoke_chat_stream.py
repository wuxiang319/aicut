"""AI 助手 streaming + mid-turn corrections with the configured LLM, against a running AICut
(clears the project).

    uv run python tests/smoke_chat_stream.py

1. a plain question: the reply arrives as several 'delta' events that add up to the answer
2. "add a title 'AAA'" and, while it works, "no, make the title 'BBB'": the timeline ends up
   with BBB
"""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_chat import PORT, SAMPLES, TOKEN  # noqa: E402


async def collect(http, sid, after, until_done=True, timeout=300):
    seen, t0 = [], time.time()
    while time.time() - t0 < timeout:
        data = (await http.get(f"/chat/{sid}/events", params={"after": after})).json()
        for e in data["events"]:
            after = e["seq"]
            seen.append(e)
            if e["type"] == "confirm":
                await http.post(f"/chat/{sid}/confirm", json={"id": e["id"], "approve": True})
        if not until_done or (not data["running"] and any(e["type"] == "done" for e in seen)):
            break
        await asyncio.sleep(0.2)
    return after, seen


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    checks: list[tuple[str, bool, str]] = []
    try:
        async with ShotcutClient() as sc:
            await sc.call("project.new", force=True)
            await sc.call("timeline.insert", path=str(SAMPLES / "clip_a.mp4"))
            await sc.call("player.pause")
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            sid = (await http.post("/chat/sessions")).json()["session"]
            await http.post(f"/chat/{sid}/messages", json={"text": "不用调用工具，用三四句话介绍一下你能帮我做哪些剪辑工作。"})
            after, ev = await collect(http, sid, 0)
            deltas = [e["text"] for e in ev if e["type"] == "delta"]
            final = [e["text"] for e in ev if e["type"] == "assistant"]
            checks.append(("stream: several deltas", len(deltas) >= 3, f"{len(deltas)} deltas"))
            checks.append(("stream: deltas add up to the reply", bool(final) and "".join(deltas).strip() == final[-1].strip(),
                           final[-1][:60] if final else ""))

            await http.post(f"/chat/{sid}/messages", json={"text": "在 0 秒加一个 3 秒的标题，文字是“AAA”，加完截一帧看看。"})
            # wait until it starts working, then change our mind
            for _ in range(100):
                after, ev2 = await collect(http, sid, after, until_done=False)
                if any(e["type"] in ("tool_call", "delta") for e in ev2):
                    break
                await asyncio.sleep(0.2)
            await http.post(f"/chat/{sid}/messages", json={"text": "等一下，标题文字改成“BBB”，不要 AAA。"})
            after, ev3 = await collect(http, sid, after)
            queued = [e for e in ev3 + ev2 if e["type"] == "user" and e.get("queued")]
            checks.append(("correction accepted while running", bool(queued), ""))
            async with ShotcutClient() as sc:
                st = await sc.call("timeline.state", blanks=False)
            texts = [f.get("text") for t in st["tracks"] for c in t["clips"] for f in c.get("filters", []) if f.get("text")]
            checks.append(("the correction won", "BBB" in texts and "AAA" not in texts, str(texts)))
            checks.append(("no errors", not any(e["type"] == "error" for e in ev + ev2 + ev3), ""))
            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
    finally:
        proc.terminate()
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
