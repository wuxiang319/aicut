"""Official posters of the film from IMDb, saved next to the commentary video: <film>-海报-竖版.jpg (about 3:4) and
<film>-海报-横版.jpg (about 4:3).

Runs in the background beside the commentary pipeline (it only needs the file name of the film), so it adds no time;
it never raises: a missing poster is only a note in the report. IMDb's own web pages are behind a bot wall, so the title
is found with the suggestion service and the posters are read from the GraphQL endpoint the site itself uses."""

from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("aicut.posters")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9", "Origin": "https://www.imdb.com", "Referer": "https://www.imdb.com/",
    "x-imdb-client-name": "imdb-web-next",
}
PORTRAIT = (0.6, 0.82)     # width / height of a vertical poster (3:4 = 0.75, the usual one-sheet 2:3 = 0.67)
LANDSCAPE = (1.2, 1.9)     # 4:3 = 1.33
_JUNK = re.compile(r"(2160p|1080[pi]|720p|480p|4k|uhd|hdr\d*|dv|bluray|blu-ray|bdrip|brrip|web-?dl|webrip|hdtv|dvdrip|"
                   r"x26[45]|h\.?26[45]|hevc|avc|10bit|aac\d*(\.\d)?|ddp?\d(\.\d)?|dts(-hd)?|atmos|remux|proper|extended|"
                   r"unrated|imax|国语|粤语|中字|双语|中英|简繁|修复版|高清|蓝光)", re.I)


def search_name(stem: str) -> tuple[str, int | None]:
    """The film's name and year as far as a file name tells them."""
    s = re.sub(r"[._]+", " ", stem)
    m = re.search(r"(?<!\d)((?:19|20)\d\d)(?!\d)", s)
    year = int(m.group(1)) if m else None
    if m:   # everything after the year is quality tags and the release group
        s = s[:m.start()] if m.start() > 0 else s[m.end():]
    s = re.sub(r"[\[\(【（][^\]\)】）]*[\]\)】）]", " ", s)
    s = _JUNK.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip(" -([{【（"), year


async def _find(client: httpx.AsyncClient, name: str, year: int | None) -> dict[str, Any] | None:
    q = urllib.parse.quote(name.lower(), safe="")
    r = await client.get(f"https://v2.sg.media-imdb.com/suggestion/x/{q}.json")
    r.raise_for_status()
    hits = [h for h in r.json().get("d") or [] if str(h.get("id", "")).startswith("tt")
            and (h.get("qid") or "") in ("movie", "tvMovie", "tvSeries", "tvMiniSeries", "short", "video")]
    if not hits:
        return None
    if year:
        near = [h for h in hits if h.get("y") and abs(int(h["y"]) - year) <= 1]
        hits = near or hits
    movies = [h for h in hits if h.get("qid") in ("movie", "tvMovie")]
    return (movies or hits)[0]


