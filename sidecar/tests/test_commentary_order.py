"""A 'story' line anchored far ahead (the hook's scene) used to drag every later line behind the picture:
an 8-minute episode came out with 23 of 106 lines. Out-of-order lines are now removed first."""

from aicut_agent.commentary import pipeline as P


def narr(i, anchor, role="", act=1, text=None):
    u = P.Unit(id=f"u{i}", kind="narr", act=act, text=text or "解说" * 12, anchor="", role=role, match_start=anchor)
    u.audio_dur = 4.0
    return u


def quote(i, anchor, act=2):
    u = P.Unit(id=f"q{i}", kind="quote", act=act, text="原声", anchor="", match_start=anchor)
    u.quote_end = anchor + 2.0
    return u


def ep04_like():
    """Anchors of episode 04 as the writer produced them: two hook lines from the end of the film, the story
    from 53 s on, two more act-1 lines that were anchored in the hook's scene (~2300 s), then acts 2-4."""
    units = [narr(1, 2309, "hook"), narr(2, 2326, "hook")]
    units += [narr(3 + i, 53 + i * 35) for i in range(18)]                      # 53 .. 648
    units += [narr(30, 2295), narr(31, 2331)]                                   # the culprits
    units += [narr(40 + i, 725 + i * 28, act=2) for i in range(30)]             # 725 .. 1537
    units.insert(34, quote(1, 1055))  # between the act-2 lines anchored at 1033 and 1061
    units += [narr(80 + i, 1614 + i * 18, act=3) for i in range(30)]            # 1614 .. 2136
    units += [narr(120 + i, 2231 + i * 31, act=4) for i in range(16)]           # 2231 .. 2696
    return units


def shifts(units):
    P._assign_windows(units, 0.0, 2771.0, None, [], None)
    return [u for u in units if u.kind == "narr" and u.role not in ("hook", "recap") and u.shift > 3]


def test_without_the_fix_everything_after_the_outliers_is_late():
    units = ep04_like()
    late = shifts(units)
    assert len(late) > 70  # what the user saw: ~83 of ~106 lines deleted


def test_forward_outliers_are_dropped_and_the_rest_lines_up():
    units = ep04_like()
    kept, gone = P.drop_forward_outliers(units)
    assert [u.id for u in gone] == ["u30", "u31"]
    assert len(kept) == len(units) - 2
    assert shifts(kept) == []
    assert [u.id for u in kept[:2]] == ["u1", "u2"]  # the opening hook stays (it flashes forward on purpose)


def test_in_order_lines_and_small_wobbles_are_left_alone():
    ok = [narr(i, 100 + i * 20) for i in range(10)]
    ok[4].match_start = 150 - 5    # a line a little earlier than its neighbour
    ok[6].match_start = ok[5].match_start + 25  # and one a little ahead (<30 s)
    kept, gone = P.drop_forward_outliers(ok)
    assert gone == [] and kept == ok
    few = [narr(1, 500), narr(2, 100), narr(3, 120)]
    assert P.drop_forward_outliers(few) == (few, [])  # too short to judge


def test_lines_on_the_previous_episode_and_hooks_are_not_judged():
    units = [narr(i, 100 + i * 20) for i in range(8)]
    recap = narr(98, 3000)
    recap.source = "prev.mp4"
    recap.role = "recap"
    hook = narr(99, 2900, "hook")
    kept, gone = P.drop_forward_outliers([hook, recap, *units])
    assert gone == [] and len(kept) == 10


def test_a_far_ahead_quote_is_dropped_too():
    units = [narr(i, 100 + i * 20) for i in range(6)] + [quote(1, 2500)] + [narr(10 + i, 300 + i * 20) for i in range(6)]
    kept, gone = P.drop_forward_outliers(units)
    assert [u.id for u in gone] == ["q1"] and len(kept) == 12


def test_short_result_is_explained():
    s = {"target_sec": 480.0}
    text = P._short_warning({"duration_sec": 119.8, "shift_repair": {"dropped": 83}, "out_of_order": [{}], "unmatched": ["a", "b"]}, s)
    assert "2.0 分钟" in text and "目标 8 分钟" in text and "83 句因为落后画面太多被删掉" in text and "1 句顺序错乱" in text
    assert P._short_warning({"duration_sec": 420.0}, s) == ""
    assert P._short_warning({"duration_sec": 100.0}, {"target_sec": 0}) == ""
