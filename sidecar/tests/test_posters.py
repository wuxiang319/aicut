"""IMDb posters: the right title (no first-hit guessing), and per episode a 3:4 and a 4:3 poster with the series name and
the episode written on it."""
import asyncio
import json
import os
import shutil
import subprocess

import httpx
import pytest

from aicut_agent.commentary import posters

# ---- names -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw,name", [
    ("Breaking.Bad.S01E03.1080p.WEB-DL.x264", "Breaking Bad"), ("VIVANT 第3集", "VIVANT"), ("漫长的季节.第12集", "漫长的季节"),
    ("Show EP07", "Show"), ("VIVANT 03", "VIVANT"), ("漫长的季节 (2023) 1080p", "漫长的季节"), ("Show.Season.2", "Show"),
    ("01", "01"), ("Se7en", "Se7en"), ("Z-【韩剧】再婚皇后", "再婚皇后"), ("S-Cry-ed", "S-Cry-ed"), ("【韩剧】我的有罪之人 第5集", "我的有罪之人"),
])
def test_clean_name(raw, name):
    assert posters.clean_name(raw) == name


def test_series_names_skip_numbers_and_generic(tmp_path):
    d = tmp_path / "绝命毒师"
    d.mkdir()
    assert posters.series_names(d / "01.mp4", "") == ["绝命毒师"]
    assert posters.series_names(d / "Breaking.Bad.S01E03.mkv", "绝命毒师 第3集") == ["绝命毒师", "Breaking Bad"]
    v = tmp_path / "videos"
    v.mkdir()
    assert posters.series_names(v / "第2集.mp4", "") == []


@pytest.mark.parametrize("name,titles,ok", [
    ("绝命毒师", ["Breaking Bad", "绝命毒师"], True), ("breaking bad", ["Breaking Bad"], True),
    ("Matrix", ["The Matrix"], True), ("01", ["12:01"], False), ("VIVANT", ["Friday the 13th: Part 3"], False),
    ("我的有罪之人", ["I Have a Crush at Work"], False), ("Bad", ["Breaking Bad"], False),
])
def test_same_title(name, titles, ok):
    assert posters.same_title(name, titles) is ok


@pytest.mark.parametrize("file,titles,label", [
    ("Show.S01E03.mkv", [], "第3集"), ("Show.S02E05.mkv", [], "第2季 第5集"), ("第12集.mp4", [], "第12集"),
    ("video.mp4", ["剧名 第7集"], "第7集"), ("video.mp4", [""], ""),
])
def test_episode_label(tmp_path, file, titles, label):
    assert posters.episode_label(tmp_path / file, titles) == label


def test_display_name_priority():
    info = {"title": "Breaking Bad", "zh": "绝命毒师"}
    assert posters.display_name(given="毒师 第3集", folder="绝命毒师", info=info, guessed="", stem="x") == "毒师"
    assert posters.display_name(given="", folder="绝命毒师 S01", info=info, guessed="", stem="x") == "绝命毒师"
    assert posters.display_name(given="", folder="Breaking.Bad.S01", info=info, guessed="", stem="x") == "绝命毒师"
    assert posters.display_name(given="", folder="downloads", info={"title": "Breaking Bad"}, guessed="本片",
                                stem="01") == "Breaking Bad"
    assert posters.display_name(given="", folder="downloads", info={"title": "X Show", "zh": ""}, guessed="毒师",
                                stem="01") == "毒师"


# ---- layout ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("out,base,mode", [
    ((1080, 1440), (2000, 3000), "cover"), ((1440, 1080), (4264, 3200), "cover"), ((1440, 1080), (2000, 3000), "side"),
    ((1080, 1440), (1920, 1080), "fill"), ((1080, 1440), (1000, 1000), "fill"),
])
def test_layout_mode_and_text_fits(out, base, mode):
    for name in ("绝命毒师", "我的有罪之人：第二季之再度归来的复仇者们", "The Long Season of Something"):
        lay = posters.layout(out, base, name, "第12集")
        assert lay["mode"] == mode
        x0, aw = lay["area"]
        assert 0 <= x0 and x0 + aw <= out[0]
        for text, fs, y in lay["lines"]:
            assert posters._em(text) * fs <= aw + 1           # the name is not cut at the sides
            assert fs >= out[1] * 0.03
        ep, efs, ey, pad = lay["episode"]
        assert ep == "第12集" and efs >= out[1] * 0.06          # the episode in big letters
        assert ey - pad >= 0 and ey + efs + pad <= out[1]       # inside the picture
        assert lay["lines"][-1][2] < ey                          # below the name
        if mode == "side":
            px, py, pw, ph = lay["poster"]
            assert px + pw < x0                                  # the texts beside the poster, not over it


def test_layout_long_name_is_two_lines():
    lay = posters.layout((1080, 1440), (2000, 3000), "我的有罪之人：第二季之再度归来的复仇者们", "第1集")
    assert len(lay["lines"]) == 2 and lay["lines"][0][0] == "我的有罪之人"


