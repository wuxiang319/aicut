"""Clarity for the episodes of a series: what the earlier episodes made clear (facts.py), story lines that run side by side
(clarity.tag_threads), and the prompts of the episode writer."""
import asyncio
import json

from aicut_agent.commentary import clarity as C
from aicut_agent.commentary import facts as F
from aicut_agent.commentary import storyline as SL
from aicut_agent.commentary.pipeline import Unit
from aicut_agent.commentary.writer import Writer


def run(coro):
    return asyncio.run(coro)


def storyline(*points, rules=()):
    return {"rules": [{"text": t, "sure": sure} for t, sure in rules],
            "key_points": [{"t": 10.0 * i, "kind": k, "text": t, "inferred": inf} for i, (k, t, inf) in enumerate(points, 1)]}


# ------------------------------------------------------------------------------------------------ the facts file

def test_the_facts_of_a_storyline_are_the_ones_that_carry_on_and_rest_on_the_text():
    sl = storyline(("rule", "去过树下的人会被诅咒", False), ("identity", "草壁是前刑警", False), ("truth", "监控证明他没去过", True),
                   ("outcome", "龙也被带走了", False), ("layer", "开篇的自白是上吊前说的", False), ("motive", "他想替姐姐讨回公道", False),
                   rules=[("规则一：夜里不能出门", True), ("一个推测的规则", False)])
    got = F.facts_of(sl)
    assert [(f["kind"], f["text"]) for f in got] == [
        ("rule", "规则一：夜里不能出门"), ("rule", "去过树下的人会被诅咒"), ("identity", "草壁是前刑警"), ("motive", "他想替姐姐讨回公道")]


def test_an_episode_sees_the_facts_of_the_episodes_before_it_and_never_its_own(tmp_path):
    reg = F.FactsRegistry(tmp_path / F.FILE)
    for n, text in ((1, "老郭是张泰的师父"), (2, "赌桌上不能碰对方的牌"), (3, "朴泰英在找人质")):
        reg.add_episode(tmp_path / f"{n:02d}.mp4", storyline(("identity", text, False)))
    assert [f["text"] for f in reg.known(tmp_path / "03.mp4")] == ["老郭是张泰的师父", "赌桌上不能碰对方的牌"]
    assert [f["text"] for f in reg.known(tmp_path / "01.mp4")] == []
    assert reg.known(tmp_path / "02.mp4")[0]["ep"] == 1
    text = reg.as_text(tmp_path / "03.mp4")
    assert "- 【身份】老郭是张泰的师父（第1集）" in text
    assert F.known_texts(text) == ["老郭是张泰的师父", "赌桌上不能碰对方的牌"]        # the plain facts again


def test_making_an_episode_again_replaces_its_facts_and_the_same_fact_is_told_once(tmp_path):
    reg = F.FactsRegistry(tmp_path / F.FILE)
    reg.add_episode(tmp_path / "01.mp4", storyline(("rule", "去过树下的人会被诅咒", False)))
    reg.add_episode(tmp_path / "02.mp4", storyline(("rule", "去过树下的人都会被诅咒", False)))     # the same rule, told again
    assert len(reg.known(tmp_path / "03.mp4")) == 1
    reg.add_episode(tmp_path / "01.mp4", storyline(("rule", "完全不同的另一条规则", False)))
    assert [f["text"] for f in reg.known(tmp_path / "03.mp4")] == ["完全不同的另一条规则", "去过树下的人都会被诅咒"]   # by episode


def test_the_registry_is_built_from_the_storylines_the_earlier_episodes_left(tmp_path):
    for n in (1, 2, 3):
        d = tmp_path / f"{n:02d}.aicut解说"
        d.mkdir()
        (d / "storyline.json").write_text(json.dumps(
            {"_key": {"v": 1}, "value": storyline(("identity", f"第{n}集里的一个身份", False))}), encoding="utf-8")
    (tmp_path / "02.aicut解说" / "storyline.json").write_text("not json", encoding="utf-8")      # one is unreadable
    reg = F.FactsRegistry(tmp_path / F.FILE)
    assert reg.sync(tmp_path / "03.mp4") == 1                       # episode 1 only: 2 is broken, 3 is the one being made
    assert [f["text"] for f in reg.known(tmp_path / "03.mp4")] == ["第1集里的一个身份"]
    again = F.FactsRegistry(tmp_path / F.FILE)
    again.sync(tmp_path / "03.mp4")
    assert [f["src"] for f in again.facts] == ["01"]               # it was saved


