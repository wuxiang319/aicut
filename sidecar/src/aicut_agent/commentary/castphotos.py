"""演员照 (cast portraits) from IMDb: who plays whom, with a photo, to tell the faces of the film apart (faces.py).

The title is found like the posters (posters.py: the suggestion service, then the GraphQL endpoint the site itself uses), from,
in this order: the IMDb id the user gave (or one an earlier episode found, kept in aicut-cast.json), the title, the folder of
a series, the file name, and the original / English titles the model knows for the Chinese one. A title is only taken when its
cast list fits the people of the film (at least two of its characters are found in our cast list): a file called "01.mp4"
found the posters of an unrelated film.

The portraits go into <folder>/aicut-演员照/ (a series: shared by its episodes) with cast.json:
{"imdb": {...}, "people": [{"actor", "character", "photo", "name" (Chinese, our cast), "emb"}]}. Never raises."""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from .posters import HEADERS, search_name, strip_episode

log = logging.getLogger("aicut.commentary.castphotos")

DIR = "aicut-演员照"
MAX_CAST = 16
MIN_MATCH = 2
KINDS = ("movie", "tvMovie", "tvSeries", "tvMiniSeries", "short", "video")


def enabled(cfg: Any, param: Any = None) -> bool:
    if param is not None:
        return bool(param)
    try:
        v = cfg.get("commentary", "cast_photos")
    except (AttributeError, KeyError, StopIteration):
        return True
    return True if v is None else bool(v)


def clean_title(text: str) -> str:
    """"【韩剧】我的有罪之人" -> "我的有罪之人"."""
    t = re.sub(r"[\[\(【（][^\]\)】）]*[\]\)】）]", " ", str(text or ""))
    return re.sub(r"\s+", " ", t).strip(" -_.")


def title_candidates(imdb_id: str, titles: list[str], series: bool) -> list[str]:
    """IMDb ids first, then the names to search with (no duplicates, no bare episode numbers)."""
    out: list[str] = []
    if re.fullmatch(r"tt\d{5,10}", (imdb_id or "").strip()):
        out.append(imdb_id.strip())
    for t in titles:
        name = clean_title(search_name(t)[0] if not series else strip_episode(t))   # "剧名 第3集" -> "剧名"
        if name and not re.fullmatch(r"[\d\s第集话話EePp]+", name) and name not in out:
            out.append(name)
    return out


def photo_url(url: str, height: int = 400) -> str:
    """An IMDb image URL scaled on their side ("…._V1_.jpg" -> "…._V1_UY400_.jpg")."""
    return re.sub(r"\._V1_.*?\.jpg$", f"._V1_UY{height}_.jpg", url) if "._V1_" in url else url


async def _search(client: httpx.AsyncClient, name: str, series: bool) -> list[str]:
    q = urllib.parse.quote(name.lower(), safe="")
    r = await client.get(f"https://v2.sg.media-imdb.com/suggestion/x/{q}.json")
    r.raise_for_status()
    hits = [h for h in r.json().get("d") or [] if str(h.get("id", "")).startswith("tt") and (h.get("qid") or "") in KINDS]
    want = ("tvSeries", "tvMiniSeries") if series else ("movie", "tvMovie")
    hits.sort(key=lambda h: (h.get("qid") not in want))
    return [h["id"] for h in hits[:3]]


async def _credits(client: httpx.AsyncClient, tid: str) -> dict[str, Any]:
    q = ('query{title(id:"%s"){titleText{text} originalTitleText{text} releaseYear{year} '
         'credits(first:%d, filter:{categories:["actor","actress"]}){edges{node{name{id nameText{text} '
         'primaryImage{url width height}} ... on Cast {characters{name}}}}}}}' % (tid, MAX_CAST + 4))
    r = await client.post("https://api.graphql.imdb.com/", json={"query": q}, headers={"Content-Type": "application/json"})
    r.raise_for_status()
    t = (r.json().get("data") or {}).get("title") or {}
    people = []
    for e in (t.get("credits") or {}).get("edges") or []:
        n = e.get("node") or {}
        nm = n.get("name") or {}
        chars = [c.get("name") for c in n.get("characters") or [] if c.get("name")]
        img = (nm.get("primaryImage") or {}).get("url")
        if chars and img:
            people.append({"actor": (nm.get("nameText") or {}).get("text", ""), "character": " / ".join(chars), "image": img})
    return {"id": tid, "title": (t.get("titleText") or {}).get("text"),
            "original": (t.get("originalTitleText") or {}).get("text"), "year": (t.get("releaseYear") or {}).get("year"),
            "people": people[:MAX_CAST]}


async def map_names(writer: Any, people: list[dict[str, Any]], cast_rows: str) -> dict[str, str]:
    """IMDb characters ("Kang Jae-hee") -> the Chinese names of our cast (姜在熙 / 강재희), by the model. {character: name}"""
    if not people or not cast_rows.strip():
        return {}
    rows = "\n".join(f"- {p['character']}（演员 {p['actor']}）" for p in people)
    user = f"""下面是 IMDb 上一部片的演员表（角色名是英文或罗马字），和我们整理的人物表（中文名，括号里是原文名）。
把能确定是同一个角色的对上（读音、原文名、身份对得上）；拿不准的不要对。

IMDb 角色：
{rows}

我们的人物表：
{cast_rows}

只输出 JSON：{{"map": [{{"character": "IMDb 上的角色名，照抄", "name": "我们人物表里的中文名，照抄"}}]}}"""
    try:
        data = await writer.ask_json("你是影视资料编辑。只输出 JSON。", user, temperature=0.1)
    except Exception as e:  # noqa: BLE001
        log.info("cast name mapping failed: %s", e)
        return {}
    chars = {p["character"] for p in people}
    return {str(m["character"]): str(m["name"]).strip() for m in ((data.get("map") if isinstance(data, dict) else data) or [])
            if isinstance(m, dict) and m.get("character") in chars and str(m.get("name") or "").strip()}