async def _images(client: httpx.AsyncClient, tid: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    q = ('query{title(id:"%s"){primaryImage{url width height} '
         'images(first:100,filter:{types:["poster"]}){edges{node{url width height}}}}}' % tid)
    r = await client.post("https://api.graphql.imdb.com/", json={"query": q}, headers={"Content-Type": "application/json"})
    r.raise_for_status()
    t = (r.json().get("data") or {}).get("title") or {}
    nodes = [e["node"] for e in (t.get("images") or {}).get("edges") or [] if e.get("node", {}).get("url")]
    return t.get("primaryImage"), nodes


def _ratio(n: dict[str, Any]) -> float:
    return n["width"] / max(1, n["height"])


def pick(primary: dict[str, Any] | None, nodes: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """The vertical poster: the main poster of the title when it is vertical (else the largest vertical one); the horizontal
    one: the largest poster whose shape is closest to 4:3 (many titles have none -> None)."""
    nodes = [n for n in nodes if n.get("width") and n.get("height")]
    if primary and primary.get("width") and primary.get("height") and PORTRAIT[0] <= _ratio(primary) <= PORTRAIT[1]:
        vertical: dict[str, Any] | None = primary
    else:
        v = [n for n in nodes if PORTRAIT[0] <= _ratio(n) <= PORTRAIT[1]]
        vertical = max(v, key=lambda n: n["width"] * n["height"]) if v else None
    h = [n for n in nodes if LANDSCAPE[0] <= _ratio(n) <= LANDSCAPE[1]]
    horizontal = min(h, key=lambda n: (round(abs(_ratio(n) - 4 / 3), 1), -n["width"] * n["height"])) if h else None
    return {"竖版": vertical, "横版": horizontal}


async def fetch(out_dir: Path, stem: str, names: list[str]) -> dict[str, Any]:
    """Saves the posters into `out_dir` as '<stem>-海报-竖版.jpg' / '<stem>-海报-横版.jpg'. `names`: file-name based guess
    first, other names of the film (the title the model found) after it. -> a note for the report; never raises."""
    note: dict[str, Any] = {"saved": {}}
    want = {k: out_dir / f"{stem}-海报-{k}.jpg" for k in ("竖版", "横版")}
    if all(p.exists() for p in want.values()):
        note["saved"] = {k: str(p) for k, p in want.items()}
        note["cached"] = True
        return note
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=10), follow_redirects=True, headers=HEADERS) as client:
            hit = None
            for raw in names:
                name, year = search_name(raw) if raw == names[0] else (raw, None)
                if not name:
                    continue
                note.setdefault("tried", []).append(name)
                hit = await _find(client, name, year)
                if hit:
                    break
            if not hit:
                note["error"] = "IMDb 上没有找到这部片子"
                return note
            note["imdb"] = {"id": hit["id"], "title": hit.get("l"), "year": hit.get("y")}
            primary, nodes = await _images(client, hit["id"])
            chosen = pick(primary, nodes)
            for kind, img in chosen.items():
                if img is None:
                    note.setdefault("missing", []).append(kind)
                    continue
                if want[kind].exists():
                    note["saved"][kind] = str(want[kind])
                    continue
                r = await client.get(img["url"])
                r.raise_for_status()
                tmp = want[kind].with_suffix(".part")
                tmp.write_bytes(r.content)
                tmp.replace(want[kind])
                note["saved"][kind] = str(want[kind])
                note.setdefault("size", {})[kind] = f"{img['width']}x{img['height']}"
    except Exception as e:  # noqa: BLE001 - the poster is a bonus; the commentary does not depend on it
        log.info("poster download failed: %s", e)
        note["error"] = f"{type(e).__name__}: {str(e)[:150]}"
    return note


def start(src: Path, title: str = "") -> "asyncio.Task[dict[str, Any]]":
    """Starts the download in the background. The file name (or the title the user gave) is searched first."""
    names = [src.stem] + ([title.strip()] if title.strip() and title.strip() != src.stem else [])
    return asyncio.ensure_future(fetch(src.parent, src.stem, names))


async def finish(task: "asyncio.Task[dict[str, Any]] | None", src: Path, titles: list[str]) -> dict[str, Any]:
    """Waits for the background download. Posters not found by the file name are searched once more with the title the
    commentary found for the film (a file called 'video1.mp4' says nothing)."""
    if task is None:
        return {}
    try:
        note = await task
        if not note.get("saved"):
            more = [t.strip() for t in titles if t.strip() and t.strip() not in (note.get("tried") or [])
                    and t.strip() not in ("本片", "未知", "片名", src.stem)]
            if more:
                again = await fetch(src.parent, src.stem, more)
                again["tried"] = (note.get("tried") or []) + (again.get("tried") or [])
                note = again
        return note
    except Exception as e:  # noqa: BLE001
        return {"saved": {}, "error": f"{type(e).__name__}: {str(e)[:150]}"}


def summary_line(note: dict[str, Any]) -> str:
    if not note:
        return ""
    saved = note.get("saved") or {}
    if saved:
        miss = "、".join(note.get("missing") or [])
        return f"海报（IMDb {note.get('imdb', {}).get('id', '')}）：{'、'.join(saved)} 已保存到视频同目录" \
               + (f"（{miss}：该片 IMDb 上没有）" if miss else "") + "。\n"
    return f"海报：没有下载到（{note.get('error', '未知原因')}）。\n"