def test_poster_graph_writes_texts(tmp_path):
    g = posters.poster_graph((1080, 1440), (2000, 3000), "绝命毒师", "第3集", "C:/Windows/Fonts/msyhbd.ttc", tmp_path)
    assert (tmp_path / "name0.txt").read_text(encoding="utf-8") == "绝命毒师"
    assert (tmp_path / "episode.txt").read_text(encoding="utf-8") == "第3集"
    assert "fontfile='C\\:/Windows/Fonts/msyhbd.ttc'" in g and g.endswith("[out]") and "绝命" not in g


# ---- IMDb (mocked) ---------------------------------------------------------------------------------------------------

TITLES = {
    "tt0903747": {"titleText": "Breaking Bad", "type": "tvSeries", "akas": [("绝命毒师", "CN"), ("絕命毒師", "TW")]},
    "tt9243946": {"titleText": "El Camino", "type": "movie", "akas": [("El Camino: A Breaking Bad Movie", "US")]},
    "tt0106188": {"titleText": "12:01", "type": "tvMovie", "akas": []},
    "tt27628576": {"titleText": "The Long Season", "original": "Man chang de ji jie", "type": "tvMiniSeries", "akas": []},
    "tt33349897": {"titleText": "I Have a Crush at Work", "type": "tvSeries", "akas": []},
}
SUGGEST = {
    "绝命毒师": [("tt9243946", "El Camino", "movie"), ("tt0903747", "Breaking Bad", "tvSeries")],
    "01": [("tt0106188", "12:01", "tvMovie")],
    "漫长的季节": [("tt27628576", "The Long Season", "tvMiniSeries")],
    "我的有罪之人": [("tt33349897", "I Have a Crush at Work", "tvSeries")],
}


def _handler(calls):
    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "suggestion" in req.url.host or "suggestion" in req.url.path:
            q = httpx.URL(str(req.url)).path.rsplit("/", 1)[-1][:-5]
            from urllib.parse import unquote
            hits = SUGGEST.get(unquote(q), [])
            return httpx.Response(200, json={"d": [{"id": i, "l": l, "qid": k} for i, l, k in hits]})
        if "graphql" in req.url.host:
            tid = json.loads(req.content)["query"].split('id:"')[1].split('"')[0]
            t = TITLES.get(tid)
            if not t:
                return httpx.Response(200, json={"data": {"title": None}})
            img = lambda w, h: {"url": f"https://m.media-amazon.com/images/M/{tid}{w}._V1_.jpg", "width": w, "height": h}  # noqa: E731
            return httpx.Response(200, json={"data": {"title": {
                "id": tid, "titleText": {"text": t["titleText"]}, "originalTitleText": {"text": t.get("original", t["titleText"])},
                "titleType": {"id": t["type"]}, "releaseYear": {"year": 2008},
                "akas": {"edges": [{"node": {"text": a, "country": {"id": c}}} for a, c in t["akas"]]},
                "primaryImage": img(2000, 3000), "images": {"edges": [{"node": img(2000, 3000)}]}}}})
        return httpx.Response(200, content=b"\xff\xd8jpeg-of-" + req.url.path.encode())
    return handle


@pytest.fixture
def imdb(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(posters, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler(calls))))
    return calls


def _resolve(names, series=True, confirm=None, imdb_id=""):
    async def go():
        note = {}
        async with posters._client() as c:
            return await posters.resolve(c, names, series=series, note=note, confirm=confirm, imdb_id=imdb_id), note
    return asyncio.run(go())


def test_series_takes_the_series_not_a_movie_of_the_franchise(imdb):
    info, note = _resolve(["绝命毒师"])
    assert info["id"] == "tt0903747" and note["how"] == "name"


def test_episode_number_file_finds_nothing(imdb):
    assert _resolve(["01"], series=False)[0] is None


def test_wrong_hit_is_rejected_without_confirmation(imdb):
    info, note = _resolve(["我的有罪之人"])
    assert info is None and "tt33349897" in note["rejected"][0]


def test_model_confirms_a_chinese_name_imdb_does_not_have(imdb):
    asked = []

    async def confirm(name, info):
        asked.append((name, info["id"]))
        return info["id"] == "tt27628576"
    info, note = _resolve(["我的有罪之人", "漫长的季节"], confirm=confirm)
    assert info["id"] == "tt27628576" and note["how"] == "model"
    assert asked == [("我的有罪之人", "tt33349897"), ("漫长的季节", "tt27628576")]


def test_trusted_id_is_not_searched(imdb):
    info, note = _resolve(["我的有罪之人"], imdb_id="tt0903747")
    assert info["id"] == "tt0903747" and note["how"] == "id" and not any("suggestion" in c for c in imdb)


def test_model_check_answers():
    class W:
        def __init__(self, answer):
            self.answer = answer

        async def ask_json(self, system, user, temperature=0.6):
            return self.answer
    info = {"id": "tt1", "title": "X", "type": "tvSeries", "akas": []}
    assert asyncio.run(posters.model_check(W({"same": True}))("名字", info)) is True
    assert asyncio.run(posters.model_check(W({"same": "maybe"}))("名字", info)) is False
    assert posters.model_check(None) is None


