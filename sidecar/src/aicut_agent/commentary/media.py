"""ffmpeg helpers for the commentary builder: probe, loudness, frame grabs."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import subprocess
from pathlib import Path

from ..ai.audio import find_ffmpeg
from ..config import Config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


async def _run(exe: str, args: list[str], env: dict[str, str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env,
                                                creationflags=NO_WINDOW)
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _ffprobe(cfg: Config) -> tuple[str, dict[str, str]]:
    exe, env = find_ffmpeg(cfg)
    probe = Path(exe).with_name("ffprobe" + Path(exe).suffix)
    return (str(probe) if probe.exists() else "ffprobe"), env


async def probe(cfg: Config, path: Path) -> dict:
    exe, env = _ffprobe(cfg)
    rc, out, err = await _run(exe, ["-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                    str(path)], env)
    if rc != 0:
        raise RuntimeError(f"无法读取视频信息：{err.strip()[-300:]}")
    data = json.loads(out)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {"duration": float(data.get("format", {}).get("duration") or 0),
            "width": int(video["width"]) if video else 0, "height": int(video["height"]) if video else 0,
            "has_audio": audio is not None}


async def loudness(cfg: Config, path: Path, start: float = 0.0, dur: float | None = None) -> float | None:
    """Integrated loudness (LUFS) of a file section, None for silence."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-nostats"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    if dur:
        args += ["-t", f"{dur:.3f}"]
    args += ["-i", str(path), "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    _, _, err = await _run(exe, args, env)
    m = re.findall(r"I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", err)
    if not m:
        return None
    value = float(m[-1])
    return None if value < -60 else value


async def frame_jpeg(cfg: Config, path: Path, at: float, width: int = 448) -> str | None:
    """Grabs one frame as a data: URL (JPEG)."""
    exe, env = find_ffmpeg(cfg)
    args = ["-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, env=env,
                                                creationflags=NO_WINDOW)
    data, _ = await proc.communicate()
    if proc.returncode != 0 or not data:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()
