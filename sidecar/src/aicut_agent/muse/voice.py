"""Optional "统一角色音色": Muse picks a new voice for every clip; voice_unify.py (Demucs + Seed-VC,
run in the separate voicevc conda env) converts each character's lines to one reference voice,
keeping the acted pitch contour and the clip length (lip sync unchanged)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from ..config import Config
from ..tasks import TaskContext

SCRIPT = Path(__file__).with_name("voice_unify.py")


def python(cfg: Config) -> Path:
    p = str(cfg.get("muse", "voicevc_python") or "").strip()
    return Path(os.path.expandvars(p)) if p else Path.home() / "miniconda3" / "envs" / "voicevc" / "python.exe"


def seed_vc_dir() -> Path:
    return Path(os.environ.get("SEED_VC_DIR", str(Path.home() / ".voicevc" / "seed-vc")))


def available(cfg: Config) -> tuple[bool, str]:
    if not python(cfg).exists():
        return False, f"没有找到音色统一用的 Python：{python(cfg)}（AI 设置 > Muse 视频生成）"
    if not seed_vc_dir().exists():
        return False, f"没有找到 Seed-VC：{seed_vc_dir()}"
    return True, ""


def build_map(clips: list[Path], segs: list[dict[str, Any]], out_dir: Path) -> dict[str, Any]:
    """Reference voice per speaker = their longest single line; each clip's lines become segments
    that cover the clip from one line to the next."""
    voices: dict[str, dict[str, Any]] = {}
    best: dict[str, float] = {}
    clip_specs: dict[str, Any] = {}
    for clip, item in zip(clips, segs):
        lines = [s for s in item.get("segments") or [] if s.get("speaker")]
        if not lines:
            clip_specs[clip.name] = "keep"
            continue
        spans = []
        for k, s in enumerate(lines):
            a = 0.0 if k == 0 else max(0.0, (lines[k - 1]["end"] + s["start"]) / 2)
            b = 10_000.0 if k == len(lines) - 1 else (s["end"] + lines[k + 1]["start"]) / 2
            spans.append({"start": round(a, 3), "end": round(b, 3), "speaker": s["speaker"]})
            length = s["end"] - s["start"]
            if length > best.get(s["speaker"], -1.0):
                best[s["speaker"]] = length
                voices[s["speaker"]] = {"clip": clip.name, "start": max(0.0, s["start"] - 0.1), "end": s["end"] + 0.15}
        clip_specs[clip.name] = spans
    return {"clips_dir": str(clips[0].parent), "out_dir": str(out_dir), "voices": voices, "clips": clip_specs,
            "settings": {"mode": "f0", "diffusion_steps": 30, "cfg_rate": 0.7, "max_f0_shift": 4.0, "fp16": False}}


async def unify(ctx: TaskContext, cfg: Config, clips: list[Path], segs: list[dict[str, Any]], out_dir: Path,
                lo: float, hi: float) -> tuple[list[Path], str]:
    """-> (clips to use, note). Clips without dialogue are copied unchanged by the script."""
    from ..ai.audio import find_ffmpeg

    ok, why = available(cfg)
    if not ok:
        return clips, why
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg_map = build_map(clips, segs, out_dir)
    if not cfg_map["voices"]:
        return clips, "没有台词，不需要统一音色"
    map_path = out_dir / "voice_map.json"
    map_path.write_text(json.dumps(cfg_map, ensure_ascii=False, indent=1), encoding="utf-8")
    exe, env = find_ffmpeg(cfg)
    env = dict(env)
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", os.environ.get("PATH", ""))
    env["PYTHONIOENCODING"] = "utf-8"
    proc = await asyncio.create_subprocess_exec(
        str(python(cfg)), "-X", "utf8", str(SCRIPT), "--config", str(map_path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    names = [c.name for c in clips]
    tail: list[str] = []
    done = 0
    try:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            tail = (tail + [line])[-30:]
            if "Processing " in line:
                done += 1
                ctx.progress(lo + (hi - lo) * (done - 1) / len(names),
                             f"统一角色音色 {done}/{len(names)}（Demucs + Seed-VC，每段约 1 分钟）…")
            elif "Loading Seed-VC" in line:
                ctx.progress(lo, "统一角色音色：加载 Seed-VC 模型（第一次要下载约 2 GB）…")
        await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        raise
    out = [out_dir / n for n in names]
    if proc.returncode != 0 or not all(p.exists() for p in out):
        return clips, "统一音色失败，用了 Muse 原声：" + " | ".join(t for t in tail[-4:] if t)[:400]
    sims = []
    try:
        rep = json.loads((out_dir / "voice_report.json").read_text(encoding="utf-8"))
        sims = [s["sim_after"] for r in rep for s in r.get("segments", []) if "sim_after" in s]
    except (OSError, ValueError, KeyError):
        pass
    note = "已统一角色音色" + (f"（和参考音色的相似度平均 {sum(sims) / len(sims):.2f}）" if sims else "")
    return out, note
