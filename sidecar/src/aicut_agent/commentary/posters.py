"""Official posters from IMDb, saved next to the commentary video: <name>-海报-竖版.jpg and <name>-海报-横版.jpg.

Film (电影解说): the official posters as IMDb has them (vertical about 3:4, horizontal about 4:3 when IMDb has one).
Series (剧集解说): every episode gets its own 3:4 (1080x1440) and 4:3 (1440x1080) poster, made from the official poster of
the series with the series name and the episode ("第3集") written on it in big letters, so a fan sees from the thumbnail
which show and which episode it is. The official posters of the series are downloaded once into <folder>/aicut-海报/.

Which IMDb title: an id the caller trusts (the user's imdb_id, or the one the cast portraits confirmed, castphotos.py) is
taken as it is. Otherwise the title is searched with the suggestion service (IMDb's own web pages are behind a bot wall; the
images come from the GraphQL endpoint the site itself uses) and a hit is only taken when its name (title, original title or
one of its other titles) is the name searched for, or the model confirms it is the same work. A series only takes a series
hit. Before this, the first hit was taken: an episode file "01.mp4" got the posters of "12:01", "VIVANT 第3集" the ones of
"Friday the 13th: Part 3", and a series called by its Chinese name the poster of a movie of the same franchise.

Runs in the background beside the commentary pipeline and never raises: a missing poster is only a note in the report."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import tempfile
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger("aicut.posters")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9", "Origin": "https://www.imdb.com", "Referer": "https://www.imdb.com/",
    "x-imdb-client-name": "imdb-web-next",
}
PORTRAIT = (0.6, 0.82)     # width / height of a vertical poster (3:4 = 0.75, the usual one-sheet 2:3 = 0.67)
LANDSCAPE = (1.2, 1.9)     # 4:3 = 1.33
SERIES_KINDS = ("tvSeries", "tvMiniSeries")
FILM_KINDS = ("movie", "tvMovie", "short", "video")
SIZES = {"竖版": (1080, 1440), "横版": (1440, 1080)}   # the series posters: exactly 3:4 and 4:3
DIR = "aicut-海报"            # next to the episodes: the official posters of the series + what was made from them
META = "posters.json"
SERIES_META = "imdb.json"
VERSION = 2
MAX_HITS = 3                # search hits looked at per name
MAX_CHECKS = 4              # model confirmations per run
_JUNK = re.compile(r"(2160p|1080[pi]|720p|480p|4k|uhd|hdr\d*|dv|bluray|blu-ray|bdrip|brrip|web-?dl|webrip|hdtv|dvdrip|"
                   r"x26[45]|h\.?26[45]|hevc|avc|10bit|aac\d*(\.\d)?|ddp?\d(\.\d)?|dts(-hd)?|atmos|remux|proper|extended|"
                   r"unrated|imax|国语|粤语|中字|双语|中英|简繁|修复版|高清|蓝光)", re.I)
# where the episode / season part of a name starts ("Show.S01E03.Pilot", "剧名 第3集", "Show EP07", "Show Season 2")
_EP_CUT = re.compile(r"(?<![A-Za-z])[Ss]\d{1,2}\s*[Ee][Pp]?\s*\d{1,4}|第\s*[\d一二三四五六七八九十百零两]+\s*[集话話回期季部]"
                     r"|(?<![A-Za-z])[Ee][Pp]?\s*\d{1,4}(?!\d)|(?<![A-Za-z])(?:[Ss]|Season\s*)\d{1,2}(?![\dA-Za-z])", re.I)
_GENERIC = {"新建文件夹", "下载", "视频", "剧集", "电视剧", "桌面", "本片", "未知", "片名", "downloads", "download", "videos",
            "video", "desktop", "movies", "tv", "series", "新建文件夹2"}
_SEP = " ·・:：-—|/"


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


def strip_episode(text: str) -> str:
    """"Show S01E03 Pilot" / "剧名 第3集" / "VIVANT 03" -> the name of the series."""
    s = re.sub(r"[._]+", " ", str(text or "")).strip()
    m = _EP_CUT.search(s)
    if m:
        head = s[:m.start()]
        s = head if head.strip(_SEP) else _EP_CUT.sub(" ", s)
    s = re.sub(r"(?<=\S)[\s\-_]+\d{1,3}$", "", s.strip())   # a bare episode number at the end
    return re.sub(r"\s+", " ", s).strip(_SEP + "《》「」\"'")


def clean_name(text: str) -> str:
    """A file, folder or title -> the name to search for / to show (no quality tags, year, episode, sort prefix)."""
    s = strip_episode(search_name(str(text or ""))[0])
    if has_cjk(s):   # "Z-【韩剧】再婚皇后": the "Z-" only sorts the folder
        s = re.sub(r"^[A-Za-z0-9]{1,3}\s*[-_]\s*", "", s)
    return s


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", str(t or "")).lower()
    t = re.sub(r"^(the|a|an)\s+", "", t)
    return re.sub(r"[\W_]+", "", t)


def usable(name: str) -> bool:
    n = _norm(name)
    return len(n) >= 2 and not n.isdigit() and n not in _GENERIC


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf" for c in str(text or ""))


def same_title(name: str, titles: list[str]) -> bool:
    """The searched name is one of the titles (spacing, case, punctuation and a leading "The" do not count)."""
    n = _norm(name)
    if len(n) < 2 or n.isdigit():
        return False
    for t in titles:
        m = _norm(t)
        if not m:
            continue
        if n == m:
            return True
        short, long_ = sorted((n, m), key=len)
        if len(short) >= 3 and short in long_ and len(short) / len(long_) >= 0.6:
            return True
    return False


def valid_id(tid: str) -> str:
    tid = str(tid or "").strip()
    return tid if re.fullmatch(r"tt\d{5,10}", tid) else ""


# ---- IMDb ------------------------------------------------------------------------------------------------------------

def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(25, connect=10), follow_redirects=True, headers=HEADERS)


async def _suggest(client: httpx.AsyncClient, name: str, series: bool, year: int | None = None) -> list[dict[str, Any]]:
    """Search hits of the right kind: a series only gets series; a film prefers films (and the year when it is known)."""
    q = urllib.parse.quote(name.lower(), safe="")
    r = await client.get(f"https://v2.sg.media-imdb.com/suggestion/x/{q}.json")
    r.raise_for_status()
    hits = [h for h in r.json().get("d") or [] if str(h.get("id", "")).startswith("tt")
            and (h.get("qid") or "") in SERIES_KINDS + FILM_KINDS]
    if series:
        hits = [h for h in hits if h.get("qid") in SERIES_KINDS]
    else:
        hits.sort(key=lambda h: h.get("qid") not in FILM_KINDS)
    if year:
        hits.sort(key=lambda h: not (h.get("y") and abs(int(h["y"]) - year) <= 1))
    return hits


_LOOKUP = ('query{title(id:"%s"){id titleText{text} originalTitleText{text} titleType{id} releaseYear{year} '
           'akas(first:100){edges{node{text country{id}}}} primaryImage{url width height} '
           'images(first:100,filter:{types:["poster"]}){edges{node{url width height}}}}}')


async def lookup(client: httpx.AsyncClient, tid: str) -> dict[str, Any] | None:
    r = await client.post("https://api.graphql.imdb.com/", json={"query": _LOOKUP % tid},
                          headers={"Content-Type": "application/json"})
    r.raise_for_status()
    t = (r.json().get("data") or {}).get("title")
    if not t:
        return None
    akas = [{"text": (e.get("node") or {}).get("text") or "", "country": ((e.get("node") or {}).get("country") or {}).get("id")}
            for e in (t.get("akas") or {}).get("edges") or []]
    return {"id": t.get("id") or tid, "title": (t.get("titleText") or {}).get("text") or "",
            "original": (t.get("originalTitleText") or {}).get("text") or "",
            "type": (t.get("titleType") or {}).get("id") or "", "year": (t.get("releaseYear") or {}).get("year"),
            "akas": [a for a in akas if a["text"]], "primary": t.get("primaryImage"),
            "posters": [e["node"] for e in (t.get("images") or {}).get("edges") or [] if (e.get("node") or {}).get("url")]}


def titles_of(info: dict[str, Any]) -> list[str]:
    return [x for x in [info.get("title"), info.get("original")] + [a["text"] for a in info.get("akas") or []] if x]


def zh_title(info: dict[str, Any] | None) -> str:
    """The Chinese title IMDb has (mainland first)."""
    for country in ("CN", "SG", "TW", "HK"):
        for a in (info or {}).get("akas") or []:
            if a.get("country") == country and has_cjk(a["text"]):
                return a["text"]
    return ""


Confirm = Callable[[str, dict[str, Any]], Awaitable[bool]]


def model_check(writer: Any) -> Confirm | None:
    """Asks the model whether a search hit is the work the name means (a Chinese name is often not among the IMDb titles)."""
    if writer is None or not hasattr(writer, "ask_json"):
        return None
    used = {"n": 0}

    async def check(name: str, info: dict[str, Any]) -> bool:
        if used["n"] >= MAX_CHECKS:
            return False
        used["n"] += 1
        kind = "剧集" if info.get("type") in SERIES_KINDS else "电影"
        akas = list(dict.fromkeys(a["text"] for a in info.get("akas") or []))[:8]
        user = (f"片名：{name}\nIMDb 条目：{info.get('title')}（原名 {info.get('original') or '同上'}，{kind}，"
                f"{info.get('year') or '年份不详'}）" + (f"，其他译名：{'、'.join(akas)}" if akas else "") +
                '\n这个 IMDb 条目是不是这部作品本身（不是同系列的另一部、不是同名的别的作品）？拿不准就答 false。'
                '只输出 JSON：{"same": true 或 false}')
        try:
            data = await writer.ask_json("你是影视资料编辑。只输出 JSON。", user, temperature=0.1)
        except Exception as e:  # noqa: BLE001
            log.info("poster title check failed: %s", e)
            return False
        return isinstance(data, dict) and data.get("same") is True
    return check


async def resolve(client: httpx.AsyncClient, names: list[str], *, series: bool, note: dict[str, Any],
                  imdb_id: str = "", year: int | None = None, confirm: Confirm | None = None) -> dict[str, Any] | None:
    """The IMDb title: a trusted id as it is; else the first search hit whose name fits (or the model confirms)."""
    tid = valid_id(imdb_id)
    if tid:
        info = await lookup(client, tid)
        if info:
            note["how"] = "id"
            return info
    seen: set[str] = set()
    for name in names:
        if not usable(name) or _norm(name) in {_norm(t) for t in note.get("tried") or []}:
            continue
        note.setdefault("tried", []).append(name)
        for h in (await _suggest(client, name, series, year))[:MAX_HITS]:
            if h["id"] in seen:
                continue
            seen.add(h["id"])
            info = await lookup(client, h["id"])
            if not info:
                continue
            if same_title(name, titles_of(info) + [h.get("l") or ""]):
                note["how"] = "name"
                return info
            if confirm is not None and await confirm(name, info):
                note["how"] = "model"
                return info
            note.setdefault("rejected", []).append(f"{name} ≠ {info['title']} ({info['id']})")
    return None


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
    if vertical is None and horizontal is None and primary and primary.get("url") and primary.get("width"):
        vertical = primary   # an odd shape (square...) is still the official poster; the series layout fits it in
    return {"竖版": vertical, "横版": horizontal}


def _scaled(url: str, kind: str) -> str:
    """IMDb scales on their side: "…._V1_.jpg" -> "…._V1_UY1800_.jpg" (originals can be 20 MB)."""
    return re.sub(r"\._V1_.*?\.jpg$", "._V1_UY1800_.jpg" if kind == "竖版" else "._V1_UX1800_.jpg", url) \
        if "._V1_" in url else url


async def _download(client: httpx.AsyncClient, url: str, path: Path, scaled: str | None = None) -> None:
    r = await client.get(scaled) if scaled and scaled != url else None
    if r is None or r.status_code >= 400:
        r = await client.get(url)
    r.raise_for_status()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(r.content)
    tmp.replace(path)


def _info_note(info: dict[str, Any]) -> dict[str, Any]:
    return {"id": info["id"], "title": info.get("title"), "original": info.get("original"), "year": info.get("year"),
            "type": info.get("type"), "zh": zh_title(info)}


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


# ---- film: the official posters as they are ---------------------------------------------------------------------------

async def fetch(out_dir: Path, stem: str, names: list[str], *, imdb_id: str = "", confirm: Confirm | None = None) -> dict[str, Any]:
    """Film: saves the posters into `out_dir` as '<stem>-海报-竖版.jpg' / '<stem>-海报-横版.jpg'. `names`: the file-name
    based guess first, other names of the film after it. -> a note for the report; never raises."""
    note: dict[str, Any] = {"saved": {}}
    want = {k: out_dir / f"{stem}-海报-{k}.jpg" for k in ("竖版", "横版")}
    meta_path = out_dir / DIR / META
    meta = _read(meta_path)
    done = (meta.get("files") or {}).get(stem) or {}
    tid = valid_id(imdb_id)
    if done.get("v") == VERSION and done.get("imdb") and (not tid or tid == done["imdb"]) \
            and done.get("saved") and all(Path(p).exists() for p in done["saved"].values()):
        return {"saved": done["saved"], "cached": True, "imdb": done.get("info") or {"id": done["imdb"]}}
    try:
        async with _client() as client:
            year = search_name(names[0])[1] if names else None
            info = await resolve(client, [search_name(n)[0] if i == 0 else n for i, n in enumerate(names)], series=False,
                                 note=note, imdb_id=tid, year=year, confirm=confirm)
            if not info:
                note["error"] = "IMDb 上没有找到名字对得上的这部片子"
                return note
            note["imdb"] = _info_note(info)
            for kind, img in pick(info["primary"], info["posters"]).items():
                if img is None:
                    note.setdefault("missing", []).append(kind)
                    continue
                await _download(client, img["url"], want[kind])
                note["saved"][kind] = str(want[kind])
                note.setdefault("size", {})[kind] = f"{img['width']}x{img['height']}"
            for kind in note.get("missing") or []:   # an old poster of another title must not stay beside this one
                want[kind].unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 - the poster is a bonus; the commentary does not depend on it
        log.info("poster download failed: %s", e)
        note["error"] = f"{type(e).__name__}: {str(e)[:150]}"
    if note["saved"] and note.get("imdb"):
        meta.setdefault("files", {})[stem] = {"v": VERSION, "imdb": note["imdb"]["id"], "info": note["imdb"],
                                              "saved": note["saved"]}
        _write(meta_path, meta)
    return note


# ---- series: the official poster of the series, with the name and the episode on it ----------------------------------

async def fetch_series(folder: Path, names: list[str], *, imdb_id: str = "", confirm: Confirm | None = None) -> dict[str, Any]:
    """The official posters of the series in <folder>/aicut-海报/ (once for all episodes). -> note with "imdb" and "base"
    ({kind: path}); never raises."""
    note: dict[str, Any] = {}
    d = folder / DIR
    meta = _read(d / SERIES_META)
    tid = valid_id(imdb_id)
    files = {k: p for k, p in (meta.get("base") or {}).items() if Path(p).exists()}
    if meta.get("id") and (not tid or tid == meta["id"]) and files and len(files) == len(meta.get("base") or {}):
        return {"imdb": meta.get("info") or {"id": meta["id"]}, "base": files, "cached": True}
    try:
        async with _client() as client:
            info = await resolve(client, names, series=True, note=note, imdb_id=tid, confirm=confirm)
            if not info:
                note["error"] = "IMDb 上没有找到名字对得上的这部剧"
                return note
            note["imdb"] = _info_note(info)
            base: dict[str, str] = {}
            for kind, img in pick(info["primary"], info["posters"]).items():
                if img is None:
                    continue
                path = d / f"{info['id']}-{kind}.jpg"
                if not path.exists():
                    await _download(client, img["url"], path, _scaled(img["url"], kind))
                base[kind] = str(path)
                note.setdefault("size", {})[kind] = f"{img['width']}x{img['height']}"
            if not base:
                note["error"] = f"IMDb 上这部剧（{info['id']}）没有海报"
                return note
            note["base"] = base
            _write(d / SERIES_META, {"id": info["id"], "info": note["imdb"], "base": base})
    except Exception as e:  # noqa: BLE001
        log.info("series poster download failed: %s", e)
        note["error"] = f"{type(e).__name__}: {str(e)[:150]}"
    return note


def series_names(src: Path, given: str) -> list[str]:
    """Names to search the series with: the title the user gave, the folder, the file name (each without the episode)."""
    out: list[str] = []
    for raw in (given, src.parent.name, src.stem):
        n = clean_name(raw)
        if usable(n) and _norm(n) not in {_norm(x) for x in out}:
            out.append(n)
    return out


def display_name(*, given: str, folder: str, info: dict[str, Any] | None, guessed: str, stem: str) -> str:
    """The series name written on the poster: the user's title; a Chinese folder name (what the fans call it); IMDb's
    Chinese title; the title the model found; IMDb's title; the file name."""
    folder_name = clean_name(folder)
    for cand in (clean_name(given), folder_name if has_cjk(folder_name) else "", (info or {}).get("zh") or "",
                 clean_name(guessed), (info or {}).get("title") or "", clean_name(stem)):
        if cand and usable(cand):
            return cand.strip()
    return ""