async def guess_titles(writer: Any, title: str, cast_rows: str) -> list[str]:
    """Original / English titles of a film the files call by a Chinese name (the model's own knowledge)."""
    if not title.strip():
        return []
    user = (f"影视作品的中文名：{title}\n主要人物：{cast_rows[:400]}\n"
            '它的原名和英文名是什么？不知道就留空，不要编。只输出 JSON：{"titles": ["原名", "English title"]}')
    try:
        data = await writer.ask_json("你是影视资料编辑。只输出 JSON。", user, temperature=0.1)
    except Exception:  # noqa: BLE001
        return []
    return [str(t).strip() for t in ((data.get("titles") if isinstance(data, dict) else []) or []) if str(t).strip()][:3]


async def fetch(folder: Path, writer: Any, cfg: Any, *, imdb_id: str = "", titles: list[str] | None = None,
                cast_rows: str = "", names: list[str] | None = None, series: bool = False,
                title_for_guess: str = "") -> dict[str, Any]:
    """The portraits of the cast, mapped to our names and embedded (faces.embed_images). -> the cast.json content plus a
    "note" for the report; {} people when nothing fits. Cached in <folder>/aicut-演员照/cast.json."""
    from . import faces as faces_lib

    out_dir = folder / DIR
    meta_path = out_dir / "cast.json"
    names = names or []
    note: dict[str, Any] = {}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=10), follow_redirects=True, headers=HEADERS) as client:
            if not meta.get("people"):
                tried: list[str] = []
                cands = title_candidates(imdb_id, titles or [], series)
                guessed = False
                while cands:
                    cand = cands.pop(0)
                    tried.append(cand)
                    ids = [cand] if cand.startswith("tt") and cand[2:].isdigit() else await _search(client, cand, series)
                    for tid in ids:
                        cr = await _credits(client, tid)
                        mapped = await map_names(writer, cr["people"], cast_rows) if cast_rows else {}
                        if cand.startswith("tt") or len(mapped) >= MIN_MATCH:
                            meta = {"imdb": {k: cr[k] for k in ("id", "title", "original", "year")}, "people": cr["people"]}
                            for p in meta["people"]:
                                p["name"] = mapped.get(p["character"], "")
                            break
                    if meta.get("people"):
                        break
                    if not cands and not guessed and title_for_guess:
                        guessed = True
                        cands = [t for t in await guess_titles(writer, title_for_guess, cast_rows) if t not in tried]
                note["tried"] = tried
                if not meta.get("people"):
                    note["error"] = "IMDb 上没有找到演员表对得上的条目"
                    return {"people": [], "note": note}
                out_dir.mkdir(parents=True, exist_ok=True)
                for k, p in enumerate(meta["people"]):
                    path = out_dir / f"{k + 1:02d}-{re.sub(r'[^0-9A-Za-z]+', '_', p['actor'])[:40]}.jpg"
                    if not path.exists():
                        r = await client.get(photo_url(p["image"]))
                        if r.status_code >= 400:
                            r = await client.get(p["image"])
                        r.raise_for_status()
                        path.write_bytes(r.content)
                    p["photo"] = str(path)
            elif cast_rows and any(not p.get("name") for p in meta["people"]):
                # a later episode knows more people: the characters without a name are mapped again
                mapped = await map_names(writer, [p for p in meta["people"] if not p.get("name")], cast_rows)
                for p in meta["people"]:
                    if not p.get("name") and mapped.get(p["character"]):
                        p["name"] = mapped[p["character"]]
    except Exception as e:  # noqa: BLE001 - the photos help, nothing depends on them
        log.info("cast photos failed: %s", e)
        note["error"] = f"{type(e).__name__}: {str(e)[:150]}"
        if not meta.get("people"):
            return {"people": [], "note": note}
    todo = [{"key": str(k), "path": p["photo"]} for k, p in enumerate(meta["people"]) if p.get("photo") and not p.get("emb")]
    if todo:
        try:
            for r in await faces_lib.embed_images(cfg, todo):
                meta["people"][int(r["key"])]["emb"] = r["emb"]
        except Exception as e:  # noqa: BLE001 - the photos are still shown to the vision model
            note["embed_error"] = str(e)[:150]
    if names:   # a name the cast list no longer has (the registry renamed someone) is not used
        for p in meta["people"]:
            if p.get("name") and p["name"] not in names:
                p["name"] = ""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    note.update({"imdb": meta.get("imdb"), "people": len(meta.get("people") or []),
                 "mapped": sum(1 for p in meta.get("people") or [] if p.get("name"))})
    return {**meta, "note": note}


def refs(meta: dict[str, Any]) -> list[dict[str, Any]]:
    """[{name, emb}] of the mapped portraits."""
    return [{"name": p["name"], "emb": p["emb"]} for p in meta.get("people") or [] if p.get("name") and p.get("emb")]


def portraits(meta: dict[str, Any], limit: int = 4) -> list[tuple[str, str]]:
    """[(name, data url)] of the first mapped portraits (the main cast comes first on IMDb)."""
    from .faces import _data_url

    out = []
    for p in meta.get("people") or []:
        if p.get("name") and p.get("photo"):
            url = _data_url(p["photo"])
            if url:
                out.append((p["name"], url))
        if len(out) >= limit:
            break
    return out
