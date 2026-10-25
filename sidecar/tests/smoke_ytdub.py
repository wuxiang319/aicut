"""YouTube 中文配音 end to end without AICut (real download, Whisper, LLM, TTS, ffmpeg).
    uv run python tests/smoke_ytdub.py <youtube url | local video> [--out DIR] [--no-intro]
Prints the progress, the result summary and checks the deliverables."""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from aicut_agent.config import Config
from aicut_agent.ytdub import youtube_dub


class Ctx:
    def __init__(self):
        self.t0 = time.time()
        self.last = ""

    def progress(self, value, message=None):
        if message and message[:12] != self.last[:12]:
            print(f"{time.time() - self.t0:7.1f}s {value:5.0f}  {message}", flush=True)
        self.last = message or self.last


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-intro", action="store_true")
    a = ap.parse_args()
    r = await youtube_dub(Ctx(), Config(), None, url=a.url, output_dir=a.out, intro=not a.no_intro)
    print("\n" + r["summary"])
    folder = Path(r["folder"])
    checks = []

    def check(name, ok, detail=""):
        checks.append(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")

    check("output exists", Path(r["output"]).exists(), r["output"])
    for f in ("raw_video.mp4", "groundtruth_sentence_anchors.json", "script_structured.json", "master_voiceover.wav",
              "subtitles.srt", "gate_report.json", "qa_report.json"):
        check(f"file {f}", (folder / f).exists())
    qa = r["qa"]
    check("no QA problems", not qa["problems"], qa["problems"])
    check("drift avg < 1.5 s", r["drift"]["avg"] < 1.5, r["drift"])
    srt = (folder / "subtitles.srt").read_text(encoding="utf-8")
    blocks = [b.split("\n")[2:] for b in srt.strip().split("\n\n")]
    check("subtitles <= 2 lines", all(len(b) <= 2 for b in blocks), f"{len(blocks)} cues")
    print("frames:", json.dumps(qa["frames"], ensure_ascii=False))
    return 0 if all(checks) else 1


sys.exit(asyncio.run(main()))
