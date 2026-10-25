"""Creates samples/retakes_zh.mp4 for 智能粗剪: a talking-head stand-in (test pattern + Edge TTS)
with long pauses, a sentence said twice, a false start and an off-script remark.

    uv run python tests/make_retake_sample.py

Spoken lines, with the pause after each (s):
"""

import asyncio
import json
import subprocess
import tempfile
from pathlib import Path

import edge_tts

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
LINES = [("大家好，今天我们来聊聊剪辑。", 1.6),      # take 1 (dropped)
         ("大家好，今天我们来聊一聊剪辑。", 0.4),    # take 2 (kept)
         ("首先", 1.2),                              # false start
         ("首先要准备好拍摄的素材。", 2.0),
         ("然后打开软件，把素材拖进时间线。", 0.3),
         ("哎这个灯是不是太亮了。", 1.5),             # not in the script
         ("最后导出视频就可以了。", 1.0)]
SCRIPT = "大家好，今天我们来聊一聊剪辑。首先要准备好拍摄的素材。然后打开软件，把素材拖进时间线。最后导出视频就可以了。"


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        parts = []
        for n, (text, pause) in enumerate(LINES):
            mp3 = Path(tmp) / f"{n}.mp3"
            await edge_tts.Communicate(text, "zh-CN-YunxiNeural").save(str(mp3))
            wav = Path(tmp) / f"{n}.wav"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(mp3), "-af",
                            f"apad=pad_dur={pause}", "-ar", "48000", "-ac", "2", str(wav)], check=True)
            parts.append(wav)
        lst = Path(tmp) / "list.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        audio = Path(tmp) / "all.wav"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", str(audio)], check=True)
        # 0.8 s of silence before the first word
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                        "-i", str(audio), "-af", "adelay=800|800", "-shortest", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(SAMPLES / "retakes_zh.mp4")], check=True)
    (SAMPLES / "retakes_zh.json").write_text(json.dumps({"script": SCRIPT, "lines": LINES}, ensure_ascii=False),
                                              encoding="utf-8")
    print(SAMPLES / "retakes_zh.mp4")


if __name__ == "__main__":
    asyncio.run(main())
