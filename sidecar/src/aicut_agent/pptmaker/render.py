"""Page previews for the visual check: SVG -> PNG in headless Chromium, with data-icon placeholders
replaced by the real icon (the exporter does the same when it builds the PPTX)."""

from __future__ import annotations

import re
from pathlib import Path


def inline_icons(svg: str, project: Path, master: Path) -> str:
    def one(m: re.Match) -> str:
        tag = m.group(0)
        ref = re.search(r'data-icon="([^"]+)"', tag).group(1)  # type: ignore[union-attr]
        src = project / "icons" / f"{ref}.svg"
        if not src.exists():
            src = master / "templates/icons" / f"{ref}.svg"
        if not src.exists():
            return ""
        icon = src.read_text(encoding="utf-8")
        vb = re.search(r'viewBox="([^"]+)"', icon)
        inner = icon[icon.find(">", icon.find("<svg")) + 1:icon.rfind("</svg>")]
        attrs = {k: v for k, v in re.findall(r'\s([\w:-]+)="([^"]*)"', tag)}
        color = attrs.get("fill") or attrs.get("color") or "#0F62FE"
        box = " ".join(f'{k}="{attrs[k]}"' for k in ("x", "y", "width", "height") if k in attrs)
        return (f'<svg {box} viewBox="{vb.group(1) if vb else "0 0 24 24"}" color="{color}" '
                f'fill="none" stroke="currentColor">{inner}</svg>')

    return re.sub(r"<use\b[^>]*data-icon=[^>]*/>", one, svg)


async def render(pages: list[Path], out_dir: Path, project: Path, master: Path) -> list[Path]:
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    shots = []
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 720})
            for f in pages:
                svg = inline_icons(f.read_text(encoding="utf-8"), project, master)
                await page.set_content(f"<html><body style='margin:0;overflow:hidden'>{svg}</body></html>")
                await page.wait_for_timeout(150)
                png = out_dir / (f.stem + ".png")
                await page.screenshot(path=str(png), clip={"x": 0, "y": 0, "width": 1280, "height": 720})
                shots.append(png)
        finally:
            await browser.close()
    return shots
