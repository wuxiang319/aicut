"""单图特效: one photo + effect presets -> a preview, an image, a GIF or an MP4.

The photo is made upright (EXIF) and put on a new project at its own resolution (longest side
at most 3840, or 1080 for GIF/MP4), the presets are added as normal filters (still editable in
the Filters panel afterwards), and the result is rendered with Shotcut itself.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from . import effects, photos
from .ai.audio import run_ffmpeg
from .client import ShotcutClient
from .commentary.media import probe
from .config import Config, work_dir
from .tasks import TaskContext


async def _size(cfg: Config, path: Path) -> tuple[int, int]:
    meta = await probe(cfg, path)
    if not meta["width"]:
        raise RuntimeError(f"无法读取图片：{path}")
    w, h = meta["width"], meta["height"]
    if photos.read_exif(path)["orientation"] in (5, 6, 7, 8):
        w, h = h, w
    return w, h


def _fit(w: int, h: int, longest: int) -> tuple[int, int]:
    s = min(1.0, longest / max(w, h))
    return max(16, int(w * s) & ~1), max(16, int(h * s) & ~1)


async def make_photo_effect(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, image: str,
                            presets: list[str] | None = None, intensity: float = 0.6,
                            output: str = "preview", path: str | None = None, duration: float = 5.0,
                            force: bool = False) -> dict[str, Any]:
    """output: preview | image | gif | mp4; presets are effect preset names (effects.PRESETS)."""
    t0 = time.time()
    names = list(presets or [])
    unknown = [n for n in names if n not in effects.PRESETS]
    if unknown:
        raise ValueError(f"未知的特效：{', '.join(unknown)}")
    src = Path(image)
    if not src.exists():
        raise FileNotFoundError(f"找不到图片：{image}")
    w, h = await _size(cfg, src)
    moving = output in ("gif", "mp4")
    W, H = _fit(w, h, 1080 if moving else 3840)
    work = work_dir(cfg) / "photo-effect"
    work.mkdir(parents=True, exist_ok=True)
    upright = await photos.prepare(cfg, src, work / f"{src.stem}-{W}x{H}.jpg", W, H, "fit")

    ctx.progress(20, "放到新工程并添加特效…")
    await sc.call("project.new", force=force, profile={"width": W, "height": H, "fps": 30})
    dur = max(1.0, float(duration)) if moving else 5.0
    clip = await sc.call("timeline.insert", path=str(upright), duration_sec=dur)
    calls = [{"method": "filter.add", "params": {"uuid": clip["uuid"], **spec}}
             for n in names for spec in effects.build(n, intensity)]
    if calls:
        await sc.call("edit.batch", label="AI 图片特效", calls=calls)
    labels = "、".join(effects.PRESETS[n].label for n in names) or "无特效"
    # a frame where entrance animations have finished and flashes are over
    at = min(dur - 0.1, max(1.0, dur * 0.5))

    if output == "preview":
        snap = await sc.call("preview.snapshot", position_sec=at, width=min(W, 1280))
        return {"summary": f"预览：{labels}", "preview": snap["path"], "width": W, "height": H}

    if not path:
        ext = {"image": ".jpg", "gif": ".gif", "mp4": ".mp4"}[output]
        path = str(src.with_name(f"{src.stem}-特效{ext}"))
    out = Path(path)
    if output == "image":
        if out.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            out = out.with_suffix(".jpg")
        snap = await sc.call("preview.snapshot", position_sec=at, width=W, path=str(out))
        result = {"path": snap["path"], "width": snap["width"], "height": snap["height"]}
    else:
        from .pipelines import wait_export

        mp4 = out if output == "mp4" else work / f"{src.stem}-effect.mp4"
        job = await sc.call("export.start", {"path": str(mp4), "kind": "video", "crf": 18})
        await wait_export(ctx, sc, job["job"], 30, 90 if output == "gif" else 99, "渲染")
        if output == "gif":
            ctx.progress(92, "转成 GIF…")
            gw = min(W, 540) & ~1  # GIFs get big fast: 540 px, 12 fps
            graph = (f"fps=12,scale={gw}:-2:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];"
                     f"[b][p]paletteuse=dither=bayer:bayer_scale=4")
            await run_ffmpeg(cfg, "-i", str(mp4), "-filter_complex", graph, "-loop", "0", str(out))
            mp4.unlink(missing_ok=True)
        result = {"path": str(out)}
    size = Path(result["path"]).stat().st_size / 1024
    result["summary"] = (f"已导出：{result['path']}（{size:.0f} KB）\n特效：{labels}，强度 {intensity:g}"
                         + (f"，{dur:g} 秒" if moving else "") + f"\n用时 {time.time() - t0:.0f} 秒。"
                         "工程里的特效可以在“滤镜”面板继续调整。")
    return result
