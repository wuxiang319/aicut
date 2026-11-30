"""电影深度解说：让没看过的人看懂 (commentary/clarity.py) and the words that talk about the material (visuals.is_meta)."""
import asyncio

import pytest

from aicut_agent.commentary import clarity as C
from aicut_agent.commentary import story as story_lib
from aicut_agent.commentary import visuals as V
from aicut_agent.commentary.pipeline import Unit
from aicut_agent.commentary.writer import Writer
from aicut_agent.config import Config


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------------------------------------ words about the material

@pytest.mark.parametrize("text", ["旁白道出，他早已知道真相", "字幕显示他已经死了", "画面显示一扇半开的门", "此时旁白提到那个名字",
                                  "台词里提到一个叫金子的人", "解说员说这只是开始", "屏幕上显示着倒计时"])
def test_lines_that_talk_about_their_source_are_found(text):
    assert V.is_meta(text)


@pytest.mark.parametrize("text", ["张泰把底牌推了回去", "他在手机屏幕上看到了短信", "林夏推开门，地上有血", "金子劝他收手",
                                  "语音提示他还剩三分钟"])
def test_ordinary_story_lines_are_left_alone(text):
    assert not V.is_meta(text)


def test_a_source_phrase_at_the_start_is_taken_off_and_the_rest_kept():
    assert V.plain("旁白道出，他早已知道真相") == "他早已知道真相"
    assert V.plain("此时字幕显示：这一切都是局") == "这一切都是局"
    assert V.plain("画面显示他已经死了") == "画面显示他已经死了"     # what is left would be too short to be a sentence


class RewriteWriter:
    def __init__(self, answers=None, fail=False):
        self.answers = answers or {}
        self.fail = fail
        self.items = None

    async def restyle_picture_lines(self, items, cast=""):
        self.items = items
        if self.fail:
            raise RuntimeError("down")
        return self.answers


def _u(i, text, role="", **review):
    return Unit(id=i, kind="narr", act=1, text=text, anchor="x", role=role, review=dict(review))


def test_sweep_rewrites_the_lines_and_keeps_the_original_in_the_review():
    units = [_u("u_1", "张泰推回了底牌"), _u("u_2", "旁白道出，朴泰英其实早就在布局"), _u("u_3", "金子拉住了他")]
    w = RewriteWriter({"u_2": "朴泰英其实早就在布局，只等张泰入局"})
    res = run(C.sweep_meta(w, units, lambda u: "", ""))
    assert res == {"found": 1, "fixed": 1, "left": []}
    assert units[1].text == "朴泰英其实早就在布局，只等张泰入局" and units[1].review["meta_before"].startswith("旁白道出")
    assert w.items[0]["prev"] == "张泰推回了底牌" and w.items[0]["next"] == "金子拉住了他"


def test_sweep_falls_back_to_cutting_the_phrase_and_reports_what_it_could_not_fix():
    units = [_u("u_1", "旁白道出，朴泰英其实早就在布局"), _u("u_2", "画面显示他倒下了")]
    res = run(C.sweep_meta(RewriteWriter(fail=True), units, lambda u: "", ""))
    assert units[0].text == "朴泰英其实早就在布局"          # the lead is cut, a sentence is left
    assert units[1].text == "画面显示他倒下了" and res["left"] == ["画面显示他倒下了"] and "error" in res
    # a rewrite that still talks about the picture is not used
    units = [_u("u_1", "旁白道出，朴泰英其实早就在布局")]
    run(C.sweep_meta(RewriteWriter({"u_1": "画面显示朴泰英早就在布局"}), units, lambda u: "", ""))
    assert not V.is_meta(units[0].text)


def test_sweep_does_nothing_when_no_line_is_flagged():
    w = RewriteWriter()
    assert run(C.sweep_meta(w, [_u("u_1", "他推开了门")], lambda u: "", "")) == {"found": 0, "fixed": 0, "left": []}
    assert w.items is None