def test_a_registry_with_nothing_in_it_says_nothing(tmp_path):
    reg = F.FactsRegistry(tmp_path / F.FILE)
    assert reg.sync(tmp_path / "01.mp4") == 0 and reg.as_text(tmp_path / "01.mp4") == ""


# ------------------------------------------------------------------------------------------------ the storyline of an episode

def test_key_points_the_earlier_episodes_made_clear_are_not_must_tell_events_again():
    events = []
    sl = storyline(("identity", "老郭是张泰的师父", False), ("truth", "朴泰英偷换了牌", False))
    res = SL.merge_key_points(events, sl, ["老郭是张泰的师父"])
    assert [e["text"] for e in events] == ["【真相】朴泰英偷换了牌"] and res["known_skipped"] == 1
    events = []
    assert "known_skipped" not in SL.merge_key_points(events, sl)        # a film: nothing known, nothing skipped
    assert len(events) == 2


class Capture:
    def __init__(self, answer=None):
        self.prompts = []
        self.answer = answer if answer is not None else {}

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return self.answer


def test_the_storyline_prompt_of_an_episode_lists_what_is_known():
    w = Capture({"synopsis": "x"})
    try:
        run(SL.build(w, "S001\n  00:01 台词", "张泰", True, "- 【身份】老郭是张泰的师父（第1集）"))
    except ValueError:
        pass                                                           # the answer is not a storyline: only the prompt matters
    assert "前几集已经讲清楚的事" in w.prompts[0] and "老郭是张泰的师父" in w.prompts[0]
    w = Capture({"synopsis": "x"})
    try:
        run(SL.build(w, "S001\n  00:01 台词", "", True))
    except ValueError:
        pass
    assert "前几集已经讲清楚的事" not in w.prompts[0]


# ------------------------------------------------------------------------------------------------ story lines side by side

def _ledger(n=12):
    return [{"id": f"E{i:03d}", "start": 10.0 * i, "text": f"事件{i}"} for i in range(1, n + 1)]


async def _cached(path, key, make):
    return await make()


def _lines_threads(answer):
    return Capture(answer)


def test_crosscut_story_lines_are_found_and_a_film_told_in_two_halves_is_not():
    order = [f"E{i:03d}" for i in range(1, 13)]
    crosscut = {i: ("张泰" if k % 2 == 0 else "警局") for k, i in enumerate(order)}
    halves = {i: ("张泰" if k < 6 else "警局") for k, i in enumerate(order)}
    assert C.parallel_threads(crosscut, order) is True
    assert C.parallel_threads(halves, order) is False                  # only one switch
    assert C.parallel_threads({i: "张泰" for i in order}, order) is False
    assert C.parallel_threads({i: n for i, n in list(crosscut.items())[:5]}, order) is False     # too few events belong to a line


def test_tag_threads_reads_the_answer_and_keeps_only_real_crosscutting():
    rep = {}
    w = Capture({"threads": [{"name": "张泰", "events": ["E001-E012"][:0] + ["E001", "E003", "E005", "E007", "E009", "E011"]},
                             {"name": "警局", "events": ["E002", "E004", "E006", "E008", "E010", "E012"]}]})
    got = run(C.tag_threads(w, _ledger(), "", __import__("pathlib").Path("."), {}, _cached, lambda *a: "h", rep))
    assert got["E001"] == "张泰" and got["E002"] == "警局" and len(got) == 12
    assert rep["threads"] == {"张泰": 6, "警局": 6}
    assert "几条故事线交替进行" in w.prompts[0] and "E012" in w.prompts[0]
    one = Capture({"threads": []})
    assert run(C.tag_threads(one, _ledger(), "", __import__("pathlib").Path("."), {}, _cached, lambda *a: "h", {})) == {}


def _u(i, text, events=(), role=""):
    return Unit(id=i, kind="narr", act=1, text=text, anchor="x", role=role, review={"events": list(events)})


