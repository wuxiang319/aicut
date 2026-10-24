"""End-to-end test of the AI service over HTTP (same API Shotcut's AI menu uses).

Starts its own aicut-service on a test port, then with the running AICut/Shotcut:
auth checks -> config schema -> test task -> auto_subtitle (local GPU Whisper) ->
voiceover (Edge TTS) -> export MP4.

    uv run python tests/smoke_ai.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aicut_agent.client import ShotcutClient  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
PORT, TOKEN = 47899, "smoke-test-token"
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


async def run_task(http: httpx.AsyncClient, name: str, params: dict, timeout: float = 300) -> dict:
    tid = (await http.post("/tasks", json={"name": name, "params": params})).json()["id"]
    t0, last = time.time(), ""
    while time.time() - t0 < timeout:
        task = (await http.get(f"/tasks/{tid}")).json()
        if task["message"] != last:
            last = task["message"]
            print(f"    {task['progress']:5.1f}% {last}", flush=True)
        if task["state"] != "running":
            return task
        await asyncio.sleep(0.7)
    raise TimeoutError(name)


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN,
           "PYTHONIOENCODING": "utf-8"}
    exe = Path(sys.executable).parent / "aicut-service.exe"
    proc = subprocess.Popen([str(exe)], env=env)
    try:
        base = f"http://127.0.0.1:{PORT}"
        async with httpx.AsyncClient(base_url=base, timeout=30) as anon:
            for _ in range(40):
                try:
                    await anon.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            check("no token -> 401", (await anon.get("/health")).status_code == 401)
            r = await anon.get("/health", headers={"Authorization": f"Bearer {TOKEN}", "Origin": "http://x"})
            check("browser origin -> 403", r.status_code == 403)

        async with httpx.AsyncClient(base_url=base, timeout=30,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            schema = (await http.get("/config/schema")).json()
            ids = [s["id"] for s in schema["sections"]]
            check("config schema", ids == ["llm", "asr", "tts", "subtitle_style", "commentary", "tools"], schema["path"])

            test = await run_task(http, "test", {})
            print("    " + test["result"]["summary"].replace("\n", "\n    "))
            check("test task", test["state"] == "done")

            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
                await sc.call("timeline.insert", path=str(SAMPLES / "speech_zh.mp4"))

            sub = await run_task(http, "auto_subtitle", {"engine": "local", "language": "zh"})
            ok = sub["state"] == "done" and sub["result"]["items"] >= 3
            check("auto_subtitle (local GPU Whisper)", ok, sub.get("error", ""))
            if ok:
                for c in sub["result"]["cues"][:6]:
                    print(f"      {c['start']:5.1f}-{c['end']:5.1f} {c['text']}")

            vo = await run_task(http, "voiceover", {
                "text": "这是一段由 AI 生成的配音。它会自动放到空闲的音频轨上，并生成对应的字幕。",
                "engine": "edge", "voice": "zh-CN-XiaoxiaoNeural", "position_sec": 1.0, "burn_in": False})
            check("voiceover (Edge TTS)", vo["state"] == "done", vo.get("error") or vo["result"]["summary"])

            async with ShotcutClient() as sc:
                subs = await sc.call("subtitles.list")
                state = await sc.call("timeline.state", blanks=False, verbose=False)
            names = [t["name"] for t in subs["tracks"]]
            audio = [t for t in state["tracks"] if t["type"] == "audio" and t["clips"]]
            check("subtitle tracks in project", names == ["AI 字幕", "配音字幕"], str(names))
            check("voiceover clip on audio track", any("voiceover" in c["name"] for t in audio for c in t["clips"]))

            out = SAMPLES / "smoke_export.mp4"
            out.unlink(missing_ok=True)
            ex = await run_task(http, "export", {"path": str(out)})
            check("export mp4", ex["state"] == "done" and out.exists() and out.stat().st_size > 100_000,
                  ex.get("error") or ex["result"]["summary"])

            async with ShotcutClient() as sc:
                snap = await sc.call("preview.snapshot", position_sec=3.0, width=640)
            print("    snapshot:", snap["path"])
    finally:
        proc.terminate()
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
