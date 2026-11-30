"""Dev runner for the animation video tasks without the AICut window (plan, AI shots) - or the whole task when
AICut is running (it needs the editor for the project).

    sidecar\\.venv\\Scripts\\python.exe scripts\\anim_dev.py plan params.json
    sidecar\\.venv\\Scripts\\python.exe scripts\\anim_dev.py video params.json      (AICut must be running)
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar" / "src"))

from aicut_agent import logs  # noqa: E402
from aicut_agent.config import Config  # noqa: E402
from aicut_agent.tasks import Task, TaskContext  # noqa: E402


class Ctx(TaskContext):
    def __init__(self):
        super().__init__(Task(id="dev", name="dev"))
        self.t0 = time.time()
        self.last = ""

    def progress(self, value: float, message: str | None = None) -> None:
        if message and message != self.last:
            print(f"[{time.time() - self.t0:6.1f}s {value:5.1f}%] {message}", flush=True)
            self.last = message


async def main() -> None:
    logs.setup("aicut-anim-dev")
    what, params = sys.argv[1], json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
    cfg = Config()
    ctx = Ctx()
    if what == "plan":
        from aicut_agent.animvideo.pipeline import anim_plan

        r = await anim_plan(ctx, cfg, None, **params)
        print(r["summary"])
        print(r["text"])
        print("folder:", r["folder"])
    else:
        from aicut_agent.animvideo.pipeline import anim_video
        from aicut_agent.client import ShotcutClient

        async with ShotcutClient(timeout=600) as sc:
            r = await anim_video(ctx, cfg, sc, **params)
        print(r["summary"])


if __name__ == "__main__":
    asyncio.run(main())