def test_thread_switches_are_found_where_the_narration_does_not_say_so():
    th = {"E001": "张泰", "E002": "警局", "E003": "张泰", "E004": "警局"}
    units = [_u("u_1", "张泰在赌场里坐下", ["E001"]),
             _u("u_2", "探员调出了赌场的监控", ["E002"]),                  # nothing says the story went to the police
             _u("u_3", "另一边，张泰把牌推了回去", ["E003"]),             # said
             _u("u_4", "警局里一片安静", ["E004"]),                       # the line names the new line's place
             _u("u_5", "钩子", ["E001"], role="hook")]
    sw = C.thread_switches(units, th)
    assert [(x["id"], x["from"], x["to"], x["kind"]) for x in sw] == [("u_2", "张泰", "警局", "thread")]
    assert C.thread_switches(units, {}) == []


def test_bridges_for_story_lines_are_asked_for_in_their_own_words():
    w = Capture({"bridges": [{"id": "u_2", "text": "另一边，探员正在查赌场的监控"}]})
    items = [{"id": "u_2", "kind": "thread", "from": "张泰", "to": "警局", "prev": "上一句", "text": "探员调出了监控"},
             {"id": "u_9", "kind": "era", "from": "present", "to": "past", "prev": "上一句", "text": "他攥着旧硬币"}]
    assert run(C.write_bridges(w, items)) == {"u_2": "另一边，探员正在查赌场的监控"}
    p = w.prompts[0]
    assert "故事线切换：从“张泰”这条线 → 到“警局”这条线" in p and "时间线切换：从现在" in p and "还记得" in p


# ------------------------------------------------------------------------------------------------ the writer of an episode

class WriterCapture(Writer):
    def __init__(self):
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"lines": []}


def _act(kind="recap", clarity=True, is_first=True, has_recap=False, eras=None, threads=None, known="", storyline="故事线"):
    w = WriterCapture()
    act = {"act": 1, "title": "x", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
    s = {"kind": kind, "mode": "story", "hook_style": "auto", "clarity": clarity, "series_known": known}
    ev = [{"id": "E001", "time": "00:01", "event": "他攥着旧硬币", "scenes": ["S001"], "importance": 3, "start": 1.0},
          {"id": "E002", "time": "00:05", "event": "探员调监控", "scenes": ["S001"], "importance": 3, "start": 5.0}]
    dossier = {"characters": [], "events": ev, "theme": "", "hook": {"scene": "S009", "anchor": "x", "text": "y"}}
    run(w.act_lines(act, "S001 [00:00-00:10]\n  00:01 台词", dossier, s, is_first, False, [], has_recap=has_recap,
                    storyline=storyline, eras=eras, threads=threads))
    return w.prompts[0]


def test_an_episode_is_told_what_the_viewer_already_knows():
    p = _act(known="- 【身份】老郭是张泰的师父（第1集）")
    assert "前几集已经讲清楚的事" in p and "老郭是张泰的师父" in p and "不要再解释" in p
    assert "前几集已经讲清楚的事" not in _act(known="")
    assert "前几集已经讲清楚的事" not in _act(kind="film", known="")


def test_an_episode_with_clarity_gets_the_larger_explain_allowance_and_a_placing_line():
    assert "每幕最多 8 句" in _act(clarity=True)
    assert "每幕最多 5 句" in _act(clarity=False)
    assert "定位句" in _act(clarity=True)                              # the first episode has no recap
    assert "定位句" not in _act(clarity=True, has_recap=True)           # a recap opens the episode instead
    assert "定位句" not in _act(clarity=False)


def test_an_episode_flashback_may_point_back_to_the_earlier_episodes():
    p = _act(eras={"E002": "past"})
    assert "还记得" in p and "剧集的一集" in p
    assert "剧集的一集" not in _act(kind="film", eras={"E002": "past"})


def test_the_writer_is_told_where_the_story_lines_are():
    p = _act(threads={"E001": "张泰", "E002": "警局"})
    assert "E001 [00:01] 【线：张泰】" in p and "E002 [00:05] 【线：警局】" in p and "另一边，X……" in p
    assert "【线：" not in _act()
