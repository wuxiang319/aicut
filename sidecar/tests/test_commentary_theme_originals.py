"""Original sound in the theme commentary: finding the spoken line of a quote, the clip around it, the gate (budget,
spacing), and what the picture windows do with such a line."""

import asyncio

from aicut_agent.commentary import theme as T
from aicut_agent.commentary import themequotes as TQ

SEGS = [
    {"start": 10.0, "end": 12.0, "text": "첫 번째"},
    {"start": 12.3, "end": 14.0, "text": "두 번째"},
    {"start": 14.2, "end": 15.0, "text": "세 번째"},
    {"start": 40.0, "end": 41.0, "text": "멀리"},
    {"start": 60.0, "end": 60.5, "text": "짧다"},
    {"start": 80.0, "end": 95.0, "text": "아주 긴 대사"},
]


def test_candidates_are_the_lines_around_the_time_in_time_order():
    assert TQ.candidates(12.0, SEGS, 0.0, 1000.0) == [0, 1, 2]
    assert TQ.candidates(12.0, SEGS, 0.0, 1000.0, limit=2) == [0, 1]
    assert TQ.candidates(500.0, SEGS, 0.0, 1000.0) == []
    # outside the story (before the start, after the cutoff) is not offered
    assert TQ.candidates(12.0, SEGS, 13.0, 1000.0) == [1, 2]


def test_a_pick_is_a_position_or_a_range_of_consecutive_lines():
    allowed = [4, 5, 6, 9]
    assert TQ.parse_pick("2", allowed) == [5]
    assert TQ.parse_pick(2, allowed) == [5]
    assert TQ.parse_pick("1-3", allowed) == [4, 5, 6]
    assert TQ.parse_pick("3-4", allowed) == []      # 6 and 9 are not next to each other
    assert TQ.parse_pick(None, allowed) == []
    assert TQ.parse_pick("none", allowed) == []
    assert TQ.parse_pick("9", allowed) == []
    assert TQ.parse_pick("a", allowed) == []
    assert TQ.parse_pick("1-4", allowed) == []      # more than three lines is not one utterance


def test_the_clip_starts_before_the_first_word_and_ends_after_the_last():
    assert TQ.window_for([0], SEGS, 0.0, 1000.0) == (9.9, 12.3)
    a, b = TQ.window_for([1], SEGS, 0.0, 1000.0)
    assert a == 12.2 and b == 14.2 - 0.03       # the next voice starts at 14.2: stop just before it
    assert TQ.window_for([0, 1], SEGS, 0.0, 1000.0)[0] == 9.9


def test_a_clip_that_is_too_short_too_long_or_not_one_utterance_is_not_made():
    assert TQ.window_for([4], SEGS, 0.0, 1000.0) is None          # 0.5 s of speech + pads < 1.2 s
    assert TQ.window_for([5], SEGS, 0.0, 1000.0) is None          # 15 s
    assert TQ.window_for([2, 3], SEGS, 0.0, 1000.0) is None       # 25 s apart
    assert TQ.window_for([], SEGS, 0.0, 1000.0) is None
    # not past the end of the story
    assert TQ.window_for([0], SEGS, 0.0, 10.5) is None


def test_the_budget_is_generous_the_film_s_own_voice_is_used_wherever_it_is_found():
    assert TQ.max_originals(20) == 40
    assert TQ.max_originals(4) == 8
    assert TQ.max_originals(60) == 40


def pick(id_, line, start, end, conf="high"):
    return {"id": id_, "line": line, "start": start, "end": end, "conf": conf, "heard": ""}


def test_gate_keeps_the_sure_ones_within_budget_and_apart():
    picks = [pick("L1", 5, 10, 13, "low"), pick("L2", 6, 20, 23, "high"), pick("L3", 20, 50, 53, "low"),
             pick("L4", 40, 80, 83, "high")]
    kept, notes = TQ.gate(picks, 3)
    ids = [p["id"] for p in kept]
    assert ids == ["L2", "L3", "L4"]            # script order
    assert "L1" not in ids                      # next to L2 (one line apart) and not sure
    assert any("L1" in n for n in notes)
    kept, _ = TQ.gate(picks, 1)
    assert [p["id"] for p in kept] == ["L2"]    # the first of the sure ones