# ------------------------------------------------------------------------------------------------ time lines

def test_era_switches_are_found_where_the_narration_does_not_say_so():
    eras = {"E005": "past", "E006": "past", "E010": "imagined"}
    units = [_u("u_1", "张泰走进赌场", events=["E001"]),
             _u("u_2", "他攥着那枚旧硬币", events=["E005"]),            # present -> past, nothing said
             _u("u_3", "师父把牌推到他面前", events=["E006"]),           # still past
             _u("u_4", "那年冬天，他第一次赢了钱", events=["E007"]),      # past -> present, and the line says "那年"
             _u("u_5", "据他说，那局牌是假的", events=["E010"]),         # present -> imagined, said
             _u("u_6", "朴泰英笑了", events=["E011"]),                  # imagined -> present, nothing said
             _u("u_7", "钩子", role="hook", events=["E020"])]
    sw = C.era_switches(units, eras)
    assert [(x["id"], x["from"], x["to"]) for x in sw] == [("u_2", "present", "past"), ("u_6", "imagined", "present")]
    assert C.era_switches(units, {}) == []                             # one time line: nothing to do


def test_a_bridge_before_the_line_counts_as_saying_so():
    eras = {"E005": "past"}
    units = [_u("u_1", "张泰走进赌场", events=["E001"]),
             _u("u_2", "时间要拨回很多年前", role="explain"),          # no events, but it carries a cue
             _u("u_3", "他攥着那枚旧硬币", events=["E005"])]
    assert C.era_switches(units, eras) == []


class JsonWriter:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_bridges_are_checked_before_they_are_used():
    w = JsonWriter({"bridges": [{"id": "u_2", "text": "要说清这件事，得回到很多年前"}, {"id": "u_3", "text": "画面显示回到过去"},
                                {"id": "u_4", "text": "回"}]})
    items = [{"id": f"u_{i}", "from": "present", "to": "past", "prev": "上一句", "text": "这一句"} for i in (2, 3, 4)]
    assert run(C.write_bridges(w, items)) == {"u_2": "要说清这件事，得回到很多年前"}
    assert "闪回、回忆、前史" in w.prompts[0]


# ------------------------------------------------------------------------------------------------ the first-time viewer

def _lines(n=20):
    return [f"第{i}句解说，讲一件事" for i in range(1, n + 1)]


def test_the_viewer_reports_confusions_and_the_fix_is_written_from_the_storyline():
    w = JsonWriter({"points": [{"line": 5, "kind": "unknown_person", "what": "老郭是谁"},
                               {"line": 9, "kind": "pronoun", "what": "他指谁"},          # not one this step fixes
                               {"line": 12, "kind": "motive_gap", "what": "他为什么收手"}]},
                   {"fixes": [{"line": 5, "text": "老郭是张泰的师父，教他怎样靠算牌活下去"},
                              {"line": 12, "text": "画面显示他想起了师父的话"}]})        # talks about the picture: dropped
    fixes, points = run(C.reader_fixes(w, _lines(), "【故事线】老郭是师父", "张泰；老郭", 6))
    assert [(f["line"], f["kind"]) for f in fixes] == [(5, "unknown_person")]
    assert len(points) == 3 and "老郭是师父" in w.prompts[1] and "[5]" in w.prompts[1] and "[9]" not in w.prompts[1]


def test_a_fix_that_repeats_the_next_lines_is_not_added():
    lines = _lines()
    lines[4] = "老郭是张泰的师父，教他怎样靠算牌活下去"
    w = JsonWriter({"points": [{"line": 5, "kind": "unknown_person", "what": "老郭是谁"}]},
                   {"fixes": [{"line": 5, "text": "老郭是张泰的师父，教他怎样靠算牌活下去"}]})
    assert run(C.reader_fixes(w, lines, "故事线", "", 6))[0] == []


