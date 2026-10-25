"""一键生成小视频 end to end over HTTP against a running AICut (REPLACES the open project; uses the
configured LLM and TTS).

    uv run python tests/smoke_shortvideo.py [<video> | --stock 海边日落] [--landscape] [--no-voice]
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

PORT, TOKEN = 47896, "short-test"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video", nargs="?")
    ap.add_argument("--stock", default="")
    ap.add_argument("--landscape", action="store_true")
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--text", default="")
    a = ap.parse_args()
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    checks = []
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=60,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            params = {"videos": [a.video] if a.video else [], "stock_query": a.stock, "theme": "人生感悟",
                      "topic": "看海时想到的：放下、释怀与重新出发", "lines": 5, "text": a.text,
                      "orientation": "landscape" if a.landscape else "portrait", "original_audio": "mute",
                      "voice": "none" if a.no_voice else "deep_male", "bgm": {"mode": "auto"},
                      "subtitle_template": "电影白字", "look": "auto", "title_mode": "auto", "force": True}
            tid = (await http.post("/tasks", json={"name": "short_video", "params": params})).json()["id"]
            t0, last = time.time(), ""
            while time.time() - t0 < 1500:
                task = (await http.get(f"/tasks/{tid}")).json()
                if task["message"] != last:
                    last = task["message"]
                    print(f"[{time.time() - t0:5.0f}s] {task['progress']:5.1f}% {last}", flush=True)
                if task["state"] != "running":
                    break
                await asyncio.sleep(1)
            print(task.get("error") or task["result"]["summary"])
            checks.append(("task done", task["state"] == "done"))
            if task["state"] == "done":
                r = task["result"]
                async with ShotcutClient() as sc:
                    info = await sc.call("project.info")
                    st = await sc.call("timeline.state", blanks=False)
                    subs = (await sc.call("subtitles.list", items=True))["tracks"]
                    for t in st["tracks"]:
                        print(f"  {t['index']} {t['type']} {t['name']} mute={t.get('mute')} clips={len(t['clips'])} "
                              f"{t['duration']['sec']}s filters={[f['name'] for f in t.get('filters', [])]}")
                    names = {t["name"]: t for t in st["tracks"]}
                    W, H = info["profile"]["width"], info["profile"]["height"]
                    checks.append(("frame size", (W, H) == ((1920, 1080) if a.landscape else (1080, 1920))))
                    checks.append(("one subtitle per line", subs and len(subs[0]["list"]) == len(r["lines"])))
                    checks.append(("original sound muted", names.get("画面", {}).get("mute") is True))
                    checks.append(("voice track", a.no_voice or "配音" in names))
                    checks.append(("music track", "配乐" in names))
                    v = names["画面"]["clips"][0]
                    # online footage is searched in the right orientation already
                    checks.append(("footage fills the frame", any(f["name"] == "affineSizePosition" for f in v.get("filters", []))
                                   or a.landscape or bool(a.stock)))
                    for at in (1.5, r["duration_sec"] / 2):
                        snap = await sc.call("preview.snapshot", position_sec=at, width=540)
                        print("snapshot", snap["path"])
    finally:
        proc.terminate()
    for name, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
