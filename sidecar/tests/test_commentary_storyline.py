"""Unit tests for the whole-film storyline step (commentary/storyline.py) and the per-call thinking effort."""
import asyncio
import json

import pytest

from aicut_agent import llmcall
from aicut_agent.commentary import storyline as SL

RAW = {
    "logline": "一句话", "structure": "三层：现在调查、各人自白、闪回",
    "characters": [
        {"name": "龙也", "orig": "タツヤ", "aliases": ["达也", "立屋"], "look": "金发", "role": "翔太的发小", "fate": "片中没有交代"},
        {"name": "", "orig": "无名"},
    ],
    "rules": [{"text": "去过树下的人会被诅咒", "t": "07:01", "sure": False}, "只有一句话的规则"],
    "synopsis": "翔太恨龙也（07:01）。计划落空（1:10:08）。",
    "key_points": [
        {"t": "21:15", "kind": "identity", "text": "草壁是前刑警"},
        {"t": "bad", "kind": "rule", "text": "时间不对的会被丢掉"},
        {"t": "01:10:08", "kind": "bogus-kind", "text": "监控证明龙也没去树下"},
        {"t": "5:00", "kind": "layer", "text": "开篇的自白是翔太上吊前对手机说的"},
        {"t": "6:00", "kind": "rule", "text": ""},
    ],
    "unclear": ["杏的真实身份"],
}


def test_clean_fixes_the_shape():
    sl = SL.clean(RAW)
    assert [c["name"] for c in sl["characters"]] == ["龙也"]                    # a person without a name is dropped
    assert sl["characters"][0]["aliases"] == ["达也", "立屋"]
    assert [r["text"] for r in sl["rules"]] == ["去过树下的人会被诅咒", "只有一句话的规则"]
    assert sl["rules"][0]["sure"] is False and sl["rules"][1]["sure"] is True
    assert [p["t"] for p in sl["key_points"]] == [300.0, 1275.0, 4208.0]        # sorted, bad time / empty text dropped
    assert sl["key_points"][2]["kind"] == "truth"                               # unknown kind falls back


def test_clean_refuses_an_answer_without_a_story():
    with pytest.raises(ValueError):
        SL.clean({"characters": [{"name": "甲"}]})
    with pytest.raises(ValueError):
        SL.clean("不是对象")


def test_cast_and_text_forms():
    sl = SL.clean(RAW)
    assert "龙也（タツヤ，转写里也写作达也、立屋）：金发；翔太的发小" in SL.cast_text(sl)
    text = SL.to_text(sl)
    assert "人名只用这里的写法" in text and "完整故事" in text and "[21:15] 身份：草壁是前刑警" in text
    assert "【推测，" in text and "不要替它编" in text
    assert "完整故事" not in SL.to_text(sl, full=False)
    assert SL.to_text({}) == ""


def test_key_points_join_the_event_chain():
    sl = SL.clean(RAW)
    events = [
        {"start": 1270.0, "text": "草壁是前刑警", "importance": 1, "gap": ""},       # the same fact, near 21:15
        {"start": 4200.0, "text": "草壁调取监控", "importance": 2, "gap": ""},       # near 1:10:08 but another event
    ]
    got = SL.merge_key_points(events, sl)
    assert got == {"raised": 1, "added": 2}
    assert events[0]["importance"] == 3 and events[0]["text"] == "草壁是前刑警"
    added = [e for e in events if e.get("source") == "storyline"]
    assert sorted(e["start"] for e in added) == [300.0, 4208.0]
    assert all(e["importance"] == 3 for e in added)
    assert any(e["text"] == "【叙事层次】开篇的自白是翔太上吊前对手机说的" for e in added)


SCENES = """S001 [00:36-01:08]
  00:36 初めまして 村井翔太と言います
  21:15 すげー後悔して
  01:10:08 [画面 V120 · 9 秒]★ 监控画面里，金发男子一直站在车旁，没有走进树林。
"""


def test_a_quote_that_is_not_in_the_film_marks_the_claim_as_inferred():
    sl = SL.clean({**RAW, "rules": [{"text": "规则甲", "t": "07:01", "sure": True, "quote": "初めまして 村井翔太と言います"},
                                    {"text": "规则乙", "t": "07:02", "sure": True, "quote": "片里根本没有这句话"},
                                    {"text": "规则丙", "t": "07:03", "sure": True}],
                   "key_points": [{"t": "21:15", "kind": "motive", "text": "翔太后悔", "quote": "すげー　後悔して"},
                                  {"t": "01:10:08", "kind": "truth", "text": "龙也没去树下", "quote": "金发男子一直站在车旁，没有走进树林"},
                                  {"t": "30:00", "kind": "outcome", "text": "五人全部上吊", "quote": "五人全部上吊身亡"},
                                  {"t": "31:00", "kind": "rule", "text": "没有引文", "quote": "短"}]})
    assert SL.check_evidence(sl, SCENES) == {"unverified": 4}
    assert [r["sure"] for r in sl["rules"]] == [True, False, False]
    assert [p["inferred"] for p in sl["key_points"]] == [False, True, True, False]   # by time: 21:15, 30:00, 31:00, 1:10:08 (spaces and punctuation do not matter)
    text = SL.to_text(sl)
    assert text.count("不要当事实讲") == 4 and "五人全部上吊" in text
    events = []
    assert SL.merge_key_points(events, sl) == {"raised": 0, "added": 2}             # inferred ones are not must-tell events
    assert sorted(e["start"] for e in events) == [1275.0, 4208.0]
    assert SL.stats(sl)["inferred"] == 4