def test_nothing_is_asked_when_there_is_nothing_to_fix_or_no_budget():
    w = JsonWriter({"points": []})
    assert run(C.reader_fixes(w, _lines(), "故事线", "", 6)) == ([], [])
    assert len(w.prompts) == 1                                          # no second call to write fixes
    assert run(C.reader_fixes(JsonWriter(), _lines(), "故事线", "", 0)) == ([], [])


def test_what_the_viewer_already_knows_is_given_to_the_reader():
    w = JsonWriter({"points": []})
    run(C.reader_fixes(w, _lines(), "", "", 6, known="张泰（主角）"))
    assert "已经知道的" in w.prompts[0] and "张泰（主角）" in w.prompts[0]


# ------------------------------------------------------------------------------------------------ budget and settings

def test_the_budget_for_what_is_added_stays_small():
    assert [C.reserve_lines(n) for n in (20, 100, 300, 1000)] == [3, 4, 10, 10]
    assert [C.fix_budget(n) for n in (10, 120, 200, 800)] == [3, 3, 5, 8]


def test_clarity_is_on_by_default_for_films_and_episodes_and_can_be_switched_off():
    from aicut_agent.commentary import pipeline as P

    assert P._settings({"source": "x.mp4"}, Config())["clarity"] is True
    assert P._settings({"source": "x.mp4", "kind": "recap"}, Config())["clarity"] is True
    assert P._settings({"source": "x.mp4", "clarity": False}, Config())["clarity"] is False
    assert P._settings({"source": "x.mp4", "kind": "recap", "clarity": False}, Config())["clarity"] is False
    assert P._settings({"source": "x.mp4"}, Config())["series_known"] == ""


# ------------------------------------------------------------------------------------------------ prompts and quotas

class Capture(Writer):
    def __init__(self):
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"lines": []}


def _act(is_first=True, has_recap=False, eras=None, kind="film", events=None):
    w = Capture()
    act = {"act": 1, "title": "建置", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
    s = {"kind": kind, "mode": "story", "hook_style": "auto"}
    dossier = {"characters": [], "events": events or [], "theme": "", "hook": {"scene": "S009", "anchor": "x", "text": "y"}}
    run(w.act_lines(act, "S001 [00:00-00:10]\n  00:01 台词", dossier, s, is_first, False, [], has_recap=has_recap,
                    eras=eras))
    return w.prompts[0]


def test_the_first_act_of_a_film_asks_for_a_line_that_places_the_story():
    assert "定位句" in _act()
    assert "定位句" not in _act(has_recap=True) and "定位句" not in _act(kind="recap")
    assert "定位句" not in _act(is_first=False)


def test_the_writer_is_told_about_time_lines_only_when_the_film_has_them():
    ev = [{"id": "E001", "time": "00:01", "event": "他攥着旧硬币", "scenes": ["S001"], "importance": 3, "start": 1.0},
          {"id": "E002", "time": "00:05", "event": "师父教他算牌", "scenes": ["S001"], "importance": 3, "start": 5.0}]
    p = _act(eras={"E002": "past"}, events=ev)
    assert "时间线（事件前标【过去】" in p and "E002 [00:05] 【过去】" in p and "E001 [00:01] ★" in p
    assert "时间线（事件前标" not in _act(events=ev)


def test_the_writer_is_not_asked_to_name_its_sources():
    p = _act()
    assert "旁白道出" in p and "画面显示" in p        # as things not to write
    assert "字幕" not in p                            # the film has no subtitles: nothing about them


def test_reasoned_facts_get_two_lines():
    ev = [{"id": "E001", "start": 10.0, "importance": 3, "text": "【真相】监控证明他没去过现场"},
          {"id": "E002", "start": 500.0, "importance": 3, "text": "【身份】草壁是前刑警"},
          {"id": "E003", "start": 900.0, "importance": 3, "text": "他走进了房间"},
          {"id": "E004", "start": 1400.0, "importance": 3, "text": "【动机】他想替姐姐讨回公道"}]
    assert story_lib.quotas(ev) == {"E001": 2, "E002": 1, "E003": 1, "E004": 2}