def test_gate_drops_the_same_stretch_of_film_twice():
    kept, notes = TQ.gate([pick("L1", 5, 10, 14), pick("L2", 30, 12, 16)], 5)
    assert [p["id"] for p in kept] == ["L1"] and notes


# ---------------------------------------------------------------------------------------------- asking the model

class FakeWriter:
    def __init__(self, answers):
        self.answers = answers
        self.prompts = []

    async def ask_json(self, system, user, **_k):
        self.prompts.append(user)
        return self.answers


def L(id_, text, typ="quote", at=11.0):
    return T.Line(id=id_, text=text, type=typ, at=at)


def test_only_quote_lines_are_looked_up_and_a_wrong_answer_is_ignored():
    lines = [L("L1", "一个事实", "fact"), L("L2", "第一句原话"), L("L3", "第二句原话", at=500.0), L("L4", "第三句原话")]
    w = FakeWriter({"L2": {"pick": "1-2", "conf": "high"}, "L4": {"pick": "9", "conf": "high"}, "L1": {"pick": "1", "conf": "high"}})
    got = asyncio.run(TQ.pick_originals(w, lines, SEGS, 0.0, 1000.0, "ko"))
    assert list(got) == ["L2"]                       # L1 is a fact, L3 has no line near it, L4 picked a line that is not offered
    assert got["L2"]["segments"] == [0, 1] and got["L2"]["conf"] == "high"
    assert "L1｜" not in w.prompts[0] and "L2｜" in w.prompts[0] and "ko" in w.prompts[0]


def test_a_null_pick_keeps_the_narrators_voice():
    w = FakeWriter({"L2": {"pick": None, "conf": "low"}})
    assert asyncio.run(TQ.pick_originals(w, [L("L2", "原话")], SEGS, 0.0, 1000.0, "ko")) == {}


# ---------------------------------------------------------------------------------------------- picture windows

def test_a_line_with_the_films_own_sound_keeps_its_moment_and_others_do_not_take_it():
    q = T.Line(id="L1", text="原话", type="quote", at=100.0, audio_dur=3.0, kind="quote",
               orig={"start": 100.0, "end": 103.0, "conf": "high"})
    n = T.Line(id="L0", text="旁白", at=100.5, audio_dur=3.5)    # comes first in the script but wants the same minute
    T._assign_windows([n, q], [], 0.0, 1000.0, False)
    assert q.pieces == [[100.0, 3.0]] and q.src_in == 100.0 and q.src_out == 103.0 and q.shift == 0.0
    a, d = n.pieces[0]
    assert min(a + d, 103.0) - max(a, 100.0) <= 0.3 * d      # at most the shared tolerance of overlap


# ---------------------------------------------------------------------------------------------- the whole step

class Ctx:
    def progress(self, *_a, **_k):
        pass


def prep_stub():
    return T.Prep(tr={"language": "ko"}, segments=SEGS, speech=SEGS, scenes=[], cuts=[], cutoff=1000.0, band=None,
                  visuals=[], vis_by={}, ledger=[], key={"path": "film.mkv", "size": 1, "mtime": 1})


def settings(**kw):
    return {"orig_quotes": True, "orig_max": 0, "target_sec": 1200.0, "start_sec": 0.0, **kw}