def episode_label(src: Path, titles: list[str]) -> str:
    """"第3集" ("第2季 第3集" from the second season on) from the file name, else from a title."""
    from .series import episode_number   # here: series.py imports the pipeline, which imports this module

    num = episode_number(src.name)
    if num is None:
        for t in titles:
            m = re.search(r"第\s*(\d{1,4})\s*[集话話回期]", str(t or ""))
            if m:
                num = int(m.group(1))
                break
    if num is None:
        return ""
    m = re.search(r"(?<![A-Za-z])[Ss](\d{1,2})\s*[Ee]", src.stem)
    season = int(m.group(1)) if m else 0
    return (f"第{season}季 " if season > 1 else "") + f"第{num}集"


def _em(text: str) -> float:
    """Width of a text in font sizes (CJK one, Latin about 0.6)."""
    return sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.32 if c.isspace() else 0.62 for c in text)


def split_name(name: str) -> list[str]:
    """Two lines for a long name: at the separator nearest the middle, else in the middle."""
    half = _em(name) / 2
    cuts = [i for i, c in enumerate(name) if c in _SEP and 0 < i < len(name) - 1]
    if cuts:
        i = min(cuts, key=lambda k: abs(_em(name[:k]) - half))
        a, b = name[:i].strip(_SEP), name[i + 1:].strip(_SEP)
    else:
        acc, i = 0.0, 0
        while i < len(name) and acc + _em(name[i]) <= half + 0.01:
            acc += _em(name[i])
            i += 1
        a, b = name[:i].strip(), name[i:].strip()
    return [a, b] if a and b else [name]