def _fake_render(monkeypatch, made):
    def render(exe, env, base, out, size, name, episode, font):
        made.append((base.name, out.name, size, name, episode))
        out.write_bytes(b"jpg")
    monkeypatch.setattr(posters, "_render", render)
    monkeypatch.setattr(posters, "_font", lambda cfg: "font.ttc")
    import aicut_agent.ai.audio as audio
    monkeypatch.setattr(audio, "find_ffmpeg", lambda cfg: ("ffmpeg", {}))


def _run(src, title, titles, **kw):
    """start() and finish() inside one running loop, as the pipeline calls them."""
    series = kw.pop("series", False)

    async def go():
        return await posters.finish(posters.start(src, title, series=series), src, titles, series=series, **kw)
    return asyncio.run(go())


def test_series_episode_posters(imdb, monkeypatch, tmp_path):
    made: list = []
    _fake_render(monkeypatch, made)
    d = tmp_path / "绝命毒师"
    d.mkdir()
    src = d / "Breaking.Bad.S01E03.1080p.mkv"

    note = _run(src, "", ["本片"], series=True, cfg=None)

    assert note["imdb"]["id"] == "tt0903747" and note["text"] == {"name": "绝命毒师", "episode": "第3集"}
    assert set(note["saved"]) == {"竖版", "横版"}
    # no horizontal official poster: the 4:3 one is made from the vertical one, at exactly 4:3
    assert made == [("tt0903747-竖版.jpg", "Breaking.Bad.S01E03.1080p-海报-竖版.jpg", (1080, 1440), "绝命毒师", "第3集"),
                    ("tt0903747-竖版.jpg", "Breaking.Bad.S01E03.1080p-海报-横版.jpg", (1440, 1080), "绝命毒师", "第3集")]
    assert (d / posters.DIR / posters.SERIES_META).is_file()
    # the next episode: the series posters are not downloaded again, the episode gets its own label
    n = len(imdb)
    src2 = d / "Breaking.Bad.S01E04.mkv"
    note2 = _run(src2, "", ["本片"], series=True)
    assert note2["text"]["episode"] == "第4集" and len(imdb) == n
    # the same episode again: cached, nothing rendered
    made.clear()
    again = _run(src, "", ["本片"], series=True)
    assert again.get("cached") and made == []
    assert "绝命毒师 第3集" in posters.summary_line(note)


def test_series_validated_id_replaces_the_search(imdb, monkeypatch, tmp_path):
    made: list = []
    _fake_render(monkeypatch, made)
    d = tmp_path / "绝命毒师"
    d.mkdir()
    src = d / "第2集.mp4"
    # the search found the series by name, but the cast portraits say it is another title
    note = _run(src, "", ["绝命毒师"], series=True, imdb_id="tt27628576")

    assert note["imdb"]["id"] == "tt27628576" and note["replaced"] == "tt0903747"
    assert note["text"] == {"name": "绝命毒师", "episode": "第2集"}
    assert made[0][0] == "tt27628576-竖版.jpg"


def test_series_not_found_is_a_note(imdb, tmp_path):
    d = tmp_path / "videos"
    d.mkdir()
    src = d / "01.mp4"
    note = _run(src, "", ["本片"], series=True)
    assert note["saved"] == {} and "没有找到" in posters.summary_line(note)
    assert not list(d.glob("*海报*.jpg"))


def test_film_wrong_cache_is_not_kept(imdb, tmp_path):
    src = tmp_path / "01.mp4"
    old = tmp_path / "01-海报-竖版.jpg"
    old.write_bytes(b"poster of an unrelated film")
    (tmp_path / "01-海报-横版.jpg").write_bytes(b"x")
    note = _run(src, "", ["绝命毒师"])
    assert not note.get("cached") and note["imdb"]["id"] == "tt0903747"   # El Camino (a movie) does not match the name
    assert old.read_bytes().startswith(b"\xff\xd8")


# ---- real rendering --------------------------------------------------------------------------------------------------

def _ffmpeg():
    exe = shutil.which("ffmpeg")
    font = posters._font(None)
    if not exe or not font:
        pytest.skip("ffmpeg or a CJK font missing")
    return exe, font


@pytest.mark.parametrize("base_size,out_size", [((1000, 1500), (1080, 1440)), ((1000, 1500), (1440, 1080)),
                                                ((1600, 1200), (1440, 1080)), ((1920, 1080), (1080, 1440))])
def test_render_real(tmp_path, base_size, out_size):
    exe, font = _ffmpeg()
    base = tmp_path / "base.jpg"
    subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=s={base_size[0]}x{base_size[1]}",
                    "-frames:v", "1", str(base)], check=True)
    assert posters._image_size(base) == base_size
    out = tmp_path / "out.jpg"
    posters._render(exe, dict(os.environ), base, out, out_size, "我的有罪之人：第二季", "第12集", font)
    assert posters._image_size(out) == out_size
