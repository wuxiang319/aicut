"""Offline tests for 在线素材: provider adapters, filters, file choice, ids, contact-sheet graph,
key import."""

import pytest

from aicut_agent import import_keys, stock

PEXELS_VIDEO = {
    "id": 32712482, "width": 2160, "height": 3840, "duration": 30,
    "url": "https://www.pexels.com/video/stunning-sunset-over-ocean-waves-32712482/",
    "image": "https://images.pexels.com/videos/32712482/x.jpeg", "tags": [],
    "user": {"name": "R G", "url": "https://www.pexels.com/@rg"},
    "video_files": [
        {"link": "https://v/1080.mp4", "file_type": "video/mp4", "width": 1080, "height": 1920},
        {"link": "https://v/360.mp4", "file_type": "video/mp4", "width": 360, "height": 640},
        {"link": "https://v/2160.mp4", "file_type": "video/mp4", "width": 2160, "height": 3840},
        {"link": "https://v/720.mp4", "file_type": "video/mp4", "width": 720, "height": 1280},
        {"link": "https://v/x.m3u8", "file_type": "application/x-mpegURL", "width": 720, "height": 1280},
    ]}

PIXABAY_PHOTO = {"id": 1239727, "pageURL": "https://pixabay.com/photos/x-1239727/", "tags": "rocks, beach, sea, ocean",
                 "previewURL": "https://p/150.jpg", "webformatURL": "https://p/640.jpg",
                 "largeImageURL": "https://p/1280.jpg", "imageWidth": 1920, "imageHeight": 1080,
                 "user": "MartyNZ", "userURL": "https://pixabay.com/users/2169007/"}

FREESOUND = {"id": 607272, "name": "Piano beat cinematic", "username": "szegvari", "duration": 42.5,
             "license": "http://creativecommons.org/licenses/by-nc/4.0/", "tags": ["piano"],
             "url": "https://freesound.org/people/szegvari/sounds/607272/",
             "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/607/607272_1-hq.mp3"},
             "images": {"waveform_m": "https://cdn.freesound.org/displays/607/607272_wave_M.png"}}


def test_pexels_video_adapter_and_file_choice():
    it = stock._pexels_video(PEXELS_VIDEO)
    assert it["id"] == "pexels-video-32712482" and it["orientation"] == "portrait"
    assert it["title"] == "stunning sunset over ocean waves"
    assert [f["width"] for f in it["files"]] == [360, 720, 1080, 2160]  # mp4 only, small -> large
    assert it["preview"] == "https://v/360.mp4"
    assert stock.pick_file(it, "sd")["width"] == 720
    assert stock.pick_file(it, "hd")["width"] == 1080
    assert stock.pick_file(it, "best")["width"] == 2160


def test_pixabay_photo_adapter():
    it = stock._pixabay_photo(PIXABAY_PHOTO)
    assert it["id"] == "pixabay-image-1239727" and it["orientation"] == "landscape"
    assert it["title"] == "rocks, beach, sea"
    assert [f["width"] for f in it["files"]] == [640, 1280]
    assert stock.pick_file(it, "hd")["url"] == "https://p/1280.jpg"  # largest there is


def test_freesound_adapter_license_and_label():
    it = stock._freesound(FREESOUND, "music")
    assert it["id"] == "freesound-music-607272" and it["files"][0]["url"].endswith("-hq.mp3")
    assert "BY-NC" in it["license"] and "不可商用" in it["license"]
    assert stock.label_for(it) == "0:42  BY-NC  Piano beat cinema…  FS"
    assert stock._cc_name("http://creativecommons.org/publicdomain/zero/1.0/").startswith("CC0")
    assert stock._cc_name("https://creativecommons.org/licenses/by/4.0/") == "CC BY 4.0（需署名）"


def test_filters_and_interleave():
    a = [{"id": "a1", "orientation": "landscape", "duration": 10}, {"id": "a2", "orientation": "portrait", "duration": 5}]
    b = [{"id": "b1", "orientation": "landscape", "duration": 40}]
    assert [x["id"] for x in stock.interleave([a, b], 3)] == ["a1", "b1", "a2"]
    assert stock.matches(a[0], "landscape", 5, 20) and not stock.matches(a[1], "landscape", None, None)
    assert not stock.matches(b[0], None, None, 30)
    assert stock.matches({"id": "x", "orientation": "", "duration": None}, "portrait", 5, 10)  # unknown passes


def test_ids():
    assert stock.parse_id("freesound-sfx-168045") == ("freesound", "sfx", "168045")
    for bad in ("pexels-music-1", "foo-video-1", "pexels-video"):
        with pytest.raises(stock.StockError):
            stock.parse_id(bad)


