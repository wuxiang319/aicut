"""AI 助手 effects scenarios with the configured LLM, against a running AICut/Shotcut.
Clears the current project.

    uv run python tests/smoke_chat_effects.py <image1> <image2> <image3> [out_dir]

1. one photo: vintage look + slow zoom, snapshot, export_frame to <out_dir>/photo-fx.jpg
2. a 3-photo slideshow with wipe transitions, pans and a flash at the start
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_chat import PORT, TOKEN, turn  # noqa: E402


def tools(events: list) -> list[str]:
    return [e["name"] for e in events if e["type"] == "tool_call"]


async def main() -> int:
    images = [Path(p) for p in sys.argv[1:4]]
    out = Path(sys.argv[4]) if len(sys.argv) > 4 else Path(os.environ["TEMP"]) / "aicut-fx"
    out.mkdir(parents=True, exist_ok=True)
    exported = out / "photo-fx.jpg"
    exported.unlink(missing_ok=True)
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    checks: list[tuple[str, bool]] = []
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
                                   f"把这张照片放到时间线上，时长 5 秒：{images[0]}。做成复古胶片风格，再加一个缓慢推近的动画，"
                                   f"截一帧给我看，最后把效果图导出到 {exported}", True, 0)
            names = tools(ev)
            checks.append(("photo: add_effect used", names.count("add_effect") >= 1))
            checks.append(("photo: snapshot", "snapshot" in names))
            checks.append(("photo: exported", exported.exists() and exported.stat().st_size > 10000))
            async with ShotcutClient() as sc:
                state = await sc.call("timeline.state", blanks=False)
            fx = [f["name"] for t in state["tracks"] for c in t["clips"] for f in c.get("filters", [])]
            checks.append(("photo: vintage + motion filters on the clip",
                           "sepia" in fx and "affineSizePosition" in fx))
            print("filters:", fx)

            sid = (await http.post("/chat/sessions")).json()["session"]
            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
            after, ev = await turn(http, sid,
                                   "用这 3 张照片做一个短视频，每张 3 秒，按顺序：" + "，".join(map(str, images))
                                   + "。相邻照片之间加 0.8 秒的随机擦除转场，每张照片加不同方向的平移动画，"
                                     "第一张开头加一下闪白。做完截几帧检查一下。", True, 0)
            names = tools(ev)
            checks.append(("slideshow: add_transition", "add_transition" in names))
            checks.append(("slideshow: add_effect", "add_effect" in names))
            async with ShotcutClient() as sc:
                state = await sc.call("timeline.state", blanks=False)
            items = [c for t in state["tracks"] if t["type"] == "video" for c in t["clips"]]
            transitions = [c for c in items if c.get("transition")]
            photos = [c for c in items if not c.get("transition")]
            checks.append(("slideshow: 2 transitions", len(transitions) == 2))
            checks.append(("slideshow: motion on every photo",
                           len(photos) == 3 and all(any(f["name"] == "affineSizePosition"
                                                        for f in c.get("filters", [])) for c in photos)))
            print("items:", [(c["name"], [f["name"] for f in c.get("filters", [])]) for c in items])
            checks.append(("no errors", not any(e["type"] == "error" for e in ev)))
    finally:
        proc.terminate()
    for name, ok in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