def test_a_fate_needs_its_own_evidence():
    sl = SL.clean({**RAW, "characters": [
        {"name": "翔太", "fate": "上吊身亡", "fate_quote": "すげー後悔して"},
        {"name": "龙也", "fate": "也上吊身亡了", "fate_quote": ""},
        {"name": "美玲", "fate": "片中没有交代"}]})
    SL.check_evidence(sl, SCENES)
    assert [bool(c.get("fate_inferred")) for c in sl["characters"]] == [False, True, False]
    assert SL.to_text(sl).count("【推断，片中没有明确依据】") == 1


class Fake:
    def __init__(self, raw):
        self.raw, self.calls = raw, []

    async def ask_json(self, system, user, **kw):
        self.calls.append((system, user, kw))
        return self.raw


def test_build_asks_as_a_writing_call():
    w = Fake(RAW)
    sl = asyncio.run(SL.build(w, "S001 [00:00-01:00]\n  00:01 台词", "旧人物表"))
    assert w.calls[0][2]["think"] == "@write" and sl["synopsis"]
    assert "旧人物表" in w.calls[0][1] and "S001" in w.calls[0][1]


def test_ensure_caches_and_survives_a_failure(tmp_path):
    store = {}

    async def cached(path, key, make):
        if path in store and store[path][0] == key:
            return store[path][1]
        v = await make()
        store[path] = (key, v)
        return v

    w, report = Fake(RAW), {}
    a = asyncio.run(SL.ensure(w, tmp_path, {"k": 1}, "资料", "", cached, lambda *p: "h", report))
    b = asyncio.run(SL.ensure(w, tmp_path, {"k": 1}, "资料", "", cached, lambda *p: "h", report))
    assert a == b and len(w.calls) == 1                                          # second time: cache
    assert (tmp_path / "storyline.txt").read_text(encoding="utf-8").startswith("【全片故事线")
    assert report["storyline"]["key_points"] == 3
    bad, report2 = Fake({"synopsis": ""}), {}
    assert asyncio.run(SL.ensure(bad, tmp_path / "x", {}, "资料", "", cached, lambda *p: "h", report2)) == {}
    assert "没有完整的故事" in report2["storyline"]["error"]


# --- thinking effort per call ---------------------------------------------------------------------------------

class Cfg:
    def __init__(self, thinking):
        self.thinking = thinking

    def get(self, section, key):
        return self.thinking


@pytest.mark.parametrize("user,want,expect", [
    ("medium", "high", "high"),      # the call needs more than the user's setting
    ("high", "high", "high"),
    ("low", "high", "high"),
    ("default", "high", "high"),     # nothing is sent by default: this call sends high
    ("none", "high", "none"),        # the user switched thinking off: not overridden
    ("disable", "high", "disable"),
    ("high", "medium", "high"),      # never lowers the user's setting
])
def test_raised(user, want, expect):
    assert llmcall.raised("" if user == "default" else user, want) == expect


def test_apply_uses_the_user_setting_without_at_least_and_falls_back_when_refused():
    assert llmcall.apply(Cfg("medium"), {})["reasoning_effort"] == "medium"
    assert llmcall.apply(Cfg("medium"), {}, "high")["reasoning_effort"] == "high"
    assert "reasoning_effort" not in llmcall.apply(Cfg("default"), {})
    llmcall._rejected.add(("", "high"))   # (model, value): the payload names no model here
    try:
        assert llmcall.apply(Cfg("medium"), {}, "high")["reasoning_effort"] == "medium"   # endpoint refused 'high'
    finally:
        llmcall._rejected.discard(("", "high"))
    json.dumps(llmcall.apply(Cfg("low"), {}, "high"))


def test_an_episode_is_told_it_is_one_episode_of_a_series():
    film, ep = Fake(RAW), Fake(RAW)
    asyncio.run(SL.build(film, "S001 [00:00-01:00]\n  00:01 台词"))
    asyncio.run(SL.build(ep, "S001 [00:00-01:00]\n  00:01 台词", "", episode=True))
    assert "**其中一集**" not in film.calls[0][1] and "**其中一集**" in ep.calls[0][1] and "不要替后面的剧情编结局" in ep.calls[0][1]


def test_the_episode_flag_is_part_of_the_cache_key(tmp_path):
    seen = []

    async def cached(path, key, make):
        seen.append(key)
        return await make()

    for episode in (False, True):
        asyncio.run(SL.ensure(Fake(RAW), tmp_path, {"k": 1}, "资料", "", cached, lambda *p: "h", {}, episode=episode))
    assert "episode" not in seen[0] and seen[1]["episode"] == 1
