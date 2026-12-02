"""A must-tell event told over the dialogue after it while its own picture is skipped (E07 of Trinity, 2026-12-02: the torpedo
that breaks the hull is "told" by a line anchored 33 s later, and the 24 s of picture in between are never shown)."""
import asyncio

from aicut_agent.commentary import coverage as C
from aicut_agent.commentary.pipeline import Unit

# E07: the events and the picture-only windows around the end of the story (times in seconds of the film)
LEDGER = [
    {"id": "E116", "start": 1691.0, "end": 1707.0, "importance": 3, "text": "普雷斯顿反复下达紧急解除武装指令"},
    {"id": "E117", "start": 1707.0, "end": 1708.0, "importance": 3, "text": "普雷斯顿留下遗言"},
    {"id": "E118", "start": 1707.0, "end": 1721.0, "importance": 3, "text": "【结局】鱼雷击穿艇体，普雷斯顿与Trinity一同被毁"},
    {"id": "E119", "start": 1721.0, "end": 1730.0, "importance": 2, "text": "烟雾弥漫舱内，德克尔操作控制台"},
    {"id": "E120", "start": 1730.0, "end": 1740.0, "importance": 3, "text": "屏幕亮起 CONNECTION LOST"},
    {"id": "E121", "start": 1740.0, "end": 1747.0, "importance": 3, "text": "艇体保持完好"},
]
VISUALS = [
    {"id": "V033", "start": 1712.0, "end": 1721.0, "important": True, "text": "舱内升起烟雾"},
    {"id": "V034", "start": 1721.0, "end": 1731.0, "important": True, "text": "德克尔在烟雾里操作"},
    {"id": "V035", "start": 1731.0, "end": 1740.0, "important": True, "text": "屏幕亮起"},
    {"id": "V036", "start": 1600.0, "end": 1610.0, "important": False, "text": "走廊"},
]


def unit(uid, a, b, kind="narr", role="", source="", text="一句话", match=None, events=None):
    return Unit(id=uid, kind=kind, act=1, text=text, anchor="", role=role, source=source, src_in=a, src_out=b,
                match_start=a if match is None else match, review={"events": list(events or [])})


def lineup():
    """What E07 got: the torpedo (E118) is told by a line over the dialogue that comes 33 s after it."""
    return [unit("q_228", 1707.8, 1712.3, kind="quote"),               # the last words of the minister
            unit("u_229", 1712.12, 1716.44, events=["E117"]),          # "smoke in the compartment": the first half of V033
            unit("u_230", 1740.32, 1743.69, events=["E118"]),          # "the torpedo hit"
            unit("u_272", 1738.0, 1745.0, role="outro"),               # the closing words: footage chosen later
            unit("r_001", 1700.0, 1740.0, source="prev.mkv")]          # another file


def ids(items):
    return [x["id"] for x in items]


def test_an_event_told_from_far_away_makes_its_window_one_that_must_be_shown():
    got = C.must_show(VISUALS, LEDGER, 0.0, 2000.0, units=lineup())
    # E118 is told by u_230, 19 s after its window; E120 is told by nobody (the ledger check of the pipeline writes that line);
    # V034 touches E120 for one second only; V036 is not important
    assert [(g["id"], g["events"], g["why"]) for g in got] == [("V033", ["E118"], ["displaced"])]
    assert got[0]["event_texts"] == ["【结局】鱼雷击穿艇体，普雷斯顿与Trinity一同被毁"]
    # told in place, the window is not asked for
    near = lineup()
    near[2].match_start = 1713.0
    assert C.must_show(VISUALS, LEDGER, 0.0, 2000.0, units=near) == []
    assert C.must_show(VISUALS, LEDGER, 0.0, 2000.0) == []         # without the line-up nothing is "displaced"


def test_a_highlight_event_and_a_sudden_window_are_asked_for_whoever_tells_them():
    ledger = [dict(e, highlight=True) if e["id"] == "E120" else e for e in LEDGER]
    got = C.must_show(VISUALS, ledger, 0.0, 2000.0, units=[])
    assert [(g["id"], g["why"]) for g in got] == [("V035", ["highlight"])]
    v = [{"id": "V9", "start": 100.0, "end": 108.0, "important": False, "sudden": True, "text": "车撞过来"}]
    assert [(g["id"], g["why"]) for g in C.must_show(v, [], 0.0, 500.0)] == [("V9", ["sudden"])]
    assert C.must_show(v, [], 0.0, 105.0)[0]["end"] == 105.0       # clipped to the story
    assert C.must_show(v, [], 200.0, 500.0) == []                  # outside it
    assert C.must_show(v, [], 0.0, 500.0, excluded=[(99.0, 110.0)]) == []   # inside an excluded range (the intro, the credits)


