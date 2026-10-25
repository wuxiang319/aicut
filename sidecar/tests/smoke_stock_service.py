"""在线素材 panel back end over HTTP (the calls StockDock makes), against a running AICut
(REPLACES the open project): search with thumbnails and labels (Chinese query is translated),
preview (HD on an empty timeline), download + to_timeline at the end and at the playhead.

    uv run python tests/smoke_stock_service.py
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx

from aicut_agent.client import ShotcutClient

PORT, TOKEN = 47899, "stock-test"


async def main() -> int:
    env = {**os.environ, "AICUT_SERVICE_PORT": str(PORT), "AICUT_SERVICE_TOKEN": TOKEN}
    proc = subprocess.Popen([str(Path(sys.executable).parent / "aicut-service.exe")], env=env)
    checks: list[tuple[str, bool, str]] = []
    try:
        async with ShotcutClient() as sc:
            await sc.call("project.new", force=True)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=600,
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            for _ in range(40):
                try:
                    await http.get("/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            r = (await http.get("/stock/search", params={"q": "海边日落", "kind": "video", "orientation": "landscape",
                                                          "count": 12})).json()
            items = r.get("items", [])
            checks.append(("search: Chinese query translated", r.get("translated_from") == "海边日落", r.get("query", "")))
            checks.append(("search: 12 items with thumbs and labels",
                           len(items) == 12 and all(Path(i["thumb_path"]).exists() and i["label"] for i in items),
                           f"{len(items)} items"))
            first, second = items[0], items[1]

            p = (await http.post("/stock/preview", json={"id": first["id"], "hd": True})).json()
            checks.append(("preview hd on empty timeline downloads the HD file",
                           "stock" in p["path"] and Path(p["path"]).exists(), p["path"]))
            d = (await http.post("/stock/download", json={"id": first["id"], "to_timeline": True})).json()
            checks.append(("download + to_timeline (end)", bool(d.get("clip", {}).get("uuid")) and d["cached"],
                           f"cached={d.get('cached')} clip={d.get('clip', {}).get('start')}"))
            async with ShotcutClient() as sc:
                await sc.call("player.pause")  # the first clip may be playing
                await sc.call("player.seek", position_sec=2)
            d2 = (await http.post("/stock/download", json={"id": second["id"], "to_timeline": True,
                                                            "at": "playhead"})).json()
            checks.append(("download + to_timeline (playhead)",
                           abs(d2.get("clip", {}).get("start", {}).get("sec", -1) - 2) < 0.1, str(d2.get("clip", {}).get("start"))))
            lp = (await http.post("/stock/preview", json={"id": second["id"]})).json()
            checks.append(("low-res preview", "previews" in lp.get("path", ""), lp.get("path", "")))

            r = (await http.get("/stock/search", params={"q": "lofi", "kind": "music", "count": 8,
                                                          "commercial_ok": "1"})).json()
            provs = {i["provider"] for i in r["items"]}
            checks.append(("music search: commercial only",
                           all("NC" not in i["license"] for i in r["items"]) and bool(r["items"]), f"{provs} {r['notes']}"))
            again = (await http.get("/stock/search", params={"q": "海边日落", "kind": "video", "orientation": "landscape",
                                                              "count": 12})).json()
            checks.append(("search marks downloaded items", any(i["downloaded"] for i in again["items"]), ""))
            bad = await http.post("/stock/download", json={"id": "pexels-music-1"})
            checks.append(("bad id -> 400 with a message", bad.status_code == 400 and "id" in bad.json()["error"], ""))
            async with ShotcutClient() as sc:
                await sc.call("project.new", force=True)
    finally:
        proc.terminate()
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
