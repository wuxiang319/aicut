"""录音 -> GPU 转写 -> 大模型总结 on this PC (real speakers loopback, GPU Whisper, configured LLM).
    uv run python tests/smoke_meeting.py [--no-llm]
Speaks a short mixed Chinese / English "meeting" through the speakers (edge TTS), records the system sound,
then runs the ``meeting_notes`` flow on the recording."""
import asyncio
import sys
import tempfile
import time
import winsound
from pathlib import Path

from aicut_agent import meeting, recorder
from aicut_agent.ai import tts
from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.config import Config
from aicut_agent.tasks import TaskContext

CFG = Config()
FF, ENV = find_ffmpeg(CFG)
checks: list[bool] = []

SCRIPT = [
    "大家好，今天的周会主要讨论三件事。第一，下个季度的预算；第二，Kubernetes 集群的迁移计划；第三，新员工的入职培训。",
    "首先说预算。财务部要求我们在十月十五号之前提交最终方案，目前的预算是一百二十万，大概需要再压缩百分之十。",
    "关于迁移，张伟负责在这个月底前完成 staging 环境的 migration，上线时间定在十一月二十号，大家有没有问题？",
    "最后是培训。李娜会在下周三准备 onboarding 文档，请大家把 feedback 发给她。今天的会议就到这里，谢谢。",
]


def check(name: str, ok: bool, detail: object = "") -> None:
    checks.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


class Ctx(TaskContext):  # prints progress instead of reporting to a task
    def __init__(self) -> None:
        pass

    def progress(self, pct: float, msg: str = "") -> None:
        print(f"  [{pct:5.1f}%] {msg}", flush=True)


async def speak(tmp: Path) -> Path:
    parts = []
    for i, line in enumerate(SCRIPT):
        p = tmp / f"s{i}.wav"
        await tts.synthesize_to_wav(CFG, "edge", line, CFG.get("tts", "edge_voice"), 0, p)
        parts.append(p)
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    out = tmp / "meeting.wav"
    import subprocess

    subprocess.run([FF, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-ar", "44100", "-ac", "2",
                    str(out)], env=ENV, check=True)
    return out


async def main() -> int:
    use_llm = "--no-llm" not in sys.argv
    with tempfile.TemporaryDirectory(prefix="aicut-meet-") as d:
        tmp = Path(d)
        wav = await speak(tmp)
        print("speech:", wav, flush=True)
        st = recorder.start(CFG, mode="audio", mic="default", system=True, title="smoke-meeting", output_dir=str(tmp / "out"))
        check("recording", st["state"] == "recording")
        time.sleep(1.0)
        winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC)
        dur = float(__import__("subprocess").run([FF.replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries", "format=duration",
                                                  "-of", "csv=p=0", str(wav)], capture_output=True, text=True, env=ENV).stdout)
        time.sleep(dur + 1.5)
        recorder.command("stop")
        final = {}
        for _ in range(120):
            final = recorder.status()
            if final.get("state") == "done" or final.get("outputs", {}).get("media"):
                break
            time.sleep(1)
        out = final.get("outputs") or (final.get("last") or {}).get("outputs") or {}
        folder = Path(out["folder"])
        print("recorded:", out.get("media"), out.get("duration"), flush=True)

        t0 = time.time()
        res = await meeting.run(Ctx(), CFG, None, source=str(folder), language="zh_en", summarize_it=use_llm,
                                templates=["minutes", "todo"] if use_llm else None, context="周会；参会者：张伟、李娜")
        print(res["summary"], flush=True)
        print(f"took {time.time() - t0:.0f}s", flush=True)
        txt = (folder / "转写.txt").read_text(encoding="utf-8")
        print("----- 转写.txt\n" + txt, flush=True)
        check("transcript has the system voice labelled 对方", "对方" in txt, "")
        check("heard key words", sum(k in txt for k in ("预算", "迁移", "培训", "Kubernetes", "staging")) >= 3)
        check("srt written", (folder / "转写.srt").exists())
        if use_llm:
            for name in ("会议纪要.md", "待办事项.md"):
                f = folder / name
                check(f"{name} written", f.exists() and f.stat().st_size > 100)
                if f.exists():
                    print(f"----- {name}\n" + f.read_text(encoding="utf-8"), flush=True)
            check("no summary failure", not res["notes"], res["notes"])
    return 0 if all(checks) else 1


sys.exit(asyncio.run(main()))
