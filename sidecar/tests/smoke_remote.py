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

        try:
            await sc.call("timeline.split", uuid=b["uuid"], position=0)
            check("invalid split reports error", False)
        except ShotcutError as e:
            check("invalid split reports error", e.code == -32000, e.message[:70])

        out = SAMPLES / "smoke_project.mlt"
        saved = await sc.call("project.save", path=str(out))
        check("project.save", out.exists() and not saved["modified"], saved["file"])

        events = 0
        while not sc.events.empty():
            sc.events.get_nowait()
            events += 1
        check("edit events pushed", events > 0, f"{events} events")

        final = await sc.call("timeline.state", blanks=False, verbose=False)
        print(json.dumps(final, ensure_ascii=False, indent=1)[:1500])

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
