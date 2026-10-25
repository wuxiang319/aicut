"""一键图片成片 end to end over HTTP, against a running AICut/Shotcut. REPLACES the open project.
Uses the configured LLM (vision), BGM library and local Whisper Python (beats).

    uv run python tests/smoke_photovideo.py <out_dir> <image|folder> [...] [--portrait] [--narration] [--captions]
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

PORT, TOKEN = 47898, "photo-test"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("images", nargs="+")
    ap.add_argument("--portrait", action="store_true")
    ap.add_argument("--narration", action="store_true")
    ap.add_argument("--captions", action="store_true")
    ap.add_argument("--order", default="given")
    ap.add_argument("--no-music", action="store_true")
    a = ap.parse_args()
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    ok = False
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            params = {"images": a.images, "orientation": "portrait" if a.portrait else "landscape",
                      "seconds": 3.0, "order": a.order, "fit": "blur", "look": "auto", "motion": "auto",
                      "transition": "random", "transition_sec": 0.8,
                      "bgm": {"mode": "none" if a.no_music else "auto"}, "beat_sync": True,
                      "title_mode": "auto", "captions": a.captions, "narration": a.narration,
                      "engine": "azure", "voice": "zh-CN-XiaoxiaoNeural", "output_dir": a.out, "force": True}
            tid = (await http.post("/tasks", json={"name": "photo_video", "params": params})).json()["id"]
            t0, last = time.time(), ""
            while time.time() - t0 < 1800:
                task = (await http.get(f"/tasks/{tid}")).json()
                if task["message"] != last:
                    last = task["message"]
                    print(f"[{time.time() - t0:6.0f}s] {task['progress']:5.1f}% {last}", flush=True)
                if task["state"] != "running":
                    break
                await asyncio.sleep(1)
            print("STATE", task["state"])
            print(task.get("error") or task["result"]["summary"])
            ok = task["state"] == "done"
            if ok:
                r = task["result"]
                print(json.dumps({k: r[k] for k in ("cuts", "lengths", "tempo", "motions", "captions", "look")},
                                 ensure_ascii=False))
                async with ShotcutClient() as sc:
                    info = await sc.call("project.info")
                    print("profile", info["profile"]["width"], "x", info["profile"]["height"], info["profile"]["fps"])
                    st = await sc.call("timeline.state", blanks=False, verbose=False)
                    for t in st["tracks"]:
                        print(f"  track {t['index']} {t['type']} {t['name']}: {len(t['clips'])} items, "
                              f"{t['duration']['sec']}s, filters {[f['name'] for f in t.get('filters', [])]}")
    finally:
        proc.terminate()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
