"""重配解说句 end to end on a project made by the commentary pipeline (opens it, changes line 3
through the AI tool, checks the narration clip and the subtitles, undoes, checks both are back).
Uses the TTS configured for that commentary. report.json is restored afterwards.

    uv run python tests/smoke_revoice.py <commentary project .mlt>
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent import mcp_server as m
from aicut_agent.client import ShotcutClient
from aicut_agent.commentary.revoice import _norm, layout, line_cues


async def cues_of(sc, start: float, slot: float) -> str:
    subs = await sc.call("subtitles.list", items=True)
    track = next(t for t in subs["tracks"] if t["name"] == "解说字幕")
    return "".join(c["text"] for c in line_cues(start, slot, track["list"]))


async def clip_at(sc, start: float) -> str | None:
    st = await sc.call("timeline.state", blanks=False)
    track = next(t for t in st["tracks"] if t["name"] == "解说")
    clip = next((c for c in track["clips"] if abs(c["start"]["sec"] - start) < 0.15), None)
    return Path(clip["resource"]).name if clip else None


async def run(project: Path, report: dict) -> bool:
    async with ShotcutClient() as sc:
        await sc.call("project.open", path=str(project), force=True)
        await asyncio.sleep(3)
        fps = float((await sc.call("project.info"))["profile"]["fps"])
        narr = [x for x in layout(report["units"], fps) if x[0]["kind"] == "narr"]
        u, start, slot = narr[2]
        before_text = await cues_of(sc, start, slot)
    old_name = Path(u["audio"]).name
    print("line 3:", u["text"], "| cues:", before_text)
    ok = _norm(before_text) == _norm(u["text"])
    new_text = sys.argv[2] if len(sys.argv) > 2 else "这句是重配测试，字幕也换了。"
    r = json.loads(await m.revoice_commentary([{"line": 3, "text": new_text}], wait_sec=300))
    print(r["state"], r.get("error"), (r.get("result") or {}).get("summary"))
    ok &= r["state"] == "done" and r["result"]["revoiced"] == 1
    if not ok:
        return False
    async with ShotcutClient() as sc:
        now = await clip_at(sc, start)
        cues = await cues_of(sc, start, slot)
        print("old", old_name, "now", now, "| cues:", cues)
        ok &= now is not None and now != old_name and _norm(cues) == _norm(new_text)
        await sc.call("edit.undo", steps=2)
        after = await clip_at(sc, start)
        cues2 = await cues_of(sc, start, slot)
        print("after undo:", after, "| cues:", cues2)
        ok &= after == old_name and cues2 == before_text
        await sc.call("project.new", force=True)
    return ok


async def main() -> int:
    project = Path(sys.argv[1])
    report_path = project.parent / "report.json"
    original = report_path.read_text(encoding="utf-8")
    try:
        ok = await run(project, json.loads(original))
    finally:
        report_path.write_text(original, encoding="utf-8")  # the tool records the new text there
    print("REVOICE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
