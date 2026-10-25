"""Snapshot the open timeline at given times into one labelled contact sheet.

    python tests/try_frames.py <out.jpg> <sec> [<sec> ...]     (needs Pillow)
"""
import asyncio
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aicut_agent.client import ShotcutClient  # noqa: E402


async def main() -> None:
    out = Path(sys.argv[1])
    times = [float(t) for t in sys.argv[2:]]
    tmp = Path(tempfile.mkdtemp(prefix="aicut-frames-"))
    async with ShotcutClient(timeout=60) as sc:
        paths = []
        for t in times:
            p = tmp / f"f-{t:.2f}.png"
            await sc.call("preview.snapshot", position_sec=t, width=360, path=str(p))
            paths.append((t, p))
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    ims = [(t, Image.open(p).convert("RGB")) for t, p in paths]
    w, h = ims[0][1].size
    cols = 4 if w >= h else 6
    sheet = Image.new("RGB", (cols * (w + 8), ((len(ims) + cols - 1) // cols) * (h + 22)), (70, 70, 70))
    for i, (t, im) in enumerate(ims):
        x, y = (i % cols) * (w + 8), (i // cols) * (h + 22)
        sheet.paste(im, (x, y + 20))
        ImageDraw.Draw(sheet).text((x + 2, y), f"{t:.2f}s", fill="white", font=font)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=85)
    print(out)


asyncio.run(main())
