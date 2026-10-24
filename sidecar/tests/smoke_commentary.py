"""One-click commentary end to end over HTTP, against a running AICut/Shotcut.
REPLACES the open project. Uses the configured LLM, Azure TTS and local Whisper.

    uv run python tests/smoke_commentary.py <video> [recap|film] [minutes]
"""

import argparse
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

PORT, TOKEN = 47896, "commentary-test"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("kind", nargs="?", default="recap")
    ap.add_argument("minutes", nargs="?", type=float, default=3)
    ap.add_argument("--prev", default="", help="previous episode (前情承接)")
    ap.add_argument("--exclude", default="", help='excluded ranges, e.g. "0:00-0:40"')
    ap.add_argument("--not-finale", action="store_true", help="episode is not the last one")
    ap.add_argument("--language", default="auto")
    a = ap.parse_args()
    video, kind, minutes = a.video, a.kind, a.minutes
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
            params = {"source": video, "kind": kind, "target_minutes": minutes, "engine": "azure",
                      "voice": "zh-CN-YunxiNeural", "hook_style": "auto", "ending_style": "auto",
                      "finale": not a.not_finale, "visual_review": True, "force": True, "bgm": {"mode": "auto"},
                      "prev_source": a.prev, "excluded": a.exclude, "language": a.language}
            tid = (await http.post("/tasks", json={"name": "commentary", "params": params})).json()["id"]
            t0, last = time.time(), ""
            while time.time() - t0 < 3600:
                task = (await http.get(f"/tasks/{tid}")).json()
                if task["message"] != last:
                    last = task["message"]
                    print(f"[{time.time() - t0:6.0f}s] {task['progress']:5.1f}% {last}", flush=True)
                if task["state"] != "running":
                    break
                await asyncio.sleep(2)
            print("STATE", task["state"])
            print(task.get("error") or task["result"]["summary"])
            ok = task["state"] == "done"
            if ok:
                async with ShotcutClient() as sc:
                    st = await sc.call("timeline.state", blanks=False, verbose=False)
                    for t in st["tracks"]:
                        print(f"  track {t['index']} {t['type']} {t['name']}: {len(t['clips'])} clips, {t['duration']['sec']}s"
                              + (" (muted)" if t.get("mute") else ""))
                    subs = await sc.call("subtitles.list")
                    print("  subtitles:", subs["tracks"])
                    marks = (await sc.call("markers.list"))["markers"]
                    print(f"  markers: {len(marks)}")
                    for m in marks[:12]:
                        print(f"    {m['start']['sec']:7.1f}s {m['text'][:90]}")
                    for at in (1.0, st["duration"]["sec"] / 2):
                        snap = await sc.call("preview.snapshot", position_sec=at, width=640)
                        print("  snapshot", at, snap["path"])
    finally:
        proc.terminate()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