def test_found_quotes_play_the_films_sound_and_the_rest_stay_with_the_narrator(tmp_path, monkeypatch):
    seen = {}

    async def fake_verify(cfg, src, quotes, transcript_text, language, cutoff, model):
        seen["ids"] = [q.id for q in quotes]
        seen["lang"] = language
        return set(), [], []
    monkeypatch.setattr(T, "verify_quotes", fake_verify)
    lines = [L("L1", "事实", "fact"), L("L2", "原话一"), L("L3", "原话二", at=40.0)]
    w = FakeWriter({"L2": {"pick": "1-2", "conf": "high"}, "L3": {"pick": None, "conf": "low"}})
    report = {}
    cfg = type("C", (), {"get": lambda self, *a: ""})()
    n = asyncio.run(T._originals(Ctx(), cfg, settings(), tmp_path / "film.mkv", prep_stub(), lines, w, tmp_path, report))
    assert n == 1 and seen == {"ids": ["L2"], "lang": "ko"}
    q = lines[1]
    assert q.orig and q.kind == "quote" and q.audio == "" and abs(q.audio_dur - (q.orig["end"] - q.orig["start"])) < 1e-6
    assert not lines[0].orig and not lines[2].orig
    assert report["originals"]["used"] == 1 and report["originals"]["quote_lines"] == 2
    # a second run reads the cache: the model is not asked again
    asked = len(w.prompts)
    lines2 = [L("L1", "事实", "fact"), L("L2", "原话一"), L("L3", "原话二", at=40.0)]
    asyncio.run(T._originals(Ctx(), cfg, settings(), tmp_path / "film.mkv", prep_stub(), lines2, w, tmp_path, {}))
    assert len(w.prompts) == asked and lines2[1].orig


def test_a_clip_the_recheck_rejects_is_not_used(tmp_path, monkeypatch):
    async def fake_verify(cfg, src, quotes, *_a):
        return {quotes[0].id}, [f"{quotes[0].id} 没听清"], []
    monkeypatch.setattr(T, "verify_quotes", fake_verify)
    lines = [L("L2", "原话一")]
    w = FakeWriter({"L2": {"pick": "1", "conf": "high"}})
    cfg = type("C", (), {"get": lambda self, *a: ""})()
    report = {}
    assert asyncio.run(T._originals(Ctx(), cfg, settings(), tmp_path / "f.mkv", prep_stub(), lines, w, tmp_path, report)) == 0
    assert not lines[0].orig and any("没听清" in x for x in report["originals"]["notes"])


def test_the_option_off_or_a_failing_model_leaves_every_quote_with_the_narrator(tmp_path):
    cfg = type("C", (), {"get": lambda self, *a: ""})()
    lines = [L("L2", "原话一")]
    assert asyncio.run(T._originals(Ctx(), cfg, settings(orig_quotes=False), tmp_path / "f.mkv", prep_stub(), lines,
                                    FakeWriter({}), tmp_path, {})) == 0

    class Broken:
        async def ask_json(self, *a, **k):
            raise RuntimeError("接口出错")
    report = {}
    assert asyncio.run(T._originals(Ctx(), cfg, settings(), tmp_path / "f.mkv", prep_stub(), lines, Broken(), tmp_path, report)) == 0
    assert "接口出错" in report["originals"]["error"] and not lines[0].orig


# ---------------------------------------------------------------------------------------------- Korean and Japanese lines

def test_korean_and_japanese_lines_have_tokens():
    from aicut_agent.commentary.scenes import tokenize

    assert tokenize("검은색 옷이 없어서.") == list("검은색옷이없어서")
    assert tokenize("ありがとう、カタカナ") == list("ありがとうカタカナ")
    assert tokenize("Hello 안녕 你好") == ["hello", "안", "녕", "你", "好"]
    assert tokenize("ｶﾀｶﾅ") == list("カタカナ")        # half-width kana are folded in


def test_a_korean_anchor_is_found_in_the_transcript():
    from aicut_agent.commentary.resolve import find_anchor
    from aicut_agent.commentary.scenes import build_scenes, build_tokens

    segs = [{"start": 96.0, "end": 98.0, "text": "검은색 옷이 없어서 이걸 입었는데"},
            {"start": 98.0, "end": 100.0, "text": "이상해 보일 것 같아, 그치?"},
            {"start": 120.0, "end": 122.0, "text": "차라리 남세고 데리고 가랬어."}]
    tokens = build_tokens(segs)
    scenes = build_scenes(segs, tokens)
    m = find_anchor("이상해 보일 것 같아", tokens, segs, scenes, scenes[0].id)
    assert m is not None and 98.0 <= m.start < 99.0 and m.end <= 100.0
    assert find_anchor("전혀 다른 문장입니다", tokens, segs, scenes, scenes[0].id) is None