def test_the_e07_torpedo_stretch_is_found_as_not_shown():
    us = lineup()
    items = C.must_show(VISUALS, LEDGER, 0.0, 2000.0, units=us)
    left = C.unseen(items, C.windows(us))
    assert [(x["id"], x["from"], x["to"]) for x in left] == [("V033", 1716.44, 1721.0)]      # the second half of V033
    # shown by a line that was written for it, or by a scene that plays by itself: found
    assert C.unseen(items, C.windows([*us, unit("u_vg", 1716.5, 1720.5)])) == []
    assert C.unseen(items, C.windows([*us, unit("p_1", 1709.0, 1725.0, kind="quote")])) == []
    # the closing words and the previous episode do not show it
    elsewhere = [unit("u_272", 1712.0, 1722.0, role="outro"), unit("r", 1712.0, 1722.0, source="p")]
    assert C.windows(elsewhere) == [] and ids(C.unseen(items, C.windows(elsewhere))) == ["V033"]


def test_a_small_corner_that_is_not_shown_is_not_reported():
    items = [{"id": "V1", "start": 100.0, "end": 110.0, "events": ["E1"], "sudden": True, "why": ["sudden"]}]
    assert C.unseen(items, [(100.0, 107.5)]) == []               # 2.5 s of 10 s left: too short to matter
    assert ids(C.unseen(items, [(100.0, 106.0)])) == ["V1"]      # 4 s left
    assert ids(C.unseen(items, [(103.0, 105.0)])) == ["V1"]      # the longest part left is 5 s
    assert ids(C.unseen(items, [])) == ["V1"]


def test_pick_keeps_the_sudden_windows_and_those_with_most_events():
    items = [{"id": f"V{k}", "start": float(k), "events": ["E"] * (k % 3), "sudden": k == 7} for k in range(20)]
    got = C.pick(items, limit=4)
    assert len(got) == 4 and "V7" in [g["id"] for g in got]
    assert [g["start"] for g in got] == sorted(g["start"] for g in got)


def test_a_line_goes_after_the_last_line_of_the_story_that_is_not_after_it():
    us = [unit("h", 0, 0, role="hook", match=3000.0), unit("r", 0, 0, role="recap", match=10.0),
          unit("a", 0, 0, match=100.0), unit("b", 0, 0, match=200.0), unit("c", 0, 0, match=300.0),
          unit("o", 0, 0, role="outro", match=1.0)]
    assert C.insert_at(us, 250.0) == 4 and C.insert_at(us, 50.0) == 2 and C.insert_at(us, 999.0) == 5


class Scribe:
    def __init__(self, lines=None, fail=False):
        self.lines, self.fail, self.asked = lines or {}, fail, None

    async def write_sudden_lines(self, items, cast=""):
        self.asked = items
        if self.fail:
            raise RuntimeError("down")
        return self.lines


def test_fill_writes_a_line_for_each_window_from_the_picture_the_event_and_the_lines_around():
    us = [unit("u_227", 1702.0, 1705.0, text="德克尔恳求他离开，他已经没有时间了。", match=1702.0),
          unit("u_229", 1712.12, 1716.44, text="舱内升起烟雾。", match=1712.12, events=["E117"]),
          unit("u_230", 1740.32, 1743.69, text="德克尔低头看着控制台。", match=1740.32, events=["E118"])]
    items = C.unseen(C.must_show(VISUALS, LEDGER, 0.0, 2000.0, units=us), C.windows(us))
    scribe = Scribe({"V033": "鱼雷击穿艇体，普雷斯顿和Trinity一同被毁。"})
    made = asyncio.run(C.fill(scribe, us, items))
    assert [(m["item"]["id"], m["index"]) for m in made] == [("V033", 2)]          # between u_229 and u_230
    ask = scribe.asked[0]
    assert "鱼雷击穿艇体" in ask["event"] and "舱内升起烟雾" in ask["event"]
    assert ask["prev"] == "舱内升起烟雾。" and ask["next"] == "德克尔低头看着控制台。"
    assert asyncio.run(C.fill(Scribe({"V033": "太短"}), us, items)) == []                       # not a line
    assert asyncio.run(C.fill(Scribe(fail=True), us, items)) == []
    assert asyncio.run(C.fill(Scribe({"V033": "德克尔看见画面显示鱼雷来了。"}), us, items)) == []     # talks about the picture
    assert asyncio.run(C.fill(Scribe({"V033": "画面里鱼雷击中了艇体，舱内进水。"}), us, items))[0]["text"] == "鱼雷击中了艇体，舱内进水。"
    assert asyncio.run(C.fill(Scribe(), us, [])) == []
