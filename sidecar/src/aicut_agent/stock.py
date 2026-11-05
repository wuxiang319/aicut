"""在线素材: search free stock video, images, music and sound effects, preview, and download into
a local library with source/license notes.

Providers (keys in config [stock], all free):
    pexels    video, image   https://www.pexels.com/api/
    pixabay   video, image   https://pixabay.com/api/docs/
    freesound music, sfx     https://freesound.org/apiv2/apply/  (downloads the HQ MP3 preview;
                             the original file needs OAuth2)
    jamendo   music          https://devportal.jamendo.com  (whole songs, CC licenses; MP3)

Every result is a plain dict (see _item) with an id such as "pexels-video-32712482" that is
enough to fetch it again. Search results are cached for a day (the APIs ask for it and it saves
quota); downloads go to <library>/<kind>/ with a JSON note next to each file.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from .config import Config, work_dir

KINDS = ("video", "image", "music", "sfx")
PROVIDERS = {"pexels": ("video", "image"), "pixabay": ("video", "image"), "freesound": ("music", "sfx"),
             "jamendo": ("music",)}
KEYS = {"pexels": "pexels_key", "pixabay": "pixabay_key", "freesound": "freesound_key",
        "jamendo": "jamendo_client_id"}
KIND_NAMES = {"video": "视频", "image": "图片", "music": "配乐", "sfx": "音效"}
CACHE_TTL = 24 * 3600
INDEX_MAX = 3000
UA = "AICut/0.1 (personal video editor)"
FONT = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
# Freesound duration filters when the caller gives none
SFX_MAX_SEC, MUSIC_MIN_SEC = 30.0, 30.0


class StockError(RuntimeError):
    pass


# --- small helpers ----------------------------------------------------------------------

def library_dir(cfg: Config) -> Path:
    custom = cfg.get("stock", "library")
    base = Path(custom) if custom else Path(
        os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "stock"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _state_dir(cfg: Config) -> Path:
    d = work_dir(cfg) / "stock"
    d.mkdir(parents=True, exist_ok=True)
    return d


def orientation_of(w: int | None, h: int | None) -> str:
    if not w or not h:
        return ""
    r = w / h
    return "landscape" if r > 1.1 else "portrait" if r < 0.9 else "square"


def slug(text: str, n: int = 40) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", text or "", flags=re.UNICODE).strip("-_").lower()
    return s[:n].strip("-") or "item"


def fmt_duration(sec: float | None) -> str:
    if not sec:
        return ""
    s = int(round(sec))
    return f"{s // 60}:{s % 60:02d}"


def _cc_name(url: str) -> str:
    u = (url or "").lower()
    if "publicdomain/zero" in u:
        return "CC0（公有领域）"
    m = re.search(r"licenses/([a-z-]+)/(\d\.\d)", u)
    if m:
        name = "CC " + m.group(1).upper() + " " + m.group(2)
        return name + ("（不可商用，需署名）" if "nc" in m.group(1) else "（需署名）")
    if "sampling+" in u:
        return "Sampling+"
    return url or "见原页面"


def _item(provider: str, kind: str, native_id: Any, **kw: Any) -> dict[str, Any]:
    item = {"id": f"{provider}-{kind}-{native_id}", "provider": provider, "kind": kind,
            "title": "", "author": "", "author_url": "", "page_url": "", "license": "",
            "license_url": "", "thumb": "", "preview": "", "duration": None, "width": None,
            "height": None, "tags": [], "files": []}
    item.update({k: v for k, v in kw.items() if v is not None})
    item["orientation"] = orientation_of(item["width"], item["height"])
    return item


def parse_id(item_id: str) -> tuple[str, str, str]:
    parts = (item_id or "").split("-", 2)
    if len(parts) != 3 or parts[0] not in PROVIDERS or parts[1] not in PROVIDERS[parts[0]]:
        raise StockError(f"不认识的素材 id：{item_id}（应为 search_stock 返回的 id，如 pexels-video-123）")
    return parts[0], parts[1], parts[2]


# --- provider adapters ------------------------------------------------------------------

def _pexels_video(v: dict[str, Any]) -> dict[str, Any]:
    files = sorted(({"url": f["link"], "width": f.get("width"), "height": f.get("height"),
                     "size": f.get("size")} for f in v.get("video_files", [])
                    if f.get("link") and f.get("file_type", "video/mp4") == "video/mp4" and f.get("width")),
                   key=lambda f: f["width"] * f["height"])
    preview = next((f["url"] for f in files if min(f["width"], f["height"]) >= 360), files[0]["url"] if files else "")
    user = v.get("user") or {}
    title = re.sub(r"[-_]+", " ", (v.get("url") or "").rstrip("/").split("/")[-1])
    title = re.sub(r"\s\d+$", "", title).strip()
    return _item("pexels", "video", v["id"], title=title or f"Pexels {v['id']}", author=user.get("name", ""),
                 author_url=user.get("url", ""), page_url=v.get("url", ""),
                 license="Pexels 许可（免费，可商用，不必署名）", license_url="https://www.pexels.com/license/",
                 thumb=v.get("image", ""), preview=preview, duration=v.get("duration"),
                 width=v.get("width"), height=v.get("height"), tags=v.get("tags") or [], files=files)


def _pexels_photo(p: dict[str, Any]) -> dict[str, Any]:
    src = p.get("src") or {}
    orig = src.get("original", "")
    w, h = p.get("width") or 0, p.get("height") or 0
    files = []
    if orig:
        for q, edge in (("sd", 1280), ("hd", 2560)):
            if max(w, h) > edge:
                scale = edge / max(w, h)
                files.append({"url": f"{orig}?auto=compress&cs=tinysrgb&{'w' if w >= h else 'h'}={edge}",
                              "width": round(w * scale), "height": round(h * scale)})
        files.append({"url": orig, "width": w, "height": h})
    return _item("pexels", "image", p["id"], title=p.get("alt") or f"Pexels {p['id']}",
                 author=p.get("photographer", ""), author_url=p.get("photographer_url", ""),
                 page_url=p.get("url", ""), license="Pexels 许可（免费，可商用，不必署名）",
                 license_url="https://www.pexels.com/license/", thumb=src.get("medium") or src.get("small", ""),
                 preview=src.get("large", ""), width=w, height=h, files=files)


def _pixabay_video(v: dict[str, Any]) -> dict[str, Any]:
    vids = v.get("videos") or {}
    files = sorted(({"url": f["url"], "width": f.get("width"), "height": f.get("height"), "size": f.get("size")}
                    for f in vids.values() if f.get("url") and f.get("width")),
                   key=lambda f: f["width"] * f["height"])
    big = files[-1] if files else {}
    thumb = (vids.get("small") or vids.get("tiny") or {}).get("thumbnail", "")
    tags = [t.strip() for t in (v.get("tags") or "").split(",") if t.strip()]
    return _item("pixabay", "video", v["id"], title=", ".join(tags[:3]) or f"Pixabay {v['id']}",
                 author=v.get("user", ""), author_url=v.get("userURL", ""), page_url=v.get("pageURL", ""),
                 license="Pixabay 许可（免费，可商用，不必署名）", license_url="https://pixabay.com/service/license-summary/",
                 thumb=thumb, preview=(vids.get("tiny") or vids.get("small") or {}).get("url", ""),
                 duration=v.get("duration"), width=big.get("width"), height=big.get("height"), tags=tags,
                 files=files)


def _pixabay_photo(p: dict[str, Any]) -> dict[str, Any]:
    tags = [t.strip() for t in (p.get("tags") or "").split(",") if t.strip()]
    w, h = p.get("imageWidth") or 0, p.get("imageHeight") or 0
    files = []
    for key, edge in (("webformatURL", 640), ("largeImageURL", 1280), ("fullHDURL", 1920), ("imageURL", 0)):
        if p.get(key):
            scale = min(1.0, edge / max(w, h)) if edge and max(w, h) else 1.0
            files.append({"url": p[key], "width": round(w * scale), "height": round(h * scale)})
    return _item("pixabay", "image", p["id"], title=", ".join(tags[:3]) or f"Pixabay {p['id']}",
                 author=p.get("user", ""), author_url=p.get("userURL", ""), page_url=p.get("pageURL", ""),
                 license="Pixabay 许可（免费，可商用，不必署名）", license_url="https://pixabay.com/service/license-summary/",
                 thumb=p.get("webformatURL") or p.get("previewURL", ""), preview=p.get("webformatURL", ""),
                 width=w, height=h, tags=tags, files=files)


FREESOUND_FIELDS = "id,name,username,duration,license,previews,images,tags,url,avg_rating,num_downloads"


def _freesound(s: dict[str, Any], kind: str) -> dict[str, Any]:
    pv = s.get("previews") or {}
    img = s.get("images") or {}
    mp3 = pv.get("preview-hq-mp3") or pv.get("preview-lq-mp3") or ""
    lic = s.get("license", "")
    return _item("freesound", kind, s["id"], title=s.get("name") or f"Freesound {s['id']}",
                 author=s.get("username", ""), author_url=f"https://freesound.org/people/{s.get('username', '')}/",
                 page_url=s.get("url", ""), license=_cc_name(lic), license_url=lic,
                 thumb=img.get("waveform_m") or img.get("waveform_bw_m", ""), preview=mp3,
                 duration=s.get("duration"), tags=s.get("tags") or [],
                 files=[{"url": mp3, "format": "mp3"}] if mp3 else [])


def _jamendo(t: dict[str, Any]) -> dict[str, Any]:
    info = t.get("musicinfo") or {}
    tags = info.get("tags") or {}
    words = [*tags.get("genres", []), *tags.get("instruments", []), *tags.get("vartags", [])]
    if info.get("vocalinstrumental"):
        words.append(info["vocalinstrumental"])
    lic = t.get("license_ccurl", "")
    dl = t.get("audiodownload") if t.get("audiodownload_allowed", True) else ""
    url = dl or t.get("audio", "")
    title = t.get("name") or f"Jamendo {t['id']}"
    return _item("jamendo", "music", t["id"], title=title, author=t.get("artist_name", ""),
                 author_url=f"https://www.jamendo.com/artist/{t.get('artist_id', '')}",
                 page_url=t.get("shareurl") or t.get("shorturl", ""), license=_cc_name(lic), license_url=lic,
                 thumb=t.get("album_image") or t.get("image", ""), preview=t.get("audio", ""),
                 duration=t.get("duration"), tags=words, files=[{"url": url, "format": "mp3"}] if url else [])


JAMENDO_PARAMS = {"format": "json", "include": "musicinfo licenses", "audioformat": "mp32",
                  "audiodlformat": "mp32", "imagesize": 300}


class _Api:
    def __init__(self, cfg: Config, client: httpx.AsyncClient):
        self.cfg, self.c = cfg, client

    def key(self, provider: str) -> str:
        k = self.cfg.get("stock", KEYS[provider])
        if not k:
            raise StockError(f"没有 {provider} 的 API key（AI 设置 > 在线素材）")
        return k

    async def get(self, url: str, **kw: Any) -> Any:
        try:
            r = await self.c.get(url, **kw)
        except httpx.HTTPError as e:
            raise StockError(f"连接失败：{url.split('/')[2]}（{type(e).__name__}）") from e
        if r.status_code == 429:
            raise StockError(f"{url.split('/')[2]} 请求太频繁，稍后再试")
        if r.status_code in (401, 403):
            raise StockError(f"{url.split('/')[2]} 拒绝了 API key（{r.status_code}），检查 AI 设置 > 在线素材")
        if r.status_code == 404:
            raise StockError("找不到这个素材（可能已被作者删除）")
        if r.status_code >= 400:
            raise StockError(f"{url.split('/')[2]} 返回 {r.status_code}：{r.text[:120]}")
        return r.json()

    async def search(self, provider: str, kind: str, query: str, page: int, per_page: int,
                     orientation: str | None, min_sec: float | None, max_sec: float | None) -> list[dict[str, Any]]:
        if provider == "pexels":
            params: dict[str, Any] = {"query": query, "page": page, "per_page": min(80, per_page)}
            if orientation:
                params["orientation"] = orientation
            h = {"Authorization": self.key("pexels")}
            if kind == "video":
                d = await self.get("https://api.pexels.com/videos/search", params=params, headers=h)
                return [_pexels_video(v) for v in d.get("videos", [])]
            d = await self.get("https://api.pexels.com/v1/search", params=params, headers=h)
            return [_pexels_photo(p) for p in d.get("photos", [])]
        if provider == "pixabay":
            params = {"key": self.key("pixabay"), "q": query[:100], "page": page,
                      "per_page": max(3, min(200, per_page)), "safesearch": "true"}
            if kind == "video":
                d = await self.get("https://pixabay.com/api/videos/", params=params)
                return [_pixabay_video(v) for v in d.get("hits", [])]
            params["image_type"] = "photo"
            if orientation in ("landscape", "portrait"):
                params["orientation"] = "horizontal" if orientation == "landscape" else "vertical"
            d = await self.get("https://pixabay.com/api/", params=params)
            return [_pixabay_photo(p) for p in d.get("hits", [])]
        if provider == "jamendo":
            params = {**JAMENDO_PARAMS, "client_id": self.key("jamendo"), "search": query,
                      "limit": min(200, per_page), "offset": (page - 1) * per_page, "order": "relevance"}
            if min_sec is not None or max_sec is not None:
                params["durationbetween"] = f"{int(min_sec or 0)}_{int(max_sec or 3600)}"
            results: list[dict[str, Any]] = []
            for _ in range(2):  # the first query for new words sometimes comes back empty
                d = await self.get("https://api.jamendo.com/v3.0/tracks/", params=params)
                head = d.get("headers") or {}
                if head.get("status") not in (None, "success"):
                    raise StockError(f"Jamendo：{head.get('error_message') or head.get('status')}")
                results = d.get("results") or []
                if results:
                    break
            return [_jamendo(t) for t in results]
        # freesound
        lo = min_sec if min_sec is not None else (MUSIC_MIN_SEC if kind == "music" else 0)
        hi = max_sec if max_sec is not None else (SFX_MAX_SEC if kind == "sfx" else None)
        flt = [f"duration:[{lo:g} TO {'*' if hi is None else f'{hi:g}'}]"]
        if kind == "music":
            flt.append("tag:music")

        d = await self.get("https://freesound.org/apiv2/search/text/", params={
            "query": query, "filter": " ".join(flt), "page": page, "page_size": min(150, per_page),
            "fields": FREESOUND_FIELDS, "sort": "score", "token": self.key("freesound")})
        return [_freesound(s, kind) for s in d.get("results", [])]

    async def by_id(self, provider: str, kind: str, native: str) -> dict[str, Any]:
        if provider == "pexels":
            h = {"Authorization": self.key("pexels")}
            if kind == "video":
                return _pexels_video(await self.get(f"https://api.pexels.com/videos/videos/{native}", headers=h))
            return _pexels_photo(await self.get(f"https://api.pexels.com/v1/photos/{native}", headers=h))
        if provider == "pixabay":
            url = "https://pixabay.com/api/videos/" if kind == "video" else "https://pixabay.com/api/"
            d = await self.get(url, params={"key": self.key("pixabay"), "id": native})
            if not d.get("hits"):
                raise StockError("找不到这个素材（可能已被作者删除）")
            return (_pixabay_video if kind == "video" else _pixabay_photo)(d["hits"][0])
        if provider == "jamendo":
            d = await self.get("https://api.jamendo.com/v3.0/tracks/",
                               params={**JAMENDO_PARAMS, "client_id": self.key("jamendo"), "id": native})
            if not d.get("results"):
                raise StockError("找不到这个素材（可能已被作者删除）")
            return _jamendo(d["results"][0])
        d = await self.get(f"https://freesound.org/apiv2/sounds/{native}/",
                           params={"fields": FREESOUND_FIELDS, "token": self.key("freesound")})
        return _freesound(d, kind)


def _client(timeout: float = 30) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15), follow_redirects=True,
                             headers={"User-Agent": UA})


# --- cache and index ----------------------------------------------------------------------

def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _remember(cfg: Config, items: list[dict[str, Any]]) -> None:
    path = _state_dir(cfg) / "index.json"
    index = _read_json(path, {})
    for it in items:
        index.pop(it["id"], None)
        index[it["id"]] = it
    if len(index) > INDEX_MAX:
        index = dict(list(index.items())[-INDEX_MAX:])
    _write_json(path, index)


def matches(item: dict[str, Any], orientation: str | None, min_sec: float | None, max_sec: float | None) -> bool:
    if orientation and item.get("orientation") and item["orientation"] != orientation:
        return False
    d = item.get("duration")
    if d is not None and ((min_sec is not None and d < min_sec) or (max_sec is not None and d > max_sec)):
        return False
    return True


def interleave(groups: list[list[dict[str, Any]]], count: int) -> list[dict[str, Any]]:
    """Round-robin over providers so one source does not fill the page."""
    out, seen = [], set()
    for i in range(max((len(g) for g in groups), default=0)):
        for g in groups:
            if i < len(g) and g[i]["id"] not in seen:
                seen.add(g[i]["id"])
                out.append(g[i])
    return out[:count]


_CJK = re.compile(r"[\u3400-\u9fff]")


async def english_query(cfg: Config, query: str, kind: str) -> str:
    """The stock sites search English text; Chinese keywords are translated by the LLM (cached).
    Falls back to the original words when no LLM is configured or the call fails."""
    if not _CJK.search(query):
        return query
    path = _state_dir(cfg) / "translations.json"
    cache = _read_json(path, {})
    key = f"{kind}:{query}"
    if key in cache:
        return cache[key]
    try:
        from .ai.llm import OpenAICompat

        async with OpenAICompat(cfg) as llm:
            text = await llm.chat([
                {"role": "system", "content": "Translate the user's stock-media search into 2-5 short English "
                                              "search keywords. Reply with the keywords only, no quotes."},
                {"role": "user", "content": f"({KIND_NAMES[kind]}) {query}"}],
                model=cfg.get("llm", "chat_model"), temperature=0, thinking=False)
    except Exception:  # noqa: BLE001 - no LLM: search the original words
        return query
    words = re.sub(r"[\"'“”。，,\n]+", " ", text).strip()[:80]
    if not words or _CJK.search(words):
        return query
    cache[key] = words
    _write_json(path, cache)
    return words


def available(cfg: Config, kind: str) -> list[str]:
    return [p for p, kinds in PROVIDERS.items() if kind in kinds and cfg.get("stock", KEYS[p])]


async def search(cfg: Config, query: str, kind: str = "video", *, provider: str | None = None,
                 orientation: str | None = None, min_sec: float | None = None, max_sec: float | None = None,
                 page: int = 1, count: int = 8, commercial_ok: bool = False) -> dict[str, Any]:
    """{items, providers, notes}. Each provider is asked for a few more than needed so the
    orientation/duration filters still leave a full page. commercial_ok drops licenses that
    forbid commercial use (Freesound CC BY-NC); Pexels / Pixabay are always fine."""
    if kind not in KINDS:
        raise StockError(f"kind 只能是 {'/'.join(KINDS)}")
    query = (query or "").strip()
    if not query:
        raise StockError("请给出搜索关键词（英文效果最好）")
    asked = query
    query = await english_query(cfg, query, kind)
    providers = [provider] if provider else available(cfg, kind)
    if provider and (provider not in PROVIDERS or kind not in PROVIDERS[provider]):
        raise StockError(f"{provider} 没有{KIND_NAMES[kind]}；可用：" +
                         ", ".join(p for p, k in PROVIDERS.items() if kind in k))
    if not providers:
        need = [p for p, k in PROVIDERS.items() if kind in k]
        raise StockError(f"搜索{KIND_NAMES[kind]}需要 {' 或 '.join(need)} 的 API key（AI 设置 > 在线素材）")
    count = max(1, min(24, int(count)))
    per = 60 if commercial_ok else min(40, count * 2 + 4)  # many Freesound tracks are CC BY-NC
    cache_dir = _state_dir(cfg) / "cache"
    cache_dir.mkdir(exist_ok=True)
    notes: list[str] = []

    async def one(api: _Api, p: str) -> list[dict[str, Any]]:
        key = hashlib.sha1(json.dumps([p, kind, query.lower(), page, per, orientation, min_sec, max_sec,
                                       commercial_ok]).encode()).hexdigest()
        f = cache_dir / f"{key}.json"
        hit = _read_json(f, None)
        if hit and time.time() - hit.get("t", 0) < CACHE_TTL:
            return hit["items"]
        try:
            items = await api.search(p, kind, query, page, per, orientation, min_sec, max_sec)
        except StockError as e:
            notes.append(f"{p}：{e}")
            return []
        if items:  # an empty page is not worth keeping (the query or a filter may change)
            _write_json(f, {"t": time.time(), "items": items})
        return items

    async with _client() as c:
        api = _Api(cfg, c)
        groups = await asyncio.gather(*(one(api, p) for p in providers))
    groups = [[it for it in g if matches(it, orientation, min_sec, max_sec)] for g in groups]
    if commercial_ok:
        before = sum(map(len, groups))
        groups = [[it for it in g if "-nc" not in (it.get("license_url") or "").lower()] for g in groups]
        if before - sum(map(len, groups)):
            notes.append(f"去掉了 {before - sum(map(len, groups))} 个不可商用（CC BY-NC）的结果")
    items = interleave(groups, count)
    if items:
        _remember(cfg, items)
    elif not any(n.startswith("去掉") for n in notes) and len(notes) < len(providers):
        notes.append("没有找到结果：换个说法（英文关键词效果最好），或放宽横竖屏 / 时长限制")
    out = {"items": items, "providers": providers, "notes": notes, "query": query}
    if query != asked:
        out["translated_from"] = asked
    return out


async def get_item(cfg: Config, item_id: str) -> dict[str, Any]:
    provider, kind, native = parse_id(item_id)
    hit = _read_json(_state_dir(cfg) / "index.json", {}).get(item_id)
    if hit:
        return hit
    async with _client() as c:
        item = await _Api(cfg, c).by_id(provider, kind, native)
    _remember(cfg, [item])
    return item


# --- files ------------------------------------------------------------------------------

def pick_file(item: dict[str, Any], quality: str = "hd") -> dict[str, Any]:
    """sd ~720p, hd ~1080p (images ~2560), best = largest. Smallest file at or above the target."""
    files = [f for f in item.get("files") or [] if f.get("url")]
    if not files:
        raise StockError("这个素材没有可下载的文件")
    if item["kind"] in ("music", "sfx") or quality == "best" or not files[0].get("width"):
        return files[-1]
    target = {"video": {"sd": 720, "hd": 1080}, "image": {"sd": 1280, "hd": 2560}}[item["kind"]].get(quality, 1080)
    edge = (lambda f: min(f["width"], f["height"])) if item["kind"] == "video" else (lambda f: max(f["width"], f["height"]))
    return next((f for f in files if edge(f) >= target), files[-1])


def _ext(url: str, kind: str) -> str:
    m = re.search(r"\.(mp4|mov|webm|jpe?g|png|webp|mp3|ogg|wav|flac)(?:$|[?#])", url.lower())
    if m:
        return "." + m.group(1).replace("jpeg", "jpg")
    return {"video": ".mp4", "image": ".jpg"}.get(kind, ".mp3")


_LOCKS: dict[str, asyncio.Lock] = {}


async def _fetch(url: str, dst: Path, timeout: float = 600) -> Path:
    """Downloads once even when asked twice at the same time (e.g. preview + add in the panel)."""
    lock = _LOCKS.setdefault(str(dst).lower(), asyncio.Lock())
    async with lock:
        if dst.exists() and dst.stat().st_size > 0:
            return dst
        return await _fetch_now(url, dst, timeout)


async def _fetch_now(url: str, dst: Path, timeout: float) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(f"{dst.name}.{os.getpid()}-{id(asyncio.current_task())}.part")
    try:
        async with _client(timeout) as c, c.stream("GET", url) as r:
            if r.status_code >= 400:
                raise StockError(f"下载失败（{r.status_code}）：{url.split('/')[2]}")
            with part.open("wb") as fh:
                async for chunk in r.aiter_bytes(1 << 16):
                    fh.write(chunk)
    except httpx.HTTPError as e:
        part.unlink(missing_ok=True)
        raise StockError(f"下载失败：{type(e).__name__}") from e
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, dst)
    return dst


def credit(item: dict[str, Any]) -> str:
    who = f"{item['author']} / " if item.get("author") else ""
    return f"{who}{item['provider'].capitalize()}（{item.get('license') or '见原页面'}）{item.get('page_url', '')}"


async def download(cfg: Config, item_id: str, quality: str = "hd", *, item: dict[str, Any] | None = None) -> dict[str, Any]:
    """Downloads into the library (reused if already there). {path, item, file, credit, cached}."""
    item = item or await get_item(cfg, item_id)
    f = pick_file(item, quality)
    tag = "" if item["kind"] in ("music", "sfx") else f"-{f.get('width')}x{f.get('height')}"
    native = item["id"].split("-", 2)[2]
    name = f"{item['provider']}-{native}-{slug(item['title'])}{tag}{_ext(f['url'], item['kind'])}"
    dst = library_dir(cfg) / item["kind"] / name
    cached = dst.exists() and dst.stat().st_size > 0
    if not cached:
        await _fetch(f["url"], dst)
    note = {**{k: item.get(k) for k in ("id", "provider", "kind", "title", "author", "author_url", "page_url",
                                        "license", "license_url", "duration", "tags")},
            "width": f.get("width"), "height": f.get("height"), "source_url": f["url"],
            "downloaded": time.strftime("%Y-%m-%d %H:%M:%S"), "credit": credit(item)}
    _write_json(dst.with_name(dst.name + ".json"), note)
    return {"path": str(dst), "item": item, "file": f, "credit": credit(item), "cached": cached}


async def thumbnails(cfg: Config, items: list[dict[str, Any]]) -> dict[str, str]:
    """id -> local thumbnail path (cached), for the 在线素材 panel."""
    async with _client(20) as c:
        sem = asyncio.Semaphore(8)

        async def get(it):
            async with sem:
                return it["id"], await _thumb(c, cfg, it)

        pairs = await asyncio.gather(*(get(it) for it in items))
    return {i: str(p) for i, p in pairs if p}


def downloaded_path(cfg: Config, item: dict[str, Any]) -> str | None:
    """A file of this item already in the library (any quality), else None."""
    native = item["id"].split("-", 2)[2]
    folder = library_dir(cfg) / item["kind"]
    hits = [p for p in folder.glob(f"{item['provider']}-{native}-*") if p.suffix not in (".json", ".part")]
    return str(max(hits, key=lambda p: p.stat().st_size)) if hits else None


async def place(call, path: str, kind: str, at: str = "end") -> dict[str, Any]:
    """Puts a downloaded file on the timeline through the remote API ('call' = async (method,
    params)). at: end (append to the main video / first audio track) or playhead (insert there)."""
    params: dict[str, Any] = {"path": path, "mode": "append"}
    if at == "playhead":
        info = await call("project.info", {})
        params.update(mode="insert", position_sec=info["position"]["sec"])
    if kind == "image":
        params["duration_sec"] = 5
    return await call("timeline.insert", params)


async def preview_file(cfg: Config, item: dict[str, Any]) -> Path:
    """Small preview (video ~360p / image / mp3) in the work dir, for the Source player."""
    url = item.get("preview") or (item.get("files") or [{}])[0].get("url")
    if not url:
        raise StockError("这个素材没有预览")
    dst = _state_dir(cfg) / "previews" / f"{item['id']}{_ext(url, item['kind'])}"
    if not dst.exists():
        await _fetch(url, dst, timeout=180)
    return dst


async def _thumb(c: httpx.AsyncClient, cfg: Config, item: dict[str, Any]) -> Path | None:
    url = item.get("thumb")
    if not url:
        return None
    dst = _state_dir(cfg) / "thumbs" / f"{item['id']}{_ext(url, 'image') if 'waveform' not in url else '.png'}"
    if dst.exists():
        return dst
    dst.parent.mkdir(exist_ok=True)
    try:
        r = await c.get(url)
        if r.status_code >= 400 or not r.content:
            return None
        dst.write_bytes(r.content)
        return dst
    except httpx.HTTPError:
        return None


CELL_W, CELL_H, LABEL_H, COLS = 320, 180, 26, 4


def _ff_path(p: Path) -> str:
    """A path inside a filtergraph option ('C:/x' -> 'C\\:/x')."""
    return str(p).replace("\\", "/").replace(":", "\\:")


def sheet_graph(n: int, labels: list[str], numbers: list[str], has_img: list[bool]) -> str:
    """filter_complex for a numbered COLS-wide grid; labels/numbers are text files in the cwd."""
    font = _ff_path(FONT)
    parts, outs, k = [], [], 0
    for i in range(n):
        if has_img[i]:
            src = f"[{k}:v]scale={CELL_W}:{CELL_H}:force_original_aspect_ratio=decrease,"
            k += 1
        else:
            src = f"color=c=0x303030:s={CELL_W}x{CELL_H}:d=1,"
        parts.append(
            f"{src}pad={CELL_W}:{CELL_H + LABEL_H}:(ow-iw)/2:(oh-{LABEL_H}-ih)/2:color=0x181818,setsar=1,"
            f"drawtext=fontfile='{font}':textfile={numbers[i]}:x=6:y=6:fontsize=26:fontcolor=white:"
            f"box=1:boxcolor=0xd03030@0.9:boxborderw=6,"
            f"drawtext=fontfile='{font}':textfile={labels[i]}:x=6:y={CELL_H + 4}:fontsize=16:fontcolor=0xdddddd[c{i}]")
        outs.append(f"[c{i}]")
    if n == 1:
        return ";".join(parts) + ";[c0]null[out]"
    layout = "|".join(f"{(i % COLS) * CELL_W}_{(i // COLS) * (CELL_H + LABEL_H)}" for i in range(n))
    return ";".join(parts) + f";{''.join(outs)}xstack=inputs={n}:layout={layout}:fill=0x101010[out]"


def label_for(item: dict[str, Any]) -> str:
    bits = []
    if item.get("duration"):
        bits.append(fmt_duration(item["duration"]))
    if item.get("width") and item["kind"] in ("video", "image"):
        bits.append(f"{item['width']}x{item['height']}")
    if item["kind"] in ("music", "sfx"):  # the license matters more here; provider as 2 letters
        lic = item.get("license") or ""
        bits.append("CC0" if lic.startswith("CC0") else "BY-NC" if "NC" in lic else "BY" if "BY" in lic else "")
        title = item.get("title", "")
        bits.append(title if len(title) <= 18 else title[:17] + "…")
        bits.append({"freesound": "FS", "jamendo": "JM"}.get(item["provider"], item["provider"]))
    else:
        bits.append(item["provider"])
    return "  ".join(b for b in bits if b)


async def contact_sheet(cfg: Config, items: list[dict[str, Any]]) -> Path | None:
    """One JPEG with numbered thumbnails (waveforms for audio) for the chat and the vision model."""
    if not items:
        return None
    from .ai.audio import find_ffmpeg

    async with _client(20) as c:
        sem = asyncio.Semaphore(6)

        async def get(it):
            async with sem:
                return await _thumb(c, cfg, it)

        thumbs = await asyncio.gather(*(get(it) for it in items))
    out = _state_dir(cfg) / "sheets" / f"sheet-{int(time.time() * 1000)}.jpg"
    out.parent.mkdir(exist_ok=True)
    for old in sorted(out.parent.glob("sheet-*.jpg"))[:-30]:
        old.unlink(missing_ok=True)
    exe, env = find_ffmpeg(cfg)
    with tempfile.TemporaryDirectory(prefix="aicut-sheet-") as tmp:
        labels, numbers, args = [], [], []
        for i, (it, th) in enumerate(zip(items, thumbs)):
            (Path(tmp) / f"l{i}.txt").write_text(label_for(it), encoding="utf-8")
            (Path(tmp) / f"n{i}.txt").write_text(str(i + 1), encoding="utf-8")
            labels.append(f"l{i}.txt")
            numbers.append(f"n{i}.txt")
            if th:
                args += ["-i", str(th)]
        graph = sheet_graph(len(items), labels, numbers, [t is not None for t in thumbs])
        proc = await asyncio.create_subprocess_exec(
            exe, "-hide_banner", "-loglevel", "error", "-y", *args, "-filter_complex", graph,
            "-map", "[out]", "-frames:v", "1", "-q:v", "3", str(out), cwd=tmp, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        _, err = await proc.communicate()
    if proc.returncode != 0 or not out.exists():
        raise StockError("拼缩略图失败：" + err.decode("utf-8", "replace").strip()[-300:])
    return out


def library_items(cfg: Config, kind: str | None = None) -> list[dict[str, Any]]:
    """Downloaded files with their notes, newest first."""
    out = []
    root = library_dir(cfg)
    for note in root.glob("*/*.json"):
        media = note.with_name(note.name[:-5])
        if media.exists() and (kind is None or note.parent.name == kind):
            data = _read_json(note, {})
            out.append({**data, "path": str(media), "mtime": media.stat().st_mtime})
    return sorted(out, key=lambda x: -x["mtime"])


def music_tracks(cfg: Config) -> list[dict[str, Any]]:
    """Downloaded music in the shape commentary.bgm.scan_library returns."""
    tracks = []
    for it in library_items(cfg, "music"):
        words = " ".join([it.get("title") or "", " ".join(it.get("tags") or []), "stock"])
        tracks.append({"path": it["path"], "title": it.get("title") or Path(it["path"]).stem,
                       "words": words.lower(), "duration": it.get("duration"), "category": "在线素材"})
    return tracks


def clear_cache(cfg: Config) -> None:
    for sub in ("cache", "thumbs", "previews", "sheets"):
        shutil.rmtree(_state_dir(cfg) / sub, ignore_errors=True)
