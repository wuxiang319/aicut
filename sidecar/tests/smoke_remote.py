"""End-to-end smoke test against a running AICut/Shotcut instance.

Run (with Shotcut started via scripts\\run-shotcut.ps1 and an empty project):
    uv run python tests/smoke_remote.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aicut_agent.client import ShotcutClient, ShotcutError, load_connection_info  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def clips(state: dict, track: int) -> list[dict]:
    return [c for c in state["tracks"][track]["clips"] if not c.get("blank")]


def find(state: dict, uuid: str) -> dict:
    for t in state["tracks"]:
        for c in t["clips"]:
            if c.get("uuid") == uuid:
                return c
    raise KeyError(uuid)


def main_video(state: dict) -> int:
    return next(t["index"] for t in reversed(state["tracks"]) if t["type"] == "video")


async def security_checks() -> None:
    info = load_connection_info()
    for label, url, headers in [
        ("bad token rejected", f"{info['url']}?token=wrong", None),
        ("browser origin rejected", f"{info['url']}?token={info['token']}", {"Origin": "http://evil.example"}),
    ]:
        try:
            async with websockets.connect(url, additional_headers=headers, open_timeout=5) as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "system.ping"}))
                await asyncio.wait_for(ws.recv(), 5)
            check(label, False, "connection was accepted")
        except (websockets.ConnectionClosed, websockets.InvalidStatus, OSError, asyncio.TimeoutError) as e:
            check(label, True, type(e).__name__)


async def effect_checks(sc: ShotcutClient, clip_uuid: str, video_track: int) -> None:
    """filter.* (undoable filters), effect presets and timeline transitions."""
    from aicut_agent import effects

    catalog = await sc.call("filter.catalog")
    ids = {f["id"] for f in catalog["filters"]}
    needed = {spec["id"] for name in effects.PRESETS for spec in effects.build(name)}
    check("filter.catalog has every preset filter", needed <= ids,
          f"{catalog['count']} filters; missing {sorted(needed - ids)}")

    async def rows(target: dict) -> list[dict]:
        return (await sc.call("filter.list", **target))["filters"]

    target = {"uuid": clip_uuid}
    base = len(await rows(target))
    added = await sc.call("filter.add", **target, id="frei0r.glitch0r", properties={"0": 0.3, "2": "0=0;:0.5=1"})
    listed = await rows(target)
    row = listed[added["index"]]
    check("filter.add", len(listed) == base + 1 and row["id"] == "frei0r.glitch0r"
          and float(row["properties"]["0"]) == 0.3 and row["properties"]["2"].startswith("0=0"),
          f"{row['name']} {row['properties']}")
    await sc.call("filter.set", **target, index=added["index"], properties={"0": 0.9})
    after_set = float((await rows(target))[added["index"]]["properties"]["0"])
    await sc.call("edit.undo")
    after_undo = float((await rows(target))[added["index"]]["properties"]["0"])
    check("filter.set + undo", after_set == 0.9 and after_undo == 0.3, f"{after_set} -> undo {after_undo}")
    await sc.call("edit.undo")
    check("undo filter.add", len(await rows(target)) == base)
    await sc.call("edit.redo")
    check("redo filter.add", len(await rows(target)) == base + 1)
    await sc.call("filter.remove", **target, index=added["index"])
    gone = len(await rows(target)) == base
    await sc.call("edit.undo")
    check("filter.remove + undo", gone and len(await rows(target)) == base + 1)
    await sc.call("filter.remove", **target, index=added["index"])

    before = (await sc.call("edit.history"))["index"]
    specs = effects.build("vintage", 0.7)
    res = await sc.call("edit.batch", label="smoke preset", calls=[
        {"method": "filter.add", "params": {**target, **spec}} for spec in specs])
    check("preset = one undo step", res["index"] == before + 1 and len(await rows(target)) == base + len(specs),
          f"{len(specs)} filters")
    clip = None
    for t in (await sc.call("timeline.state"))["tracks"]:
        clip = next((c for c in t["clips"] if c.get("uuid") == clip_uuid), clip)
    snap = await sc.call("preview.snapshot", position_sec=clip["start"]["sec"] + 1, width=320)
    check("snapshot with preset", Path(snap["path"]).exists(), snap["path"])
    await sc.call("edit.undo")

    track_fx = await sc.call("filter.add", track=video_track, id="lift_gamma_gain",
                             properties={"gain_r": 1.1, "shotcut:filter_version": 1})
    check("track filter via filter.add", any(f["id"] == "lift_gamma_gain" for f in track_fx["filters"]))
    await sc.call("edit.undo")

    start = clip["start"]["sec"]
    tr = await sc.call("timeline.add_transition", uuid=clip_uuid, duration_sec=1, resource="%luma16.pgm",
                       softness=0.3)
    # The clip moved 1 s left: the first second of it is now inside the transition item, the
    # rest of it (and everything after, with ripple) keeps going from the old start.
    t = tr["transition"]
    moved = t["start"]["sec"]
    check("add_transition", abs(moved - (start - 1)) < 0.05 and t.get("resource") == "%luma16.pgm"
          and abs(t["duration"]["sec"] - 1) < 0.05 and abs(tr["clip"]["start"]["sec"] - start) < 0.05,
          f"transition at {moved}, clip at {tr['clip']['start']['sec']}, {t.get('resource')}")
    changed = await sc.call("timeline.set_transition", track=t["track"], clip=t["clip"], resource="")
    check("set_transition", changed.get("resource") == "", str(changed.get("resource")))
    snap = await sc.call("preview.snapshot", position_sec=moved + 0.5, width=320)
    check("snapshot inside transition", Path(snap["path"]).exists(), snap["path"])
    await sc.call("edit.undo")
    await sc.call("edit.undo")
    st = await sc.call("timeline.state")
    back = next(c for tk in st["tracks"] for c in tk["clips"] if c.get("uuid") == clip_uuid)
    check("undo add_transition", abs(back["start"]["sec"] - start) < 0.05
          and not any(c.get("transition") for tk in st["tracks"] for c in tk["clips"]), f"start {back['start']}")


async def main() -> int:
    await security_checks()
    async with ShotcutClient() as sc:
        ping = await sc.call("system.ping")
        check("system.ping", ping.get("app") == "aicut-shotcut", str(ping))
        methods = [m["name"] for m in await sc.call("system.methods")]
        check("system.methods", "timeline.insert" in methods, f"{len(methods)} methods")

        await sc.call("project.new", force=True)
        state = await sc.call("timeline.state")
        check("project.new empties the timeline", not state["tracks"], f"{len(state['tracks'])} tracks")

        a = await sc.call("timeline.insert", path=str(SAMPLES / "clip_a.mp4"))
        check("insert first clip", a["duration"]["frames"] > 0, f"{a['name']} {a['duration']}")
        info = await sc.call("project.info")
        prof = info["profile"]
        check("automatic profile follows first clip",
              prof["width"] == 1280 and prof["height"] == 720 and round(prof["fps"]) == 30, str(prof))

        b = await sc.call("timeline.insert", path=str(SAMPLES / "clip_b.mp4"))
        check("append second clip", b["start"]["frames"] == a["end"]["frames"], f"start {b['start']}")

        img = await sc.call("timeline.insert", path=str(SAMPLES / "still.png"), duration_sec=3)
        check("append image with duration", img["duration"]["frames"] == 90, f"{img['duration']}")

        aud = await sc.call("timeline.insert", path=str(SAMPLES / "tone.wav"), position_sec=1, mode="overwrite")
        state = await sc.call("timeline.state")
        check("audio goes to an audio track",
              state["tracks"][aud["track"]]["type"] == "audio", f"track {aud['track']}")

        first = clips(state, main_video(state))[0]
        split = await sc.call("timeline.split", uuid=first["uuid"], position_sec=4)
        check("split at 4s", split["left"]["duration"]["frames"] == 120, f"left {split['left']['duration']}")

        trimmed = await sc.call("timeline.trim", uuid=split["right"]["uuid"], edge="out", delta_sec=1, ripple=True)
        check("ripple trim out by 1s", trimmed["duration"]["frames"] == 150, f"{trimmed['duration']}")

        faded = await sc.call("timeline.fade", uuid=trimmed["uuid"], in_sec=0.5, out_sec=0.5)
        check("fade in/out", faded.get("fade_in", {}).get("frames") == 15, f"{faded.get('fade_in')}")

        text = await sc.call("timeline.add_text", text="AICut 远程控制测试", position_sec=1, duration_sec=3)
        state = await sc.call("timeline.state")
        check("add_text on overlay track",
              text["track"] != main_video(state) and state["tracks"][text["track"]]["type"] == "video"
              and find(state, text["uuid"]).get("filters", [{}])[0].get("text") == "AICut 远程控制测试",
              f"track {text['track']} of {len(state['tracks'])}")

        moved = await sc.call("timeline.move", uuid=text["uuid"], position_sec=2)
        check("move text clip to 2s", moved["start"]["frames"] == 60, f"{moved['start']}")

        snap = await sc.call("preview.snapshot", position_sec=2.5, width=640)
        check("snapshot", Path(snap["path"]).exists() and snap["width"] == 640, snap["path"])

        hist = await sc.call("edit.history")
        before = hist["index"]
        await sc.call("edit.undo")
        und = await sc.call("timeline.state")
        undone_start = find(und, text["uuid"])["start"]["frames"]
        await sc.call("edit.redo")
        check("undo/redo move", undone_start == 30 and (await sc.call("edit.history"))["index"] == before,
              f"undone start {undone_start}")

        try:
            await sc.call("edit.batch", label="should roll back", calls=[
                {"method": "timeline.fade", "params": {"uuid": trimmed["uuid"], "in": 5}},
                {"method": "timeline.split", "params": {"track": 99, "clip": 0, "position": 10}},
            ])
            check("batch rollback", False, "no error raised")
        except ShotcutError as e:
            st = await sc.call("timeline.state")
            clip = find(st, trimmed["uuid"])
            check("batch rollback", clip.get("fade_in", {}).get("frames") == 15
                  and (await sc.call("edit.history"))["index"] == before, e.message[:80])

        ok_batch = await sc.call("edit.batch", label="AI: two fades", calls=[
            {"method": "timeline.fade", "params": {"uuid": b["uuid"], "in_sec": 0.2}},
            {"method": "timeline.fade", "params": {"uuid": b["uuid"], "out_sec": 0.2}},
        ])
        check("batch is one undo step", ok_batch["index"] == before + 1, f"index {ok_batch['index']}")

        rem = await sc.call("timeline.remove", uuid=img["uuid"])
        check("ripple remove image", rem["ripple"] is True)

        vt = main_video(state)
        added = await sc.call("timeline.add_filter", track=vt, service="qtcrop", name="cropRectangle",
                              properties={"rect": "0 0 1280 600 1", "color": "#ff000000"})
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        names = [f["name"] for f in st["tracks"][vt].get("filters", [])]
        check("track filter added", "cropRectangle" in names, str(added["filters"]))
        idx = next(f["index"] for f in added["filters"] if f["name"] == "cropRectangle")
        removed = await sc.call("timeline.remove_filter", track=vt, index=idx)
        check("track filter removed", all(f["name"] != "cropRectangle" for f in removed["filters"]),
              str(removed["filters"]))

        added = await sc.call("markers.add", markers=[
            {"start_sec": 1, "end_sec": 2, "text": "SMOKE·a", "color": "#e53935"},
            {"start_sec": 3, "text": "SMOKE·b"}])
        listed = (await sc.call("markers.list"))["markers"]
        check("markers added", added["added"] == 2 and sum(m["text"].startswith("SMOKE") for m in listed) == 2,
              str([(m["text"], m["start"]["sec"]) for m in listed]))
        gone = await sc.call("markers.remove", prefix="SMOKE")
        check("markers removed by prefix", gone["removed"] == 2, str(gone))

        await effect_checks(sc, b["uuid"], main_video(state))

        sub = await sc.call("subtitles.import", srt="1\n00:00:01,000 --> 00:00:02,000\n第一句\n", name="SMOKE字幕")
        changed = await sc.call("subtitles.set_item", name=sub["name"], index=0, text="改过的", end_sec=2.5)
        await sc.call("edit.undo")
        undone = (await sc.call("subtitles.list", items=True, name=sub["name"]))["tracks"][0]["list"][0]
        check("subtitles.set_item + undo", changed["text"] == "改过的" and changed["end_sec"] == 2.5
              and undone["text"] == "第一句", f"{changed['text']} -> undo {undone['text']}")
        await sc.call("subtitles.remove_track", name=sub["name"])

        # replace the cues of one span (a re-voiced narration line) in one undo step
        sub = await sc.call("subtitles.import", name="SMOKE解说", srt=(
            "1\n00:00:00,500 --> 00:00:01,000\n前一句\n\n2\n00:00:01,000 --> 00:00:01,800\n旧的上半\n\n"
            "3\n00:00:01,800 --> 00:00:02,600\n旧的下半\n\n4\n00:00:03,000 --> 00:00:03,500\n后一句\n"))

        async def texts():
            tracks = (await sc.call("subtitles.list", items=True))["tracks"]
            return [c["text"] for c in next(t for t in tracks if t["name"] == sub["name"])["list"]]

        rep = await sc.call("subtitles.replace_range", name=sub["name"], from_sec=0.95, to_sec=2.95,
                            items=[{"start_sec": 1.0, "end_sec": 2.2, "text": "新的一行"}])
        replaced = await texts()
        await sc.call("edit.undo")
        restored = await texts()
        check("subtitles.replace_range + undo",
              (rep["removed"], rep["added"]) == (2, 1) and replaced == ["前一句", "新的一行", "后一句"]
              and restored == ["前一句", "旧的上半", "旧的下半", "后一句"], f"{replaced} -> undo {restored}")
        # kept: the saved project must contain it (edits reach the feed filter on a timer)
        await sc.call("subtitles.set_item", name=sub["name"], index=0, text="保存前刚改")

        try:
            await sc.call("timeline.split", uuid=b["uuid"], position=0)
            check("invalid split reports error", False)
        except ShotcutError as e:
            check("invalid split reports error", e.code == -32000, e.message[:70])

        out = SAMPLES / "smoke_project.mlt"
        saved = await sc.call("project.save", path=str(out))
        check("project.save", out.exists() and not saved["modified"], saved["file"])
        xml = out.read_text(encoding="utf-8")
        check("saved project keeps a just-edited subtitle", "保存前刚改" in xml and "后一句" in xml)

        await sc.call("timeline.fade", uuid=b["uuid"], in_sec=0.3)
        try:
            await sc.call("project.open", path=str(out))
            check("project.open refuses to drop unsaved changes", False, "no error raised")
        except ShotcutError as e:
            check("project.open refuses to drop unsaved changes", "unsaved" in e.message, e.message[:60])
        await sc.call("edit.undo")

        events = 0
        while not sc.events.empty():
            sc.events.get_nowait()
            events += 1
        check("edit events pushed", events > 0, f"{events} events")

        final = await sc.call("timeline.state", blanks=False, verbose=False)
        print(json.dumps(final, ensure_ascii=False, indent=1)[:1500])

        await sc.call("project.new", force=True, profile={"width": 1080, "height": 1920, "fps": 30})
        # a landscape video as the first clip must not replace the project's own video mode
        await sc.call("timeline.insert", path=str(SAMPLES / "clip_a.mp4"))
        prof = (await sc.call("project.info"))["profile"]
        check("project.new with a portrait profile", (prof["width"], prof["height"], round(prof["fps"])) == (1080, 1920, 30),
              str(prof))
        await sc.call("project.new", force=True)
        await sc.call("timeline.insert", path=str(SAMPLES / "clip_a.mp4"))
        auto = (await sc.call("project.info"))["profile"]
        check("automatic video mode still follows the first clip", (auto["width"], auto["height"]) != (1080, 1920),
              f"{auto['width']}x{auto['height']}")
        await sc.call("project.new", force=True)

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