def test_sheet_graph_layout():
    g = stock.sheet_graph(3, ["l0.txt", "l1.txt", "l2.txt"], ["n0.txt", "n1.txt", "n2.txt"], [True, False, True])
    assert g.count("drawtext") == 6 and "[0:v]" in g and "[1:v]" in g and "[2:v]" not in g
    assert "color=c=0x303030" in g  # the item without a thumbnail
    assert "xstack=inputs=3:layout=0_0|320_0|640_0" in g
    assert "C\\:/" in g or ":/" not in stock._ff_path(stock.FONT)
    assert stock.sheet_graph(1, ["l0.txt"], ["n0.txt"], [True]).endswith("[c0]null[out]")


def test_ext_and_slug():
    assert stock._ext("https://x/a.JPEG?auto=compress", "image") == ".jpg"
    assert stock._ext("https://x/download?id=3", "video") == ".mp4"
    assert stock.slug("Sunset, Beach!! 4K") == "sunset-beach-4k"


def test_parse_env_and_import(tmp_path):
    env = import_keys.parse_env(
        "# comment\nPEXELS_API_KEY=abc123   # Pexels stock\nPIXABAY_API_KEY=\"q v\"\n"
        "UNSPLASH_ACCESS_KEY=           # empty\nexport FREESOUND_API_KEY='fs'\n")
    assert env == {"PEXELS_API_KEY": "abc123", "PIXABAY_API_KEY": "q v", "FREESOUND_API_KEY": "fs"}

    from aicut_agent.config import Config

    cfg = Config(tmp_path / "config.toml")
    cfg.update({"stock": {"pixabay_key": "mine"}})
    copied, skipped = import_keys.import_keys(cfg, env)
    assert cfg.get("stock", "pexels_key") == "abc123" and cfg.get("stock", "pixabay_key") == "mine"
    assert any("PIXABAY" in s for s in skipped) and len(copied) == 2
    import_keys.import_keys(cfg, env, overwrite=True)
    assert cfg.get("stock", "pixabay_key") == "q v"


JAMENDO = {"id": "2090758", "name": "Calm Piano", "duration": 442, "artist_id": "498010", "artist_name": "Bulbasound",
           "license_ccurl": "http://creativecommons.org/licenses/by-nc-nd/3.0/",
           "album_image": "https://usercontent.jamendo.com?type=album&id=539025&width=300",
           "audio": "https://prod-1.storage.jamendo.com/?trackid=2090758&format=mp32",
           "audiodownload": "https://prod-1.storage.jamendo.com/download/track/2090758/mp32/",
           "audiodownload_allowed": True, "shareurl": "https://www.jamendo.com/track/2090758",
           "musicinfo": {"vocalinstrumental": "instrumental",
                         "tags": {"genres": ["ambient"], "instruments": ["piano"], "vartags": ["calm"]}}}


def test_jamendo_adapter():
    it = stock._jamendo(JAMENDO)
    assert it["id"] == "jamendo-music-2090758" and it["duration"] == 442
    assert it["files"][0]["url"].endswith("/mp32/") and it["preview"].startswith("https://prod-1")
    assert set(it["tags"]) == {"ambient", "piano", "calm", "instrumental"}
    assert "BY-NC-ND" in it["license"] and stock._ext(it["files"][0]["url"], "music") == ".mp3"
    assert stock.label_for(it).endswith("JM")
    no_dl = stock._jamendo({**JAMENDO, "audiodownload_allowed": False})
    assert no_dl["files"][0]["url"] == JAMENDO["audio"]  # falls back to the stream


def test_concurrent_fetch_downloads_once(tmp_path, monkeypatch):
    import asyncio

    calls = []

    async def fake_now(url, dst, timeout):
        calls.append(url)
        await asyncio.sleep(0.05)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"x" * 100)
        return dst

    monkeypatch.setattr(stock, "_fetch_now", fake_now)
    dst = tmp_path / "video" / "a.mp4"

    async def both():
        return await asyncio.gather(stock._fetch("u", dst), stock._fetch("u", dst))

    assert asyncio.run(both()) == [dst, dst] and calls == ["u"]


def test_english_query_passthrough_and_fallback(tmp_path, monkeypatch):
    import asyncio

    from aicut_agent.config import Config

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = Config(tmp_path / "config.toml")
    cfg.update({"tools": {"work_dir": str(tmp_path / "work")}, "llm": {"base_url": "http://127.0.0.1:9", "api_key": "x"}})
    assert asyncio.run(stock.english_query(cfg, "city night", "video")) == "city night"
    # the LLM is unreachable: search the original words
    assert asyncio.run(stock.english_query(cfg, "海边日落", "video")) == "海边日落"
