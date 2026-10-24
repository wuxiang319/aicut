"""Voice dropdown + Azure voiceover over HTTP, against a running AICut/Shotcut.

    uv run python tests/smoke_voices.py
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
PORT, TOKEN = 47898, "voices-test"


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    ok = True
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            for engine in ("azure", "edge", "openai"):
                r = await http.get("/voices", params={"engine": engine, "refresh": "1"})
                voices = r.json().get("voices", [])
                groups = sorted({v["group"] for v in voices}, key=lambda g: [v["group"] for v in voices].index(g))
                print(f"{engine}: HTTP {r.status_code}, {len(voices)} voices, groups: {groups[:6]}")
                ok &= r.status_code == 200 and len(voices) > 5

            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
                await sc.call("timeline.insert", path=str(SAMPLES / "clip_a.mp4"))
            tid = (await http.post("/tasks", json={"name": "voiceover", "params": {
                "text": "大家好，我是 Azure 的云希。今天天气真不错！", "engine": "azure",
                "voice": "zh-CN-YunxiNeural", "style": "cheerful", "position_sec": 0.5}})).json()["id"]
            t0 = time.time()
            while True:
                task = (await http.get(f"/tasks/{tid}")).json()
                if task["state"] != "running" or time.time() - t0 > 120:
                    break
                await asyncio.sleep(0.5)
            print("voiceover:", task["state"], task.get("error") or task["result"]["summary"])
            ok &= task["state"] == "done"

            tid = (await http.post("/tasks", json={"name": "test", "params": {}})).json()["id"]
            while (task := (await http.get(f"/tasks/{tid}")).json())["state"] == "running":
                await asyncio.sleep(0.5)
            print(task["result"]["summary"])
            ok &= "[正常] Azure" in task["result"]["summary"]
            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
    finally:
        proc.terminate()
    print("VOICES SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
