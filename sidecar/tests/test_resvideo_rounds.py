"""调研视频: the footage search goes on, round after round, for the segments that have no picture that fits - and a video that was
found but not picked in one round is still a candidate in the next (it used to be forgotten)."""
import asyncio
import re

from aicut_agent.commentary.timing import Stages
from aicut_agent.resvideo import pipeline as RP
from aicut_agent.resvideo import prompts as P


class Ctx:
    def progress(self, *_a, **_k):
        pass


class Cfg:
    def __init__(self, **values):
        self.values = values

    def get(self, section, key, *a):
        if key in self.values:
            return self.values[key]
        raise KeyError(key)


KW = {1: "A", 2: "B", 3: "C", 4: "D", 5: "E"}
SEGS = [{"text": f"解说{kw}", "visual": f"画面{kw}", "queries": [f"q{kw}"]} for kw in KW.values()]
TABLE = {  # query -> videos
    "qA": ["vidA"], "qB": ["vidB"], "qC": ["vidC"], "qD": ["junk"], "qE": ["vidE"],
    "newC": ["vidC"], "newD": ["vidD"], "newE": [],
}
TITLES = {"vidA": "A footage", "vidB": "B footage", "vidC": "C footage", "vidD": "D footage", "vidE": "E weak footage",
          "junk": "unrelated talk"}


class FakeFootage:
    def __init__(self):
        self.meta, self.shots, self.searched, self.vision_calls = {}, {}, [], 0

    async def search(self, query, n=8, channel=None):
        self.searched.append(query)
        out = []
        for vid in TABLE.get(query, []):
            item = {"id": vid, "title": TITLES[vid], "channel": "ch", "duration": 120.0, "score": 0.0,
                    "url": f"https://youtu.be/{vid}"}
            out.append(self.meta.setdefault(vid, item))
        return out

    async def analyze(self, vid, vno, needs):
        kw = "E weak" if vid == "vidE" else TITLES[vid][0]
        shots = [{"id": f"v{vno}s{i}", "vid": vid, "url": f"https://youtu.be/{vid}", "title": TITLES[vid], "start": 0.0 + i * 5,
                  "end": 4.0 + i * 5, "issues": [], "desc": f"{kw}镜头", "fits": [], "ok": True, "crop": None} for i in (1, 2)]
        for s in shots:
            self.shots[s["id"]] = s
        return shots


class FakeWriter:
    """Picks the video whose title names the segment's picture - but, like a picker with a small budget, only for the first two
    segments in round 1 -, assigns the shot that shows it, and writes a new search word per segment."""

    def __init__(self):
        self.calls = 0
        self.pick_rounds = 0

    async def ask_json(self, system, user, **kw):
        self.calls += 1
        if system == P.PICK_SYSTEM:
            self.pick_rounds += 1
            wanted = re.findall(r"^第 (\d+) 段：画面(\w)", user, re.M)
            cands = re.findall(r"^(\w+)：(.*?) · ", user.split("候选视频：")[-1], re.M)
            picks = {}
            for n, kw in wanted:
                if self.pick_rounds == 1 and int(n) > 2:
                    continue
                picks[n] = [vid for vid, title in cands if title.startswith(kw)]
            return {"picks": picks}
        if system == P.ASSIGN_SYSTEM:
            shots = re.findall(r"^(\w+)：[\d.]+ 秒 · (.*?) · ", user.split("镜头库（")[-1], re.M)
            used, out = set(), []
            for n, kw in re.findall(r"^第 (\d+) 段（需要 [\d.]+ 秒）：解说(\w)", user, re.M):
                hit = next(((sid, d) for sid, d in shots if sid not in used and d.startswith(kw)), None)
                if hit:
                    used.add(hit[0])
                    out.append({"seg": int(n), "shots": [hit[0]], "confidence": 3 if "weak" in hit[1] else 8})
            return {"assign": out}
        if system == P.GAP_SYSTEM:
            return {"gaps": [{"seg": int(n), "queries": [f"new{kw}"]}
                             for n, kw in re.findall(r"^第 (\d+) 段：解说(\w)", user, re.M)]}
        raise AssertionError(system)


def run(**cfg):
    fx, w = FakeFootage(), FakeWriter()
    needs = [5.0] * len(SEGS)
    # the first-round search, as research_video does it before the rounds, happens inside _find_footage
    res = asyncio.run(RP._find_footage(Ctx(), Cfg(**cfg), w, fx, [dict(s) for s in SEGS], needs, "", [], Stages()))
    return res, fx, w


def test_a_candidate_found_but_not_picked_in_round_one_is_used_in_round_two():
    (assign, order, report), fx, w = run()
    assert set(assign) == {1, 2, 3, 4}
    # segment 3's video was in the first search results but the first pick left it out: round two takes it from the pool
    assert fx.shots[assign[3][0][0]]["vid"] == "vidC"
    assert fx.shots[assign[4][0][0]]["vid"] == "vidD"           # found with the new search word
    assert "newD" in fx.searched and "newC" in fx.searched
    assert [r["round"] for r in report["rounds"]] == [1, 2, 3]
    assert sorted(p["id"] for p in report["rounds"][1]["picked"]) == ["vidC", "vidD", "vidE"]
    assert report["rounds"][1]["segments_to_cover"] == [3, 4, 5]


def test_a_picture_that_does_not_fit_is_not_used_and_the_search_stops_when_nothing_new_is_left():
    (assign, order, report), fx, w = run()
    assert 5 not in assign                                      # confidence 3 < USE_MIN
    assert report["unmatched_after_search"] == [5]
    assert report["rounds"][-1]["stopped"] == "AI 没有从候选里挑出能用的视频"   # round 3: only an unrelated video was left
    assert sorted(order) == ["vidA", "vidB", "vidC", "vidD", "vidE"]
    assert report["video_budget"] == {"used": 5, "max": 40}


def test_the_number_of_rounds_and_videos_are_settings():
    (assign, order, report), _fx, _w = run(rv_rounds=1)
    assert set(assign) == {1, 2} and len(report["rounds"]) == 1
    assert report["unmatched_after_search"] == [3, 4, 5]
    (assign, order, report), _fx, _w = run(rv_max_videos=6)
    assert report["video_budget"]["max"] == 6

def test_when_the_picks_are_cut_every_segment_keeps_its_first_choice():
    n = 8   # 8 segments, each with two videos picked; the budget (6) cannot take them all
    segs = [{"text": f"解说{i}", "visual": f"画面{i}", "queries": [f"q{i}"]} for i in range(1, n + 1)]

    class Fx(FakeFootage):
        async def search(self, query, n_=8, channel=None):
            i = query[1:]
            return [self.meta.setdefault(f"v{i}{x}", {"id": f"v{i}{x}", "title": f"{i}{x}", "channel": "", "duration": 60.0,
                                                      "score": 0.0, "url": ""}) for x in "ab"]

        async def analyze(self, vid, vno, needs):
            return []

    class Wr:
        async def ask_json(self, system, user, **kw):
            if system == P.PICK_SYSTEM:
                return {"picks": {m: [f"v{m}a", f"v{m}b"] for m in re.findall(r"^第 (\d+) 段：", user, re.M)}}
            return {"assign": [], "gaps": []}
    fx = Fx()
    assign, order, report = asyncio.run(RP._find_footage(Ctx(), Cfg(rv_max_videos=6, rv_rounds=1), Wr(), fx, segs, [5.0] * n,
                                                         "", [], Stages()))
    assert order == [f"v{i}a" for i in range(1, 7)]   # not v1a, v1b, v2a, v2b, v3a, v3b
