"""人脸识别认人 (faces.py): naming the face clusters, the notes the vision model gets, the series face bank; the IMDb cast
portraits (castphotos.py) without the network."""

import asyncio
import importlib.util
import json
import math
import random

import pytest

from aicut_agent.commentary import castphotos, faces, visuals


def _unit(seed: int, dim: int = 16) -> list[float]:
    r = random.Random(seed)
    v = [r.gauss(0, 1) for _ in range(dim)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def _near(v: list[float], seed: int, noise: float = 0.15) -> list[float]:
    r = random.Random(seed)
    w = [x + r.gauss(0, noise / math.sqrt(len(v))) for x in v]
    n = math.sqrt(sum(x * x for x in w))
    return [x / n for x in w]


A, B, C = _unit(1), _unit(2), _unit(3)


def _clusters():
    return [
        {"id": "F01", "n": 40, "centroid": _near(A, 10), "members": [[60.0, 0, 0, .1, .1, 90], [64.0, 0, 0, .1, .1, 80],
                                                                       [300.0, 0, 0, .1, .1, 80]], "crops": []},
        {"id": "F02", "n": 12, "centroid": _near(B, 11), "members": [[62.0, 0, 0, .1, .1, 60]], "crops": []},
        {"id": "F03", "n": 2, "centroid": _near(C, 12), "members": [[500.0, 0, 0, .1, .1, 60]], "crops": []},
    ]


def test_best_names_needs_a_clear_winner_and_enough_faces():
    refs = [{"name": "姜在熙", "emb": A}, {"name": "尹伊俊", "emb": B}, {"name": "路人", "emb": C}]
    got = faces.best_names(_clusters(), refs, 0.45)
    assert got["F01"][0] == "姜在熙" and got["F02"][0] == "尹伊俊"
    assert "F03" not in got                       # two faces only
    # two names equally close: not sure, not named
    twin = [{"name": "姜在熙", "emb": A}, {"name": "姜在熙的妹妹", "emb": _near(A, 99, 0.01)}]
    assert "F01" not in faces.best_names(_clusters(), twin, 0.45)
    assert faces.best_names(_clusters(), [{"name": "姜在熙", "emb": B}], 0.45).get("F01") is None


def test_notes_and_portraits_for_a_window(tmp_path):
    crop = tmp_path / "F01_1.jpg"
    crop.write_bytes(b"\xff\xd8fakejpeg")
    cl = _clusters()
    cl[0]["crops"] = [str(crop)]
    f = faces.Faces({"clusters": cl})
    f.named["F01"] = "姜在熙"
    note = f.note(59.0, 66.0, [59.5, 61.9, 64.2])
    assert note.startswith("人脸识别：") and "F01=姜在熙（第1、3帧）" in note and "F02（未认出，第2帧）" in note
    assert f.note(400.0, 410.0) == ""
    ports = f.portraits_for([(59.0, 66.0)])
    assert [n for n, _u in ports] == ["姜在熙"] and ports[0][1].startswith("data:image/jpeg;base64,")
    assert f.stats()["named"] == {"F01": "姜在熙（）"}


def test_bank_learns_named_faces_and_keeps_several_looks(tmp_path):
    bank = faces.FaceBank(tmp_path / faces.BANK_FILE).load()
    f = faces.Faces({"clusters": _clusters()})
    f.named.update({"F01": "姜在熙", "F03": "路人"})
    assert bank.learn(f) == 1                       # F03 has too few faces for the bank
    bank.add("姜在熙", _near(A, 20, 0.05), 10)      # the same look: merged
    assert len(bank.people[0]["embs"]) == 1 and bank.people[0]["n"] == 50
    bank.add("姜在熙", C, 8)                        # another look (new hair, other light): kept beside it
    assert len(bank.people[0]["embs"]) == 2
    bank.save()
    again = faces.FaceBank(tmp_path / faces.BANK_FILE).load()
    assert [p["name"] for p in again.people] == ["姜在熙"] and len(again.refs()) == 2
    # the next episode's clusters are named from the bank
    nxt = faces.Faces({"clusters": [{"id": "F05", "n": 9, "centroid": _near(A, 30), "members": []}]})
    assert nxt.name(faces.best_names(nxt.clusters, again.refs(), faces.BANK_SIM), "bank") == 1
    assert nxt.named == {"F05": "姜在熙"} and nxt.how["F05"] == "bank"


class VisionWriter:
    def __init__(self, answer):
        self.answer = answer
        self.content = None

    async def ask_json(self, system, content, **kw):
        self.content = content
        return self.answer


def test_name_clusters_takes_only_sure_names_of_the_cast(tmp_path):
    sheet = tmp_path / "F.jpg"
    sheet.write_bytes(b"\xff\xd8x")
    cl = _clusters()
    for c in cl:
        c["sheet"] = str(sheet)
    cl[2]["n"] = 6
    f = faces.Faces({"clusters": cl})
    w = VisionWriter({"faces": [{"id": "F01", "name": "姜在熙", "sure": True},
                                {"id": "F02", "name": "尹伊俊", "sure": False, "role": "西装男"},
                                {"id": "F03", "name": "金某某", "sure": True, "role": ""}]})
    segs = [{"start": 59.0, "end": 61.0, "text": "재희 씨"}]
    st = asyncio.run(faces.name_clusters(w, f, "姜在熙（강재희）：女主；尹伊俊（윤희준）：常务", ["姜在熙", "尹伊俊"], segs))
    assert f.named == {"F01": "姜在熙"} and f.roles == {"F02": "西装男"}
    assert st == {"asked": 3, "named": 1, "roles": 1}
    texts = " ".join(x["text"] for x in w.content if x["type"] == "text")
    assert "재희 씨" in texts and "1:00" in texts


def test_with_faces_adds_the_rule_and_the_note():
    f = faces.Faces({"clusters": _clusters()})
    f.named["F01"] = "姜在熙"
    out = visuals.with_faces("人物表", f, 58.0, 70.0)
    assert out.startswith("人物表") and "〔F07:" in out and "F01=姜在熙" in out
    assert visuals.with_faces("人物表", None, 0, 10) == "人物表"


def test_describe_tells_the_vision_model_who_is_on_screen(monkeypatch, tmp_path):
    crop = tmp_path / "c.jpg"
    crop.write_bytes(b"\xff\xd8c")
    cl = _clusters()
    cl[0]["crops"] = [str(crop)]
    f = faces.Faces({"clusters": cl})
    f.named["F01"] = "姜在熙"

    async def fake_strip(cfg, src, times, width, lift=1.0):
        return "data:image/jpeg;base64,AAAA"
    monkeypatch.setattr("aicut_agent.commentary.media.strip_jpeg", fake_strip)

    class W:
        def __init__(self):
            self.contents = []

        async def ask_json(self, system, content, **kw):
            self.contents.append(content)
            return {"items": [{"id": "V001", "text": "姜在熙推开门，〔F02:西装男子〕跟进来", "important": True}]}

    class Cfg:
        def get(self, *a):
            return None

    w = W()
    got = asyncio.run(visuals.describe(Cfg(), w, tmp_path / "x.mp4", [(58.0, 66.0)], "姜在熙：女主", sequence=False,
                                       faces=f))
    texts = [x["text"] for x in w.contents[0] if x["type"] == "text"]
    assert any("〔F07:" in t for t in texts)                                     # the rule
    assert any(t.startswith("段落 V001") and "F01=姜在熙" in t for t in texts)    # the note of the window
    assert "参考照：姜在熙" in texts                                              # the portrait
    assert got[0]["text"] == "姜在熙推开门，〔F02:西装男子〕跟进来"                # the code stays until the clusters are named


@pytest.mark.skipif(not importlib.util.find_spec("numpy"), reason="the worker runs in the local Python with numpy")
def test_worker_clustering():
    import numpy as np

    from aicut_agent.ai import face_worker

    a, b = np.array(_unit(1, 128)), np.array(_unit(2, 128))
    embs = [x / np.linalg.norm(x) for x in [a + 0.05 * np.array(_unit(k, 128)) for k in range(10, 16)]
            + [b + 0.05 * np.array(_unit(k, 128)) for k in range(20, 24)] + [np.array(_unit(99, 128))]]
    groups = face_worker.cluster(embs, [80.0] * len(embs))
    assert sorted(len(g) for g in groups) == [4, 6]


# --- castphotos ---------------------------------------------------------------------------------------------------------
def test_title_candidates_and_urls():
    assert castphotos.clean_title("【韩剧】我的有罪之人") == "我的有罪之人"
    got = castphotos.title_candidates("tt1234567", ["", "【韩剧】我的有罪之人", "01"], series=True)
    assert got == ["tt1234567", "我的有罪之人"]
    assert castphotos.title_candidates("x", ["The.Shawshank.Redemption.1994.1080p.BluRay"], series=False) == \
        ["The Shawshank Redemption"]
    assert castphotos.photo_url("https://m.media-amazon.com/images/M/abc._V1_.jpg") == \
        "https://m.media-amazon.com/images/M/abc._V1_UY400_.jpg"


def test_fetch_takes_only_a_title_whose_cast_fits(monkeypatch, tmp_path):
    credits = {
        "tt1": {"id": "tt1", "title": "Wrong", "original": None, "year": 2001,
                "people": [{"actor": "X", "character": "Bob", "image": "u1"}]},
        "tt2": {"id": "tt2", "title": "My Dearest Nemesis", "original": None, "year": 2025,
                "people": [{"actor": "Moon Ga-young", "character": "Kang Jae-hee", "image": "u2"},
                           {"actor": "Choi Hyun-wook", "character": "Yoon Hee-jun", "image": "u3"}]},
    }

    async def search(client, name, series):
        return {"我的有罪之人": ["tt1"], "My Dearest Nemesis": ["tt2"]}.get(name, [])

    async def get_credits(client, tid):
        return credits[tid]

    class Resp:
        status_code = 200
        content = b"\xff\xd8img"

        def raise_for_status(self):
            pass

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            return Resp()

    async def embed(cfg, images):
        return [{"key": i["key"], "emb": [1.0, 0.0]} for i in images]

    class W:
        async def ask_json(self, system, user, **kw):
            if "原名和英文名" in user:
                return {"titles": ["My Dearest Nemesis"]}
            if "Kang Jae-hee" in user:
                return {"map": [{"character": "Kang Jae-hee", "name": "姜在熙"},
                                {"character": "Yoon Hee-jun", "name": "尹伊俊"}]}
            return {"map": []}

    monkeypatch.setattr(castphotos, "_search", search)
    monkeypatch.setattr(castphotos, "_credits", get_credits)
    monkeypatch.setattr(castphotos.httpx, "AsyncClient", Client)
    monkeypatch.setattr("aicut_agent.commentary.faces.embed_images", embed)
    meta = asyncio.run(castphotos.fetch(tmp_path, W(), None, titles=["【韩剧】我的有罪之人"], cast_rows="姜在熙（강재희）；尹伊俊（윤희준）",
                                        names=["姜在熙", "尹伊俊"], series=True, title_for_guess="我的有罪之人"))
    assert meta["imdb"]["id"] == "tt2"
    assert [p["name"] for p in meta["people"]] == ["姜在熙", "尹伊俊"]
    assert castphotos.refs(meta) == [{"name": "姜在熙", "emb": [1.0, 0.0]}, {"name": "尹伊俊", "emb": [1.0, 0.0]}]
    saved = json.loads((tmp_path / castphotos.DIR / "cast.json").read_text(encoding="utf-8"))
    assert saved["imdb"]["id"] == "tt2" and all(p.get("photo") for p in saved["people"])
    assert meta["note"]["tried"] == ["我的有罪之人", "My Dearest Nemesis"]
