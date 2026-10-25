"""在线素材 against the real APIs (needs the keys in AI 设置 > 在线素材; no AICut needed):
search every kind, build the contact sheets, download one small item per kind, check the notes.

    uv run python tests/smoke_stock.py [out_dir]
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent import stock
from aicut_agent.config import Config

CASES = [("video", "sunset beach", "landscape", None), ("image", "mountain lake", "portrait", None),
         ("music", "calm piano", None, None), ("music", "upbeat acoustic", None, "jamendo"),
         ("sfx", "whoosh", None, None)]


async def main() -> int:
    cfg = Config()
    ok = True
    for kind, query, orient, provider in CASES:
        res = await stock.search(cfg, query, kind, orientation=orient, count=8, provider=provider)
        items = res["items"]
        by = {p: sum(it["provider"] == p for it in items) for p in res["providers"]}
        good = len(items) >= 4 and all(stock.matches(it, orient, None, None) for it in items)
        print(f"[{'PASS' if good else 'FAIL'}] search {kind} '{query}': {len(items)} items {by} notes={res['notes']}")
        ok &= good
        sheet = await stock.contact_sheet(cfg, items)
        print("    sheet", sheet, sheet and sheet.stat().st_size)
        ok &= bool(sheet and sheet.stat().st_size > 5000)
        # smallest download: sd video / sd image / the mp3
        target = min(items, key=lambda it: (it.get("duration") or 0)) if kind in ("music", "sfx") else items[0]
        got = await stock.download(cfg, target["id"], "sd")
        note = json.loads(Path(got["path"] + ".json").read_text(encoding="utf-8"))
        size = Path(got["path"]).stat().st_size
        good = size > 10_000 and bool(note["license"]) and bool(note["page_url"])
        print(f"[{'PASS' if good else 'FAIL'}] download {target['id']}: {Path(got['path']).name} "
              f"{size / 1e6:.1f} MB {got['file'].get('width')}x{got['file'].get('height')} | {got['credit']}")
        ok &= good
        again = await stock.download(cfg, target["id"], "sd")
        ok &= again["cached"]
        fetched = await stock.get_item(cfg, target["id"])
        ok &= fetched["id"] == target["id"]
    lib = stock.music_tracks(cfg)
    print("music in library:", len(lib))
    print("STOCK", "PASS" if ok else "FAIL")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
