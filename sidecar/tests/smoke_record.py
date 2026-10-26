"""录音 / 录屏 end to end on this PC (real microphone, speakers loopback, screen): no AICut needed.
    uv run python tests/smoke_record.py [audio|screen|both]
Plays a tone through the speakers, records, pauses once, stops and checks the files."""
import json
import subprocess
import sys
import tempfile
import time
import winsound
from pathlib import Path

from aicut_agent import recorder
from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.commentary.media import loudness
from aicut_agent.config import Config

import asyncio

CFG = Config()
FF, ENV = find_ffmpeg(CFG)
checks: list[bool] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    checks.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


def probe(path: Path) -> dict:
    out = subprocess.run([FF.replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
                          "-of", "json", str(path)], capture_output=True, text=True, env=ENV).stdout
    return json.loads(out)


def run(mode: str, tmp: Path) -> None:
    tone = tmp / "tone.wav"
    subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-ar", "44100", "-ac", "2", str(tone)],
                   env=ENV, check=True)
    print(f"--- {mode}", flush=True)
    t0 = time.monotonic()
    st = recorder.start(CFG, mode=mode, mic="default", system=True, title=f"smoke-{mode}", output_dir=str(tmp / "out"))
    print("started:", st["state"], st.get("sources"), flush=True)
    check("worker recording", st["state"] == "recording")
    time.sleep(1.5)
    winsound.PlaySound(str(tone), winsound.SND_FILENAME | winsound.SND_ASYNC)  # 3 s tone from the speakers
    time.sleep(2.0)
    seen = recorder.status()
    print("status:", seen["state"], seen["elapsed"], seen["levels"], flush=True)
    check("system level seen while the tone plays", seen["levels"]["system"] > -60, seen["levels"])
    recorder.command("pause")
    time.sleep(1.5)
    check("paused", recorder.status()["state"] == "paused")
    recorder.command("resume")
    time.sleep(2.5)
    try:
        recorder.command("stop")
    except recorder.RecorderError:
        st = recorder.status()
        print("STATUS WHEN STOP FAILED:", json.dumps(st, ensure_ascii=False)[:600])
        for log in (tmp / "out").glob("*/worker.log"):
            print(log.read_text(encoding="utf-8")[-1500:])
        raise
    final = {}
    for _ in range(120):
        final = recorder.status()
        if final["state"] in ("done", "error") or final.get("outputs", {}).get("media"):
            break
        time.sleep(1)
    if final.get("state") == "idle":
        final = final.get("last") or final
    print("final:", json.dumps({k: final.get(k) for k in ("state", "outputs", "warnings", "error")}, ensure_ascii=False)[:600], flush=True)
    check("done", final.get("state") == "done", final.get("error"))
    out = final.get("outputs", {})
    media = Path(out.get("media", "x"))
    check("deliverable exists", media.exists(), media)
    wall = time.monotonic() - t0
    info = probe(media)
    dur = float(info["format"]["duration"])
    # 1.5 + 2 + 2.5 s of test steps, plus what the worker recorded while start() was still returning
    check("duration without the pause", abs(dur - float(out["duration"])) < 0.6 and 5.5 < dur < 9.5,
          f"{dur:.1f}s (worker says {out['duration']}, wall {wall:.1f})")
    kinds = [s["codec_type"] for s in info["streams"]]
    check("has audio", "audio" in kinds, kinds)
    if mode == "screen":
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        check("has video", True, f"{v['codec_name']} {v.get('width')}x{v.get('height')}")
    folder = Path(out["folder"])
    sysf = folder / "system_16k.wav"
    check("system track exists", sysf.exists())
    if sysf.exists():
        lufs = asyncio.run(loudness(CFG, sysf))
        check("system track has the tone", lufs is not None and lufs > -45, lufs)
    check("mic track exists", (folder / "mic_16k.wav").exists())
    check("raw parts cleaned up", not (folder / "raw").exists())


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    print("devices:", json.dumps(recorder.list_audio_devices(), ensure_ascii=False)[:300])
    print("monitors:", recorder.list_monitors())
    with tempfile.TemporaryDirectory(prefix="aicut-rec-") as d:
        for mode in (["audio", "screen"] if which == "both" else [which]):
            run(mode, Path(d))
    return 0 if all(checks) else 1


sys.exit(main())
