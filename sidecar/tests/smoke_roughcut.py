"""智能粗剪 + 模板 against a running AICut (REPLACES the open project; uses the local Whisper).
Needs samples/retakes_zh.mp4 (tests/make_retake_sample.py).

    uv run python tests/smoke_roughcut.py
"""
import asyncio
import json
import sys
from pathlib import Path

from aicut_agent import mcp_server as m
from aicut_agent.client import ShotcutClient

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
VIDEO = SAMPLES / "retakes_zh.mp4"
SCRIPT = json.loads((SAMPLES / "retakes_zh.json").read_text(encoding="utf-8"))["script"]
checks: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), str(detail)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


async def setup(sc):
    await sc.call("project.new", force=True, profile={"width": 1280, "height": 720, "fps": 30})
    v = await sc.call("timeline.insert", path=str(VIDEO))
    t = await sc.call("timeline.add_text", text="字幕条", position_sec=20, duration_sec=2)
    await sc.call("markers.add", markers=[{"start_sec": 25, "text": "SMOKE·m"}])
    await sc.call("player.pause")
    return v, t


async def duration(sc):
    return (await sc.call("project.info"))["duration"]["sec"]


async def run_task(name, **kw):
    r = json.loads(await getattr(m, name)(**kw, wait_sec=900))
    if r["state"] != "done":
        print(r.get("error"))
    return r


async def main() -> int:
    async with ShotcutClient() as sc:
        v, t = await setup(sc)
        d0 = await duration(sc)
        r = await sc.call("timeline.remove_ranges", ranges=[{"start_sec": 1, "end_sec": 2}, {"start_sec": 10, "end_sec": 12.5}])
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        text_clip = next(c for tr in st["tracks"] for c in tr["clips"] if c["uuid"] == t["uuid"])
        mk = next(x for x in (await sc.call("markers.list"))["markers"] if x["text"] == "SMOKE·m")
        check("remove_ranges shortens every track", abs(r["duration"]["sec"] - (d0 - 3.5)) < 0.05
              and abs(text_clip["start"]["sec"] - 16.5) < 0.05, f"{d0} -> {r['duration']['sec']}, text at {text_clip['start']['sec']}")
        check("remove_ranges moves markers", abs(mk["start"]["sec"] - 21.5) < 0.05, mk["start"])
        await sc.call("edit.undo")
        check("remove_ranges undo", abs(await duration(sc) - d0) < 0.05)

    r = await run_task("rough_cut", mode="silence", dry_run=True, remove_fillers=False)
    async with ShotcutClient() as sc:
        marks = [x for x in (await sc.call("markers.list"))["markers"] if x["text"].startswith("AI粗剪")]
        check("silence dry run marks, does not cut", r["state"] == "done" and len(marks) >= 4 and abs(await duration(sc) - d0) < 0.05,
              f"{len(marks)} marks")
    r = await run_task("rough_cut", mode="silence", remove_fillers=False)
    async with ShotcutClient() as sc:
        d1 = await duration(sc)
        removed = (r.get("result") or {}).get("removed_sec", 0)
        # Edge TTS adds ~1 s of its own silence after each line, so the sample has ~18 s of pauses
        check("silence cut", r["state"] == "done" and 12 < removed < 21 and abs(d0 - removed - d1) < 0.1,
              f"{d0} -> {d1}, removed {removed}")
        check("dry-run markers removed", not [x for x in (await sc.call("markers.list"))["markers"] if x["text"].startswith("AI粗剪")])
        await sc.call("edit.undo")
        check("silence cut undo", abs(await duration(sc) - d0) < 0.05)

    r = await run_task("rough_cut", mode="retakes")
    res = r.get("result") or {}
    print(res.get("summary"))
    whys = sorted(x["why"] for x in res.get("retakes", []))
    check("retakes: retake and false start dropped", whys == ["说了一半", "重说"], whys)
    async with ShotcutClient() as sc:
        d2 = await duration(sc)
        await sc.call("edit.undo")

    r = await run_task("rough_cut", mode="script", script=SCRIPT)
    res = r.get("result") or {}
    print(res.get("summary"))
    check("script: off-script remark dropped", any("灯" in u for u in res.get("unmatched", [])), res.get("unmatched"))
    check("script: no script line missing", res.get("missing") == [], res.get("missing"))
    async with ShotcutClient() as sc:
        d3 = await duration(sc)
        check("script cut shorter than retakes cut", d3 < d2 < d0, f"{d0} / {d2} / {d3}")
        await sc.call("edit.undo")

        # templates on the real editor
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        vid = next(c for tr in st["tracks"] for c in tr["clips"] if c["resource"].endswith("retakes_zh.mp4"))
        await m.apply_template("复古回忆", clip_uuids=[vid["uuid"]])
        names = [f["name"] for f in (await sc.call("filter.list", uuid=vid["uuid"]))["filters"]]
        check("template effects applied", len(names) >= 3, names)
        await m.save_template("SMOKE复古", from_clip_uuid=vid["uuid"])
        await sc.call("edit.undo")
        await m.apply_template("SMOKE复古", clip_uuids=[vid["uuid"]])
        again = [f["name"] for f in (await sc.call("filter.list", uuid=vid["uuid"]))["filters"]]
        check("saved-from-clip template reproduces the filters", again == names, again)
        title = json.loads(await m.apply_template("简约片头", title="冒烟测试"))
        snap = await sc.call("preview.snapshot", position_sec=1.5, width=640)
        check("title template", title.get("text") == "冒烟测试", snap["path"])
        await sc.call("subtitles.import", srt="1\n00:00:01,000 --> 00:00:03,000\n测试字幕\n", name="SMOKE字幕")
        sub = json.loads(await m.apply_template("抖音黄字"))
        check("subtitle style template", sub.get("subtitle_track") == "SMOKE字幕")
        await m.delete_template("SMOKE复古")
        await sc.call("project.new", force=True)
    failed = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


sys.exit(asyncio.run(main()))
