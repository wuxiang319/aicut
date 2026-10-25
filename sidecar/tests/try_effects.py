"""Render every effect preset on one image and write a labelled contact sheet.

    python tests/try_effects.py <image> [out_dir] [preset ...]

Replaces the open project (new project, image on the timeline). For looks one frame in the
middle is rendered; for motions/accents the first frames and the middle/end.
"""
import asyncio
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont  # not a sidecar dependency: run with a Python that has Pillow

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aicut_agent import effects  # noqa: E402
from aicut_agent.client import ShotcutClient  # noqa: E402

W = 360


async def main() -> None:
    image = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / "AppData/Local/Temp/aicut-fx"
    names = sys.argv[3:] or list(effects.PRESETS)
    out.mkdir(parents=True, exist_ok=True)
    async with ShotcutClient(timeout=60) as sc:
        await sc.call("project.new", force=True)
        clip = await sc.call("timeline.insert", path=str(image), duration_sec=4)
        target = {"uuid": clip["uuid"]}
        tiles = []
        snap = await sc.call("preview.snapshot", position_sec=2, width=W, path=str(out / "_original.png"))
        tiles.append(("original", [snap["path"]]))
        for name in names:
            preset = effects.PRESETS[name]
            specs = effects.build(name, 0.6)
            await sc.call("edit.batch", label=name, calls=[
                {"method": "filter.add", "params": {**target, **s}} for s in specs])
            times = [2.0] if preset.kind == "look" else [0.0, 0.25, 2.0, 3.9]
            paths = []
            for t in times:
                p = out / f"{name}-{t:.2f}.png"
                await sc.call("preview.snapshot", position_sec=t, width=W, path=str(p))
                paths.append(str(p))
            tiles.append((f"{name} {preset.label}", paths))
            await sc.call("edit.undo")
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 18)
    rows = []
    for label, paths in tiles:
        ims = [Image.open(p).convert("RGB") for p in paths]
        h = ims[0].height
        row = Image.new("RGB", (W * 4 + 30, h + 28), "white")
        ImageDraw.Draw(row).text((4, 2), label, fill="black", font=font)
        for i, im in enumerate(ims):
            row.paste(im, (i * (W + 10), 28))
        rows.append(row)
    for i in range(0, len(rows), 8):
        chunk = rows[i:i + 8]
        sheet = Image.new("RGB", (chunk[0].width, sum(r.height for r in chunk)), "white")
        y = 0
        for r in chunk:
            sheet.paste(r, (0, y))
            y += r.height
        sheet.save(out / f"sheet-{i // 8 + 1}.jpg", quality=85)
        print(out / f"sheet-{i // 8 + 1}.jpg")


asyncio.run(main())
