"""SDR / full-frame proxies of source footage.

Two things Shotcut/MLT cannot do well on its own:

* HDR sources (PQ / HLG, BT.2020): MLT reads them as BT.709, so the exported video is dim and flat. The footage
  that is actually used is re-encoded to 1080p SDR with ffmpeg's own tone mapping (zscale + tonemap, applied through a
  3D lookup table so the work is done on 16-bit RGB).
* Letterboxed films (the 2.39:1 picture inside a 16:9 frame): the black bars are cropped and, when asked, the picture is
  cut to 16:9 around its centre ("full screen").

Both happen in one ffmpeg run per clip, so the timeline just refers to the proxy clips (in = 0).
Pure functions are kept apart from the ffmpeg runs so that they can be tested.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..ai.audio import find_ffmpeg
from ..config import Config
from .media import _ffprobe, _run

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# the zscale chain that turns a PQ / HLG BT.2020 picture into BT.709 SDR; applied to a Hald CLUT (identity lattice) once
_CLUT_CHAINS = {
    "pq": "smpte2084",
    "hlg": "arib-std-b67",
}
CLUT_LEVEL = 8  # 64 x 64 x 64 lattice, a 512 x 512 picture


def _clut_filter(trc: str) -> str:
    return ("format=gbrp16le,setparams=colorspace=gbr:color_primaries=bt2020:color_trc=" + trc + ":range=pc,"
            "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=tonemap=hable:desat=0,zscale=t=bt709,format=gbrp16le,format=rgb48le")


def cache_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "hdr"
    base.mkdir(parents=True, exist_ok=True)
    return base


def hdr_kind(transfer: str) -> str:
    """'pq' | 'hlg' | '' for the stream's transfer characteristic."""
    t = (transfer or "").lower()
    if t == "smpte2084":
        return "pq"
    if t in ("arib-std-b67", "hlg"):
        return "hlg"
    return ""


async def video_info(cfg: Config, path: Path) -> dict[str, Any]:
    """Size, frame rate and colour tags of the first video stream."""
    exe, env = _ffprobe(cfg)
    rc, out, err = await _run(exe, ["-v", "error", "-select_streams", "v:0", "-print_format", "json",
                                    "-show_entries",
                                    "stream=width,height,pix_fmt,color_space,color_transfer,color_primaries,"
                                    "color_range,avg_frame_rate,r_frame_rate:format=duration",
                                    str(path)], env)
    if rc != 0:
        raise RuntimeError(f"无法读取视频信息：{err.strip()[-300:]}")
    data = json.loads(out)
    st = (data.get("streams") or [{}])[0]

    def rate(v: str) -> float:
        try:
            a, b = str(v).split("/")
            return float(a) / float(b) if float(b) else 0.0
        except (ValueError, ZeroDivisionError):
            return 0.0
    fps = rate(st.get("avg_frame_rate", "")) or rate(st.get("r_frame_rate", "")) or 25.0
    transfer = st.get("color_transfer", "") or ""
    return {"width": int(st.get("width") or 0), "height": int(st.get("height") or 0), "pix_fmt": st.get("pix_fmt", ""),
            "transfer": transfer, "primaries": st.get("color_primaries", "") or "", "matrix": st.get("color_space", "") or "",
            "range": st.get("color_range", "") or "", "fps": round(fps, 3),
            "duration": float((data.get("format") or {}).get("duration") or 0), "hdr": hdr_kind(transfer)}


async def ensure_clut(cfg: Config, kind: str) -> Path:
    """The PQ/HLG -> SDR lookup table as a Hald CLUT picture (built once, kept in the user's cache)."""
    if kind not in _CLUT_CHAINS:
        raise ValueError(f"unknown HDR kind {kind}")
    path = cache_dir() / f"{kind}2sdr-l{CLUT_LEVEL}-v1.png"
    if path.exists() and path.stat().st_size > 1000:
        return path
    exe, env = find_ffmpeg(cfg)
    tmp = path.with_suffix(".part.png")
    rc, _, err = await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                                  f"haldclutsrc=level={CLUT_LEVEL}:rate=1", "-frames:v", "1",
                                  "-vf", _clut_filter(_CLUT_CHAINS[kind]), str(tmp)], env)
    if rc != 0 or not tmp.exists():
        raise RuntimeError(f"生成 HDR 转 SDR 查找表失败（ffmpeg 需要带 zscale 和 tonemap）：{err.strip()[-300:]}")
    tmp.replace(path)
    return path


# --- letterbox detection ----------------------------------------------------------------------------------------

_CROP = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def parse_cropdetect(stderr: str) -> tuple[int, int, int, int] | None:
    """(w, h, x, y) of the last cropdetect line."""
    found = _CROP.findall(stderr or "")
    if not found:
        return None
    w, h, x, y = (int(v) for v in found[-1])
    return w, h, x, y


