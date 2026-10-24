"""ffmpeg and WAV helpers."""

from __future__ import annotations

import asyncio
import os
import shutil
import wave
from pathlib import Path

from ..config import Config

_MSYS_FFMPEG = Path(r"C:\msys64\ucrt64\bin\ffmpeg.exe")


def find_ffmpeg(cfg: Config) -> tuple[str, dict[str, str]]:
    """Returns (ffmpeg path, env) - MSYS2's ffmpeg needs its bin dir on PATH."""
    env = dict(os.environ)
    configured = cfg.get("tools", "ffmpeg")
    exe = configured or shutil.which("ffmpeg") or (str(_MSYS_FFMPEG) if _MSYS_FFMPEG.exists() else "")
    if not exe:
        raise RuntimeError("找不到 ffmpeg：请在 AI 设置 > 工具 中填写 ffmpeg 路径")
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    return exe, env


async def run_ffmpeg(cfg: Config, *args: str) -> None:
    exe, env = find_ffmpeg(cfg)
    proc = await asyncio.create_subprocess_exec(
        exe, "-hide_banner", "-loglevel", "error", "-y", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0),
    )
    try:
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.decode('utf-8', 'replace').strip()[-500:]}")


async def to_wav(cfg: Config, src: Path, dst: Path, rate: int = 24000, channels: int = 1) -> Path:
    await run_ffmpeg(cfg, "-i", str(src), "-ac", str(channels), "-ar", str(rate),
                     "-c:a", "pcm_s16le", str(dst))
    return dst


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def concat_wavs(parts: list[Path], dst: Path, gap_ms: int = 0) -> list[tuple[float, float]]:
    """Concatenates same-format WAVs with optional silence; returns (start, end) per part."""
    spans: list[tuple[float, float]] = []
    with wave.open(str(parts[0]), "rb") as first:
        params = first.getparams()
    gap = b"\x00" * (int(params.framerate * gap_ms / 1000) * params.sampwidth * params.nchannels)
    t = 0.0
    with wave.open(str(dst), "wb") as out:
        out.setparams(params)
        for i, part in enumerate(parts):
            with wave.open(str(part), "rb") as w:
                if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != \
                        (params.framerate, params.nchannels, params.sampwidth):
                    raise RuntimeError(f"WAV format mismatch in {part}")
                frames = w.readframes(w.getnframes())
                dur = w.getnframes() / float(w.getframerate())
            out.writeframes(frames)
            spans.append((t, t + dur))
            t += dur
            if gap and i < len(parts) - 1:
                out.writeframes(gap)
                t += gap_ms / 1000.0
    return spans


def split_wav(src: Path, out_dir: Path, max_sec: float) -> list[tuple[Path, float]]:
    """Splits a WAV into chunks of at most max_sec; returns (path, offset_sec) pairs."""
    chunks: list[tuple[Path, float]] = []
    with wave.open(str(src), "rb") as w:
        params = w.getparams()
        per_chunk = int(max_sec * params.framerate)
        offset = 0
        i = 0
        while True:
            frames = w.readframes(per_chunk)
            if not frames:
                break
            path = out_dir / f"chunk-{i:03d}.wav"
            with wave.open(str(path), "wb") as out:
                out.setparams(params)
                out.writeframes(frames)
            chunks.append((path, offset / float(params.framerate)))
            offset += len(frames) // (params.sampwidth * params.nchannels)
            i += 1
    return chunks
