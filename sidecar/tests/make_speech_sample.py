"""Creates samples/speech_zh.mp4: a test-pattern video with Chinese narration (Edge TTS).

    uv run python tests/make_speech_sample.py
"""

import asyncio
import subprocess
from pathlib import Path

import edge_tts

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
TEXT = ("大家好，欢迎使用 AICut。这是一段用来测试语音识别的中文旁白。"
        "我们会把时间线上的声音转成字幕，然后自动放到画面下方。"
        "如果你能看到这几行字，说明本地显卡上的 Whisper 已经正常工作了。")


async def main() -> None:
    mp3 = SAMPLES / "speech_zh.mp3"
    await edge_tts.Communicate(TEXT, "zh-CN-YunxiNeural").save(str(mp3))
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-i", str(mp3), "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(SAMPLES / "speech_zh.mp4")], check=True)
    mp3.unlink()
    print(SAMPLES / "speech_zh.mp4")


if __name__ == "__main__":
    asyncio.run(main())