def layout(out_size: tuple[int, int], base_size: tuple[int, int], name: str, episode: str) -> dict[str, Any]:
    """Where the poster and the texts go. mode: "cover" (the poster fills the frame), "fill" (the poster fitted over a
    blurred copy of itself) or "side" (4:3 from a vertical poster: the poster on the left, the texts on the right).
    -> {"mode", "poster": (x, y, w, h) | None, "band": y | None, "lines": [(text, size, y)], "episode": (text, size, y,
    pad) | None, "area": (x0, width)}"""
    W, H = out_size
    r = base_size[0] / max(1, base_size[1])
    portrait = H > W
    if (0.62 <= r <= 0.85) if portrait else (1.15 <= r <= 1.85):
        mode, poster = "cover", None
    elif portrait:
        pw = W
        ph = int(min(H * 0.6, pw / r))
        pw = int(ph * r)
        mode, poster = "fill", ((W - pw) // 2, int((H * 0.6 - ph) / 2), pw, ph)
    else:
        ph = int(H * 0.88)
        pw = int(min(W * 0.5, ph * r))
        ph = int(pw / r)
        mode, poster = "side", (int(W * 0.05), (H - ph) // 2, pw, ph)
    if mode == "side":
        x0 = poster[0] + poster[2] + int(W * 0.04)
        aw = int(W * 0.95) - x0
        name_max, ep_fs = H * 0.12, H * 0.09
    else:
        x0, aw = int(W * 0.05), int(W * 0.9)
        name_max, ep_fs = (H * 0.095, H * 0.075) if portrait else (H * 0.11, H * 0.09)
    lines = [name] if name else []
    fs = name_max
    if name:
        fs = min(name_max, aw / max(0.5, _em(name)))
        if fs < name_max * 0.62:
            two = split_name(name)
            if len(two) == 2:
                lines = two
                fs = min(name_max, aw / max(_em(x) for x in two))
        fs = max(H * 0.03, fs)
    fs, ep_fs = int(fs), int(min(ep_fs, aw / max(0.5, _em(episode)) * 0.85)) if episode else 0
    line_h = int(fs * 1.22)
    pad = int(ep_fs * 0.28)
    gap = int(H * 0.035)
    block = len(lines) * line_h + ((gap + ep_fs + 2 * pad) if episode else 0)
    y0 = (H - block) // 2 if mode == "side" else int(H * 0.94) - block
    out_lines = [(t, fs, y0 + k * line_h) for k, t in enumerate(lines)]
    ep = (episode, ep_fs, y0 + len(lines) * line_h + (gap + pad if lines else pad), pad) if episode else None
    band = None if mode == "side" else max(0, y0 - int(H * 0.05))
    return {"mode": mode, "poster": poster, "band": band, "lines": out_lines, "episode": ep, "area": (x0, aw)}


def _fpath(p: Path | str) -> str:
    return "'" + str(p).replace("\\", "/").replace(":", "\\:").replace("'", "") + "'"


def poster_graph(out_size: tuple[int, int], base_size: tuple[int, int], name: str, episode: str, font: str,
                 tmp: Path) -> str:
    """filter_complex: the official poster laid out at out_size with the name and the episode in big letters. The texts go
    through files in `tmp` (no escaping of the name inside the filter)."""
    W, H = out_size
    lay = layout(out_size, base_size, name, episode)
    if lay["mode"] == "cover":
        parts = [f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1[base]"]
    else:
        x, y, pw, ph = lay["poster"]
        parts = [f"[0:v]split[a][b]",
                 f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=36,"
                 f"eq=brightness=-0.18:saturation=0.9[bg]",
                 f"[b]scale={pw}:{ph}:flags=lanczos[fg]", f"[bg][fg]overlay={x}:{y},setsar=1[base]"]
    draw: list[str] = []
    if lay["band"] is not None:   # a darker lower part, in two steps, so the letters read on any poster
        b = lay["band"]
        draw += [f"drawbox=x=0:y={b}:w={W}:h={H - b}:color=black@0.30:t=fill",
                 f"drawbox=x=0:y={b + (H - b) // 4}:w={W}:h={H - b - (H - b) // 4}:color=black@0.35:t=fill"]
    x0, aw = lay["area"]
    ff = _fpath(font)
    for k, (text, fs, y) in enumerate(lay["lines"]):
        f = tmp / f"name{k}.txt"
        f.write_text(text, encoding="utf-8")
        draw.append(f"drawtext=fontfile={ff}:textfile={_fpath(f)}:fontsize={fs}:fontcolor=white:"
                    f"borderw={max(3, fs // 14)}:bordercolor=black@0.85:shadowx={max(2, fs // 24)}:"
                    f"shadowy={max(2, fs // 24)}:shadowcolor=black@0.6:x={x0}+({aw}-text_w)/2:y={y}")
    if lay["episode"]:
        text, fs, y, pad = lay["episode"]
        f = tmp / "episode.txt"
        f.write_text(text, encoding="utf-8")
        draw.append(f"drawtext=fontfile={ff}:textfile={_fpath(f)}:fontsize={fs}:fontcolor=0x141414:box=1:"
                    f"boxcolor=0xFFD21F:boxborderw={pad}:x={x0}+({aw}-text_w)/2:y={y}")
    parts.append("[base]" + (",".join(draw) if draw else "null") + "[out]")
    return ";".join(parts)


def _image_size(path: Path) -> tuple[int, int] | None:
    """Width and height of a JPEG / PNG from its header (no imaging library in the sidecar)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    i = 2
    while data[:2] == b"\xff\xd8" and i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + seg
    return None


def _render(exe: str, env: dict[str, str], base: Path, out: Path, out_size: tuple[int, int], name: str, episode: str,
            font: str) -> None:
    size = _image_size(base)
    if not size:
        raise RuntimeError(f"读不出海报尺寸：{base.name}")
    with tempfile.TemporaryDirectory(prefix="aicut-poster-") as td:
        graph = poster_graph(out_size, size, name, episode, font, Path(td))
        tmp_out = Path(td) / "out.jpg"
        p = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-i", str(base), "-filter_complex", graph,
                            "-map", "[out]", "-frames:v", "1", "-q:v", "2", str(tmp_out)],
                           capture_output=True, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode != 0 or not tmp_out.exists():
            raise RuntimeError(f"ffmpeg：{p.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_out), str(out))


def _font(cfg: Any) -> str | None:
    from .merge import find_font   # merge.py imports series.py, which imports the pipeline

    return find_font(cfg)


async def render_series(cfg: Any, note: dict[str, Any], src: Path, name: str, episode: str) -> dict[str, Any]:
    """The 3:4 and 4:3 posters of one episode next to it, from the series posters in note["base"]. The horizontal one is
    made from the horizontal official poster when IMDb has one, else from the vertical one (and the other way round)."""
    base = {k: Path(p) for k, p in (note.get("base") or {}).items()}
    want = {k: src.parent / f"{src.stem}-海报-{k}.jpg" for k in SIZES}
    meta_path = src.parent / DIR / META
    meta = _read(meta_path)
    stamp = {"v": VERSION, "imdb": (note.get("imdb") or {}).get("id"), "name": name, "episode": episode,
             "base": {k: str(p) for k, p in base.items()}}
    done = (meta.get("files") or {}).get(src.stem) or {}
    if {k: done.get(k) for k in stamp} == stamp and all(p.exists() for p in want.values()):
        note["saved"] = {k: str(p) for k, p in want.items()}
        note["cached"] = True
        return note
    from ..ai.audio import find_ffmpeg

    exe, env = find_ffmpeg(cfg)
    font = _font(cfg)
    if not font:
        raise RuntimeError("没有找到中文字体，海报上没法写剧名（可在配置 [merge] font 里指定字体文件）")
    saved: dict[str, str] = {}
    for kind, size in SIZES.items():
        src_img = base.get(kind) or base.get("竖版" if kind == "横版" else "横版")
        if src_img is None:
            continue
        await asyncio.to_thread(_render, exe, env, src_img, want[kind], size, name, episode, font)
        saved[kind] = str(want[kind])
    note["saved"] = saved
    note["text"] = {"name": name, "episode": episode}
    meta.setdefault("files", {})[src.stem] = stamp
    _write(meta_path, meta)
    return note


# ---- the pipeline's entry points -------------------------------------------------------------------------------------

def start(src: Path, title: str = "", *, series: bool = False, imdb_id: str = "",
          writer: Any = None) -> "asyncio.Task[dict[str, Any]]":
    """Starts the download in the background. Film: the file name, then the title the user gave. Series: the series name
    from the title, the folder and the file name; the official posters of the series only (finish() writes on them)."""
    confirm = model_check(writer)
    if series:
        return asyncio.ensure_future(fetch_series(src.parent, series_names(src, title), imdb_id=imdb_id, confirm=confirm))
    names = [src.stem] + ([title.strip()] if title.strip() and title.strip() != src.stem else [])
    return asyncio.ensure_future(fetch(src.parent, src.stem, names, imdb_id=imdb_id, confirm=confirm))


async def _more_titles(writer: Any, name: str) -> list[str]:
    """Original / English titles the model knows for a Chinese name (IMDb is searched in English)."""
    if writer is None or not name or not has_cjk(name):
        return []
    from .castphotos import guess_titles   # castphotos imports this module

    try:
        return await guess_titles(writer, name, "")
    except Exception:  # noqa: BLE001
        return []


async def finish(task: "asyncio.Task[dict[str, Any]] | None", src: Path, titles: list[str], *, series: bool = False,
                 cfg: Any = None, writer: Any = None, imdb_id: str = "", given: str = "") -> dict[str, Any]:
    """Waits for the background download. `imdb_id`: a title known by now to be right (the cast portraits fit it): it
    replaces what the search found. Not found by the file name: searched once more with the titles the commentary found
    (a file called 'video1.mp4' says nothing) and their original / English titles. Series: the episode posters are
    made here, when the name of the series is known."""
    if task is None:
        return {}
    try:
        note = await task
        tid = valid_id(imdb_id)
        confirm = model_check(writer)
        found = (note.get("imdb") or {}).get("id")
        if series:
            if tid and tid != found:   # the cast portraits (or the user) say which title it is
                note = await fetch_series(src.parent, [], imdb_id=tid)
                if found:
                    note["replaced"] = found
            if not note.get("base"):
                more = [clean_name(t) for t in titles] + [t for t in await _more_titles(
                    writer, display_name(given=given, folder=src.parent.name, info=None, guessed=titles[0] if titles else "",
                                         stem=src.stem)) if t]
                more = [t for t in dict.fromkeys(more) if usable(t) and t not in (note.get("tried") or [])]
                if more:
                    again = await fetch_series(src.parent, more, confirm=confirm)
                    again["tried"] = (note.get("tried") or []) + (again.get("tried") or [])
                    note = again
            if not note.get("base"):
                note.setdefault("saved", {})
                return note
            name = display_name(given=given, folder=src.parent.name, info=note.get("imdb"),
                                guessed=titles[0] if titles else "", stem=src.stem)
            try:
                return await render_series(cfg, note, src, name, episode_label(src, [given, *titles]))
            except Exception as e:  # noqa: BLE001
                log.info("series poster render failed: %s", e)
                return {**note, "saved": {}, "error": f"做海报失败：{str(e)[:200]}"}
        if tid and tid != found:
            note = await fetch(src.parent, src.stem, [], imdb_id=tid)
        if not note.get("saved"):
            more = [t.strip() for t in titles if t.strip() and t.strip() not in (note.get("tried") or [])
                    and t.strip() not in ("本片", "未知", "片名", src.stem)]
            for t in list(more):
                more += [x for x in await _more_titles(writer, t) if x not in more]
            if more:
                again = await fetch(src.parent, src.stem, more, confirm=confirm)
                again["tried"] = (note.get("tried") or []) + (again.get("tried") or [])
                note = again
        return note
    except Exception as e:  # noqa: BLE001
        return {"saved": {}, "error": f"{type(e).__name__}: {str(e)[:150]}"}


def summary_line(note: dict[str, Any]) -> str:
    if not note:
        return ""
    saved = note.get("saved") or {}
    imdb = note.get("imdb") or {}
    if saved:
        miss = "、".join(note.get("missing") or [])
        what = f"IMDb {imdb.get('id', '')} {imdb.get('title') or ''}".strip()
        text = note.get("text") or {}
        shown = f"{text.get('name', '')} {text.get('episode', '')}".strip()
        label = f"，标注“{shown}”" if shown else ""
        return f"海报（{what}{label}）：{'、'.join(saved)} 已保存到视频同目录" \
               + (f"（{miss}：该片 IMDb 上没有）" if miss else "") + "。\n"
    return f"海报：没有下载到（{note.get('error', '未知原因')}）。\n"
