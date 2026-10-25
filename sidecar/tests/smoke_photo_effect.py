"""图片特效 task end to end (preview, image, GIF) via the MCP tool functions, against a running
AICut. REPLACES the open project.

    uv run python tests/smoke_photo_effect.py <photo> <out_dir>
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent import mcp_server as m


async def main() -> int:
    photo, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    ok = True
    runs = [("preview", ["cinematic"], None), ("image", ["vintage"], out / "fx.jpg"),
            ("gif", ["glitch_burst", "ken_burns_in"], out / "fx.gif")]
    for output, presets, path in runs:
        r = json.loads(await m.make_photo_effect(photo, presets, output=output, path=str(path) if path else None,
                                                 duration_sec=3, discard_unsaved=True, wait_sec=600))
        res = r.get("result") or {}
        produced = res.get("preview") or res.get("path")
        good = r["state"] == "done" and produced and Path(produced).exists() and Path(produced).stat().st_size > 5000
        ok &= bool(good)
        print(f"[{'PASS' if good else 'FAIL'}] {output} {presets}: {produced} {r.get('error') or ''}")
        if res.get("summary"):
            print("   ", res["summary"].replace("\n", " | "))
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
