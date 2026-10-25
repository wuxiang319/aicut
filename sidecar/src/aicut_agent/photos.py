"""Photo helpers: EXIF orientation / capture time, folder scanning, and frame-sized copies
(blurred background, crop to fill, or fit) so that motion effects never show empty borders."""

from __future__ import annotations

import base64
import re
import struct
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .ai.audio import run_ffmpeg
from .config import Config

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

# EXIF orientation -> ffmpeg filter that shows the photo upright
_ORIENT = {2: "hflip", 3: "hflip,vflip", 4: "vflip", 5: "transpose=0", 6: "transpose=1",
           7: "transpose=3", 8: "transpose=2"}


def read_exif(path: Path) -> dict[str, Any]:
    """{orientation: 1..8, taken: datetime|None} from a JPEG's EXIF (best effort, no deps)."""
    out: dict[str, Any] = {"orientation": 1, "taken": None}
    try:
        with open(path, "rb") as fh:
            data = fh.read(256 * 1024)
    except OSError:
        return out
    if data[:2] != b"\xff\xd8":
        return out
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        size = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\0\0":
            _parse_tiff(data[pos + 10:pos + 2 + size], out)
            break
        if marker in (0xDA, 0xD9):
            break
        pos += 2 + size
    return out


def _parse_tiff(tiff: bytes, out: dict[str, Any]) -> None:
    if len(tiff) < 8:
        return
    end = "<" if tiff[:2] == b"II" else ">"

    def u16(o: int) -> int:
        return struct.unpack(end + "H", tiff[o:o + 2])[0]

    def u32(o: int) -> int:
        return struct.unpack(end + "I", tiff[o:o + 4])[0]

    def entries(ifd: int):
        if ifd + 2 > len(tiff):
            return
        for k in range(u16(ifd)):
            e = ifd + 2 + 12 * k
            if e + 12 > len(tiff):
                return
            yield u16(e), u16(e + 2), u32(e + 4), e + 8

    def text(count: int, voff: int) -> str:
        off = voff if count <= 4 else u32(voff)
        return tiff[off:off + count].split(b"\0")[0].decode("ascii", "ignore")

    try:
        exif_ifd = None
        for tag, typ, count, voff in entries(u32(4)):
            if tag == 0x0112:
                out["orientation"] = u16(voff) if typ == 3 else 1
            elif tag == 0x8769:
                exif_ifd = u32(voff)
            elif tag == 0x0132 and not out["taken"]:
                out["taken"] = _when(text(count, voff))
        if exif_ifd:
            for tag, _typ, count, voff in entries(exif_ifd):
                if tag in (0x9003, 0x9004):
                    out["taken"] = _when(text(count, voff)) or out["taken"]
                    if tag == 0x9003:
                        break
    except struct.error:
        pass
    if out["orientation"] not in range(1, 9):
        out["orientation"] = 1


def _when(s: str) -> datetime | None:
    try:
        return datetime.strptime(s.strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def orient_filter(path: Path) -> str:
    return _ORIENT.get(read_exif(path)["orientation"], "")


def collect(items: list[str]) -> list[Path]:
    """Image files from a list of files and/or folders (folders: natural name order)."""
    out: list[Path] = []
    for item in items:
        p = Path(item)
        if p.is_dir():
            files = [f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXT and f.is_file()]
            out += sorted(files, key=lambda f: [int(t) if t.isdigit() else t.lower()
                                                for t in re.split(r"(\d+)", f.name)])
        elif p.is_file() and p.suffix.lower() in IMAGE_EXT:
            out.append(p)
        elif not p.exists():
            raise FileNotFoundError(f"找不到图片：{item}")
    seen: set[str] = set()
    unique = []
    for p in out:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def sort_by_time(paths: list[Path]) -> list[Path]:
    """Capture time (EXIF), then file time; keeps the given order for ties."""
    def key(item):
        i, p = item
        taken = read_exif(p)["taken"]
        ts = taken.timestamp() if taken else p.stat().st_mtime
        return (ts, i)
    return [p for _, p in sorted(enumerate(paths), key=key)]


def _upright(path: Path) -> str:
    f = orient_filter(path)
    return f + "," if f else ""


async def prepare(cfg: Config, src: Path, dst: Path, width: int, height: int, fit: str = "blur") -> Path:
    """Writes a width x height JPEG of the photo, upright:
    blur = whole photo on a blurred, darkened, cropped copy of itself; crop = crop to fill;
    fit = whole photo on black."""
    up = _upright(src)
    W, H = width, height
    if fit == "crop":
        vf = f"{up}scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"
        args = ["-i", str(src), "-vf", vf]
    elif fit == "fit":
        vf = (f"{up}scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")
        args = ["-i", str(src), "-vf", vf]
    else:
        graph = (f"[0:v]{up}split=2[a][b];"
                 f"[a]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
                 f"gblur=sigma=12,eq=brightness=-0.06:saturation=1.1,scale={W}:{H}[bg];"
                 f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
        args = ["-i", str(src), "-filter_complex", graph]
    dst.parent.mkdir(parents=True, exist_ok=True)
    await run_ffmpeg(cfg, *args, "-frames:v", "1", "-q:v", "2", str(dst))
    return dst


async def thumbnail(cfg: Config, src: Path, width: int = 448) -> str:
    """Upright JPEG thumbnail as a data: URL (for the vision model)."""
    with tempfile.TemporaryDirectory(prefix="aicut-thumb-") as tmp:
        out = Path(tmp) / "t.jpg"
        await run_ffmpeg(cfg, "-i", str(src), "-vf", f"{_upright(src)}scale={width}:-2",
                         "-frames:v", "1", "-q:v", "4", str(out))
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


PROFILES = {
    "landscape": {"width": 1920, "height": 1080, "name": "横屏 16:9"},
    "portrait": {"width": 1080, "height": 1920, "name": "竖屏 9:16"},
    "square": {"width": 1080, "height": 1080, "name": "方形 1:1"},
}