def union_boxes(boxes: list[tuple[int, int, int, int]], width: int, height: int) -> tuple[int, int, int, int] | None:
    """Union (the biggest extents) of the picture boxes found in the sampled frames; a dark frame makes its box too small,
    so the union over many frames is the picture. (x, y, w, h); None for no boxes."""
    if not boxes:
        return None
    x0 = min(x for _w, _h, x, _y in boxes)
    y0 = min(y for _w, _h, _x, y in boxes)
    x1 = max(x + w for w, _h, x, _y in boxes)
    y1 = max(y + h for _w, h, _x, y in boxes)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(width, x1), min(height, y1)
    return x0, y0, x1 - x0, y1 - y0


async def detect_picture_box(cfg: Config, path: Path, info: dict[str, Any], samples: int = 14) -> dict[str, Any]:
    """The picture inside the frame, without black bars: {"box": [x, y, w, h], "bars": bool, "samples": n}."""
    exe, env = find_ffmpeg(cfg)
    width, height, dur = int(info["width"]), int(info["height"]), float(info.get("duration") or 0)
    if dur <= 0 or width <= 0:
        return {"box": [0, 0, width, height], "bars": False, "samples": 0}
    times = [dur * (0.06 + 0.88 * i / max(1, samples - 1)) for i in range(samples)]
    sem = asyncio.Semaphore(3)

    async def one(t: float):
        async with sem:
            rc, _out, err = await _run(exe, ["-hide_banner", "-nostats", "-ss", f"{t:.2f}", "-i", str(path), "-t", "1.5",
                                             # a float limit is relative to the bit depth (the integer one is 8-bit based
                                             # and finds no bars in 10-bit material); black is about 0.063 in tv range
                                             "-an", "-sn", "-vf", "cropdetect=limit=0.12:round=2:reset=0",
                                             "-f", "null", "-"], env)
        return parse_cropdetect(err) if rc == 0 else None

    boxes = [b for b in await asyncio.gather(*(one(t) for t in times)) if b]
    box = union_boxes(boxes, width, height)
    if not box:
        return {"box": [0, 0, width, height], "bars": False, "samples": 0}
    x, y, w, h = box
    inset = max(2, (height // 540) & ~1)  # cropdetect keeps a pixel or two of the bar
    if y > 0:
        y, h = y + inset, h - inset
    if y + h < height:
        h -= inset
    if x > 0:
        x, w = x + inset, w - inset
    if x + w < width:
        w -= inset
    bars = (w < width * 0.97) or (h < height * 0.97)
    return {"box": [x, y, w, h], "bars": bars, "samples": len(boxes)}


def plan_crop(frame: tuple[int, int], box: tuple[int, int, int, int] | None, aspect: float, fill: bool = True,
              bottom_limit: int | None = None, max_loss: float = 0.20,
              max_side_loss: float = 0.30) -> tuple[tuple[int, int, int, int] | None, bool]:
    """-> (crop rectangle (x, y, w, h) in source pixels or None for the whole frame, fit).

    The picture box (bars removed) is cut to `aspect` around its centre when `fill` ("full screen"). A bottom limit (the
    top of burned-in subtitles) is respected. A picture that would lose more than `max_loss` of its height (a 4:3
    film cut to 16:9 is a strip) or `max_side_loss` of its width is not cut: it is fitted with black bars instead
    (fit = True)."""
    fw, fh = frame
    x, y, w, h = box or (0, 0, fw, fh)
    if bottom_limit is not None and y < bottom_limit < y + h:
        h = bottom_limit - y
    if h <= 0 or w <= 0:
        return None, False
    cur = w / h
    even = lambda v: int(v) & ~1  # noqa: E731 - chroma subsampling needs even numbers
    rect = (even(x), even(y), even(w), even(h))
    if not fill or abs(cur - aspect) / aspect < 0.01:
        return (None if rect == (0, 0, even(fw), even(fh)) else rect), (abs(cur - aspect) / aspect >= 0.01)
    if cur > aspect:  # too wide: cut left and right
        nw = h * aspect
        if (w - nw) / w > max_side_loss:
            return rect, True
        return (even(x + (w - nw) / 2), even(y), even(nw), even(h)), False
    nh = w / aspect  # too narrow: cut top and bottom
    if (h - nh) / h > max_loss:
        return rect, True
    return (even(x), even(y + (h - nh) / 2), even(w), even(nh)), False


# --- the proxy clips --------------------------------------------------------------------------------------------

@dataclass
class ProxySpec:
    src: str
    hdr: str            # "" | "pq" | "hlg"
    width: int          # output size
    height: int
    fps: float
    crop: tuple[int, int, int, int] | None = None   # (x, y, w, h) in source pixels
    fit: bool = False                               # keep the aspect ratio and fill the rest with black bars


def build_filter(spec: ProxySpec) -> tuple[str, bool]:
    """(filter graph, needs the CLUT as second input)."""
    pre = f"crop={spec.crop[2]}:{spec.crop[3]}:{spec.crop[0]}:{spec.crop[1]}," if spec.crop else ""
    w, h = spec.width, spec.height
    fit = ":force_original_aspect_ratio=decrease" if spec.fit else ""
    pad = f",pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black" if spec.fit else ""
    if spec.hdr:
        # the picture is converted to 16-bit RGB with BT.2020 coefficients, put through the tone-mapping lattice, and
        # back to BT.709 YUV. (haldclut mixes up the colours on planar RGB formats: it has to be packed rgb48.)
        g = (f"[0:v]{pre}scale={w}:{h}{fit}:flags=lanczos+accurate_rnd:in_color_matrix=bt2020:in_range=tv,"
             f"format=rgb48le{pad}[a];[1:v]format=rgb48le[c];[a][c]haldclut=interp=tetrahedral,"
             "scale=out_color_matrix=bt709:out_range=tv:flags=lanczos+accurate_rnd,format=yuv420p,setsar=1[v]")
        return g, True
    g = f"[0:v]{pre}scale={w}:{h}{fit}:flags=lanczos+accurate_rnd{pad},setsar=1,format=yuv420p[v]"
    return g, False


def proxy_name(spec: ProxySpec, t0: float, frames: int) -> str:
    key = json.dumps([spec.src, os.path.getsize(spec.src) if os.path.exists(spec.src) else 0, spec.hdr, spec.width,
                      spec.height, spec.fps, spec.crop, spec.fit, round(t0, 3), frames, 2], ensure_ascii=False)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".mp4"


async def make_proxy(cfg: Config, spec: ProxySpec, t0: float, frames: int, out: Path,
                     clut: Path | None) -> Path:
    """Re-encodes `frames` frames of the source from t0 to out (1080p SDR, no audio)."""
    if out.exists() and out.stat().st_size > 2000:
        return out
    exe, env = find_ffmpeg(cfg)
    graph, needs_clut = build_filter(spec)
    args = ["-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t0):.3f}", "-i", spec.src]
    if needs_clut:
        if clut is None:
            raise RuntimeError("缺少 HDR 查找表")
        args += ["-i", str(clut)]
    args += ["-filter_complex", graph, "-map", "[v]", "-an", "-sn", "-r", f"{spec.fps:g}", "-frames:v", str(max(1, frames)),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
             "-movflags", "+faststart"]
    tmp = out.with_suffix(".part.mp4")
    rc, _o, err = await _run(exe, [*args, str(tmp)], env)
    if rc != 0 or not tmp.exists() or tmp.stat().st_size < 2000:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"生成画面副本失败：{err.strip()[-300:]}")
    tmp.replace(out)
    return out


async def remap_hdr(cfg: Config, folder: Path, items: list[tuple[str, float, float]], width: int, height: int,
                    fps: float, progress: Callable[[int, int], None] | None = None) -> list[tuple[str, int] | None]:
    """For every (source path, in sec, out sec) whose source is HDR: (path of its tone-mapped 1080p copy, frame count);
    None for the others (they are used as they are). Only the used windows are converted."""
    infos: dict[str, dict[str, Any]] = {}
    for path in {p for p, _a, _b in items}:
        try:
            infos[path] = await video_info(cfg, Path(path))
        except RuntimeError:
            infos[path] = {"hdr": ""}
    result: list[tuple[str, int] | None] = [None] * len(items)
    for path, info in infos.items():
        if not info.get("hdr"):
            continue
        idx = [i for i, it in enumerate(items) if it[0] == path]
        wins = []
        for i in idx:
            _p, a, b = items[i]
            wins.append((a, max(1, int(round(b * fps)) - int(round(a * fps)))))
        spec = ProxySpec(path, info["hdr"], width, height, fps)
        outs = await make_proxies(cfg, spec, wins, folder, progress)
        for i, p, (_t, n) in zip(idx, outs, wins):
            result[i] = (str(p), n)
    return result


async def make_proxies(cfg: Config, spec: ProxySpec, windows: list[tuple[float, int]], folder: Path,
                       progress: Callable[[int, int], None] | None = None, workers: int = 2) -> list[Path]:
    """One proxy clip per (start sec, frame count) window, `workers` ffmpeg runs at a time."""
    folder.mkdir(parents=True, exist_ok=True)
    clut = await ensure_clut(cfg, spec.hdr) if spec.hdr else None
    sem = asyncio.Semaphore(workers)
    done = 0

    async def one(t0: float, n: int) -> Path:
        nonlocal done
        async with sem:
            p = await make_proxy(cfg, spec, t0, n, folder / proxy_name(spec, t0, n), clut)
        done += 1
        if progress:
            progress(done, len(windows))
        return p

    return list(await asyncio.gather(*(one(t0, n) for t0, n in windows)))
