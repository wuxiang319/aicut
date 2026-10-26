"""Speech recognition: local faster-whisper (GPU) or an OpenAI-compatible API."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from .audio import split_wav, wav_duration
from .llm import OpenAICompat

Progress = Callable[[float, str], None]
WORKER = Path(__file__).with_name("whisper_worker.py")


async def transcribe_local(cfg: Config, audio: Path, language: str | None,
                           progress: Progress, word_timestamps: bool = False,
                           model: str | None = None, vad_filter: bool | None = None,
                           prompt: str | None = None) -> dict[str, Any]:
    """vad_filter: None = config value. Turn it off for audio that is known to be speech
    (e.g. stitched short clips): Silero VAD can drop such a file entirely."""
    python = cfg.get("asr", "local_python")
    if not python or not Path(python).exists():
        raise RuntimeError("未找到本地 Whisper 的 Python（AI 设置 > 语音识别 > Whisper 的 Python）")
    request = {
        "audio": str(audio),
        "model": model or cfg.get("asr", "local_model"),
        "word_timestamps": word_timestamps,
        "device": cfg.get("asr", "local_device"),
        "compute_type": cfg.get("asr", "local_compute_type"),
        "language": language,
        "initial_prompt": prompt if prompt is not None else (
            cfg.get("asr", "initial_prompt") if (language or "").startswith(("zh", "yue")) else ""),
        "beam_size": 5,
        "vad_filter": bool(cfg.get("asr", "vad_filter")) if vad_filter is None else vad_filter,
    }
    out_path = Path(tempfile.gettempdir()) / f"aicut-whisper-{uuid.uuid4().hex}.json"
    request["output"] = str(out_path)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(request, fh, ensure_ascii=False)
        req_path = fh.name
    progress(-1, f"加载 Whisper 模型 {request['model']}（{request['device']}）…")
    proc = await asyncio.create_subprocess_exec(
        python, "-X", "utf8", str(WORKER), req_path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    result: dict[str, Any] | None = None
    error = ""
    device = request["device"]
    try:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("{"):
                continue
            msg = json.loads(line)
            event = msg.get("event")
            if event == "info":
                device = msg.get("device", device)
                progress(0, f"识别中（{device}/{msg.get('compute_type')}，模型加载 {msg.get('load_sec')}s）…")
            elif event == "progress":
                progress(float(msg["value"]) * 100, f"识别中（{device}）… {msg['value'] * 100:.0f}%")
            elif event == "result":
                result = msg
            elif event == "result_file":
                result = json.loads(Path(msg["path"]).read_text(encoding="utf-8"))
                Path(msg["path"]).unlink(missing_ok=True)
            elif event == "error":
                error = msg.get("message", "")
        stderr = (await proc.stderr.read()).decode("utf-8", "replace") if proc.stderr else ""
        await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        raise
    finally:
        Path(req_path).unlink(missing_ok=True)
    if result is None:
        tail = (error or stderr.strip()[-800:]) or f"exit code {proc.returncode}"
        raise RuntimeError(f"本地 Whisper 失败：{tail}")
    return result


async def transcribe_api(cfg: Config, audio: Path, language: str | None,
                         progress: Progress) -> dict[str, Any]:
    # Most providers cap uploads at 25 MB; 16 kHz mono PCM is ~1.9 MB/min.
    duration = wav_duration(audio)
    with tempfile.TemporaryDirectory() as tmp:
        chunks = split_wav(audio, Path(tmp), 600) if duration > 600 else [(audio, 0.0)]
        segments: list[dict[str, Any]] = []
        prompt = cfg.get("asr", "initial_prompt") if (language or "").startswith(("zh", "yue")) else None
        async with OpenAICompat(cfg, "asr") as api:
            for i, (chunk, offset) in enumerate(chunks):
                progress(i * 100 / len(chunks), f"上传识别第 {i + 1}/{len(chunks)} 段…")
                for s in await api.transcribe(chunk, cfg.get("asr", "openai_model"), language, prompt):
                    end = s["end"] or wav_duration(chunk)
                    segments.append({"start": s["start"] + offset, "end": end + offset, "text": s["text"]})
    return {"language": language, "duration": duration, "segments": segments, "device": "api"}


async def transcribe(cfg: Config, audio: Path, engine: str | None, language: str | None,
                     progress: Progress, prompt: str | None = None) -> dict[str, Any]:
    engine = engine or cfg.get("asr", "engine")
    language = language or cfg.get("asr", "language")
    if engine == "local":
        return await transcribe_local(cfg, audio, language, progress, prompt=prompt)
    if engine == "openai":
        return await transcribe_api(cfg, audio, language, progress)
    raise ValueError(f"unknown ASR engine '{engine}'")
