"""主题解说 (theme-style film commentary): the parts that need neither a model nor ffmpeg - theme and script text,
time lines (present / past / imagined) and the order the beats are told in, line hygiene, picture windows, and the picture
copies (HDR, black bars, full screen)."""

import pytest

from aicut_agent.commentary import sdrproxy as S
from aicut_agent.commentary import theme as T
from aicut_agent.commentary import themeplan as TP


# ---------------------------------------------------------------------------------------------- event ids

def test_event_id_lists():
    assert TP.expand_ids("E001-E005, E009 E011 e013~e014") == ["E001", "E002", "E003", "E004", "E005", "E009", "E011", "E013", "E014"]
    assert TP.compress_ids(["E001", "E002", "E003", "E009", "E011", "E012"]) == "E001-E003,E009,E011-E012"
    assert TP.expand_ids("") == []
    assert TP.expand_ids("E5") == ["E005"]


# ---------------------------------------------------------------------------------------------- theme text

THEME = {"title": "标题", "thesis": "主旨句", "angle": "角度", "reveal": {"event": "E021", "why": "因为"},
         "cold_open": {"event": "E015", "why": "抓人"}, "keep": ["E001", "E002", "E003", "E021"], "drop": ["E010"],
         "drop_note": "支线", "ending": "落点", "mood": ["温情", "忧伤"], "structure": "film", "eras": {"past": [], "imagined": []}}


def test_theme_text_round_trip_single_time_line():
    text = TP.themes_to_text([THEME, THEME])
    assert text.count("主题 ") == 2
    assert "结构：" not in text and "时间线：" not in text  # one time line: nothing to show
    back = TP.theme_from_text(text)
    assert back == THEME


def test_theme_text_round_trip_with_time_lines():
    t = dict(THEME, structure="frame", eras={"past": ["E004", "E005", "E006", "E031"], "imagined": ["E040", "E041"]})
    text = TP.theme_to_text(t, 1)
    assert "结构：现在-过去-现在" in text
    assert "时间线：过去 E004-E006,E031；想象 E040-E041" in text
    back = TP.theme_from_text(text)
    assert back["structure"] == "frame"
    assert back["eras"] == {"past": ["E004", "E005", "E006", "E031"], "imagined": ["E040", "E041"]}


def test_theme_text_user_edit_and_multiline_value():
    text = ("主题 2：改过的\n主旨：第一行\n  接着写\n冷开场：E007｜原因\n保留：E001-E003\n结构：过去在前\n时间线：想象 E010\n"
            "主题 3：下一个\n主旨：不会读到")
    t = TP.theme_from_text(text)
    assert t["thesis"] == "第一行 接着写"
    assert t["structure"] == "story"
    assert t["eras"] == {"past": [], "imagined": ["E010"]}
    assert t["cold_open"]["event"] == "E007"


def test_theme_text_needs_a_thesis():
    with pytest.raises(ValueError):
        TP.theme_from_text("标题：只有标题")


def test_clean_theme_drops_unknown_events_and_bad_structure():
    ids = {"E001", "E002", "E003", "E004"}
    t = TP.clean_theme({"thesis": "x", "reveal": "E003 因为", "cold_open": {"id": "E099"}, "keep": ["E001", "E009"],
                        "drop": ["E001", "E002"], "structure": "随便", "eras": {"past": ["E002", "E077"]}}, ids)
    assert t["reveal"]["event"] == "E003"
    assert t["cold_open"]["event"] == ""
    assert t["keep"] == ["E001", "E003"]  # the reveal is always part of the main line
    assert t["drop"] == ["E002"]
    assert t["structure"] == "film"
    assert t["eras"] == {"past": ["E002"], "imagined": []}


# ---------------------------------------------------------------------------------------------- time lines

def test_parse_structure_words():
    assert TP.parse_structure("过去在前") == "story"
    assert TP.parse_structure("现在-过去-现在") == "frame"
    assert TP.parse_structure("FRAME") == "frame"
    assert TP.parse_structure("原片顺序（默认）") == "film"
    assert TP.parse_structure(None) == "film"


def test_parse_eras_from_text_and_dict():
    assert TP.parse_eras("过去 E004-E006；想象：E010 E012") == {"past": ["E004", "E005", "E006"], "imagined": ["E010", "E012"]}
    assert TP.parse_eras({"past": ["E001-E002"], "imagined": "E005"}) == {"past": ["E001", "E002"], "imagined": ["E005"]}
    assert TP.parse_eras("现在 E001；乱写 E002") == {"past": [], "imagined": []}
    assert TP.parse_eras("") == {"past": [], "imagined": []}


def ids(n):
    return [f"E{k:03d}" for k in range(1, n + 1)]


def test_era_map_and_runs():
    emap = TP.era_map({"past": ["E003", "E004"], "imagined": ["E006"]}, ids(7))
    assert [emap[i] for i in ids(7)] == ["present", "present", "past", "past", "present", "imagined", "present"]
    runs = TP.split_by_era(ids(7), emap)
    assert [(era, evs) for era, evs in runs] == [("present", ["E001", "E002"]), ("past", ["E003", "E004"]),
                                                 ("present", ["E005"]), ("imagined", ["E006"]), ("present", ["E007"])]


def test_mixed_eras_threshold():
    one = {i: "present" for i in ids(30)}
    assert not TP.mixed_eras(one)
    assert not TP.mixed_eras({**one, "E003": "past", "E004": "past"})  # 2 of 30: noise
    assert TP.mixed_eras({**one, **{f"E{k:03d}": "past" for k in range(10, 16)}})
    assert not TP.mixed_eras({})


def beat(i, era, first, role="story"):
    return {"id": f"B{i}", "era": era, "events": [f"E{first:03d}"], "role": role}


def film_with_flashbacks():
    """present, present, past, past, present, past, present (by the film's own clock)."""
    return [beat(1, "present", 1), beat(2, "present", 2), beat(3, "past", 10), beat(4, "past", 11), beat(5, "present", 20),
            beat(6, "past", 30), beat(7, "present", 40)]


def order(structure, beats=None):
    start = {f"E{k:03d}": float(k) for k in range(1, 100)}
    out = TP.order_beats(beats or film_with_flashbacks(), structure, start.get)
    return [b["id"] for b in out]


def test_order_beats_film_keeps_the_films_own_order():
    shuffled = list(reversed(film_with_flashbacks()))
    assert order("film", shuffled) == ["B1", "B2", "B3", "B4", "B5", "B6", "B7"]


def test_order_beats_story_tells_the_past_first():
    assert order("story") == ["B3", "B4", "B6", "B1", "B2", "B5", "B7"]


def test_order_beats_frame_is_present_past_present():
    # the present's opening, then everything past, then the rest of the present
    assert order("frame") == ["B1", "B2", "B3", "B4", "B6", "B5", "B7"]


def test_order_beats_imagined_counts_as_told_not_as_present():
    beats = [beat(1, "present", 1), beat(2, "imagined", 5), beat(3, "present", 9)]
    assert order("story", beats) == ["B2", "B1", "B3"]


def test_order_beats_without_two_time_lines_is_film_order():
    only_present = [beat(2, "present", 5), beat(1, "present", 1)]
    assert order("frame", only_present) == ["B1", "B2"]
    only_past = [beat(2, "past", 5), beat(1, "past", 1)]
    assert order("story", only_past) == ["B1", "B2"]


def test_order_beats_frame_with_no_opening_present_falls_back_to_past_first():
    beats = [beat(1, "past", 1), beat(2, "present", 5), beat(3, "past", 9), beat(4, "present", 12)]
    assert order("frame", beats) == ["B1", "B3", "B2", "B4"]


def test_era_transition_notes():
    assert TP.era_transition(None, "past") == ""
    assert TP.era_transition("past", "past") == ""
    assert "bridge" in TP.era_transition("past", "present") and "回到现在" in TP.era_transition("past", "present")
    assert "拨回过去" in TP.era_transition("present", "past")
    assert "讲出来的故事" in TP.era_transition("present", "imagined")
    assert "讲出来的故事" in TP.era_transition("past", "imagined")
    assert "往事" in TP.era_transition("imagined", "past")


# ---------------------------------------------------------------------------------------------- beats of the film

def rows_for(n, span=60.0, eras=None):
    emap = TP.era_map(eras, ids(n))
    return [{"id": i, "start": 100.0 * k, "end": 100.0 * k + 30, "span": span, "importance": 2, "time": "00:00",
             "end_time": "00:30", "event": "x", "era": emap[i]} for k, i in enumerate(ids(n), 1)]


def beat_dict(i, role, events, lines=12):
    return {"id": i, "role": role, "title": "t", "events": events, "lines": lines, "purpose": "", "mood": ""}


def test_fix_beats_cuts_a_beat_at_a_change_of_time_line_and_orders_by_structure():
    rows = rows_for(12, eras={"past": ["E004", "E005", "E006", "E007"]})
    theme = {"keep": [], "reveal": {"event": "E011"}, "cold_open": {"event": "E009"}, "structure": "frame"}
    beats = [beat_dict("B1", "cold_open", ["E009"], 5),
             beat_dict("B2", "story", ["E001", "E002", "E003", "E004", "E005", "E006", "E007", "E008"], 40),
             beat_dict("B3", "turn", ["E010", "E011"], 12),
             beat_dict("B4", "essay", [], 6)]
    out = T._fix_beats(beats, rows, theme, 60)
    assert [b["role"] for b in out][0] == "cold_open" and out[-1]["role"] == "essay"
    story = out[1:-1]
    # present opening, the past, the rest of the present
    assert [(b["era"], b["events"]) for b in story] == [
        ("present", ["E001", "E002", "E003"]), ("past", ["E004", "E005", "E006", "E007"]),
        ("present", ["E008"]), ("present", ["E010", "E011"])]
    assert len({b["id"] for b in out}) == len(out)
    assert next(b for b in story if "E011" in b["events"])["role"] == "turn"


def test_fix_beats_story_structure_puts_the_past_before_the_present():
    rows = rows_for(8, eras={"past": ["E005", "E006"]})
    theme = {"keep": [], "reveal": {"event": "E008"}, "cold_open": {"event": "E007"}, "structure": "story"}
    beats = [beat_dict("B1", "story", ["E001", "E002"]), beat_dict("B2", "story", ["E005", "E006"]),
             beat_dict("B3", "story", ["E007", "E008"])]
    out = T._fix_beats(beats, rows, theme, 40)
    assert [b["events"] for b in out if b["role"] == "story"] == [["E005", "E006"], ["E001", "E002"], ["E007", "E008"]]


def test_fix_beats_film_structure_is_the_films_order_and_marks_the_era():
    rows = rows_for(6, eras={"past": ["E002", "E003"]})
    theme = {"keep": [], "reveal": {"event": "E006"}, "cold_open": {"event": "E005"}, "structure": "film"}
    beats = [beat_dict("B2", "story", ["E004", "E006"]), beat_dict("B1", "story", ["E001", "E002", "E003"])]
    out = T._fix_beats(beats, rows, theme, 30)
    story = [b for b in out if b["role"] not in ("cold_open", "essay")]
    assert [(b["era"], b["events"]) for b in story] == [("present", ["E001"]), ("past", ["E002", "E003"]), ("present", ["E004", "E006"])]


def test_fix_beats_gives_main_line_events_to_the_beat_they_fall_into_and_caps_lines_by_footage():
    rows = rows_for(6, span=20.0)  # 20 s of film per event: a beat of 2 events carries 10 lines at most
    theme = {"keep": ["E003"], "reveal": {"event": "E006"}, "cold_open": {"event": "E005"}, "structure": "film"}
    beats = [beat_dict("B1", "story", ["E001", "E002"], 30), beat_dict("B2", "story", ["E004"], 30)]
    out = T._fix_beats(beats, rows, theme, 60)
    story = [b for b in out if b["role"] not in ("cold_open", "essay")]
    assert "E003" in story[0]["events"] and "E003" not in story[1]["events"]
    assert all(b["lines"] <= b["cap"] for b in story)
    assert story[0]["cap"] == int(60 / T.LINE_SECONDS)


def test_fix_beats_adds_missing_cold_open_and_essay():
    rows = rows_for(4)
    theme = {"keep": [], "reveal": {"event": "E004"}, "cold_open": {"event": "E003"}}
    out = T._fix_beats([beat_dict("B1", "story", ["E001", "E002"])], rows, theme, 30)
    assert [b["role"] for b in out] == ["cold_open", "story", "essay"]
    assert out[0]["events"] == ["E003"]


def test_ensure_refs_names_a_reveal_and_a_cold_open():
    rows = [dict(r, importance=3 if k in (3, 6, 8) else 1) for k, r in enumerate(rows_for(10), 1)]
    t = T._ensure_refs({"keep": ["E003", "E008"], "reveal": {"event": ""}, "cold_open": {"event": ""}}, rows)
    assert t["reveal"]["event"] == "E008"  # the last must-tell event of the main line before the closing stretch
    assert t["cold_open"]["event"] == "E006"  # the first must-tell event of the second half
    assert "E008" in t["keep"]


def test_event_rows_span_runs_to_the_next_event_and_the_last_to_the_end_of_the_story():
    ledger = [{"id": "E001", "start": 10.0, "end": 40.0, "text": "a", "importance": 2},
              {"id": "E002", "start": 70.0, "end": 100.0, "text": "b", "importance": 3}]
    rows = T._event_rows(ledger, 200.0)
    assert [r["span"] for r in rows] == [60.0, 130.0]


# ---------------------------------------------------------------------------------------------- script text

def test_script_text_round_trip():
    lines = [{"id": "L001", "beat": "B1", "at": 899.0, "type": "fact", "events": ["E015"], "text": "解说一"},
             {"id": "L002", "beat": "B2", "at": 65.0, "type": "quote", "events": [], "text": "“你好”"},
             {"id": "L003", "beat": "B2", "at": 4000.0, "type": "essay", "events": ["E001", "E002"], "text": "我想"}]
    text = TP.script_to_text(lines, THEME, [{"id": "B1", "title": "冷开场"}, {"id": "B2", "title": "开端"}], 120)
    back = TP.script_from_text(text)
    assert [(b["id"], b["beat"], b["at"], b["type"], b["events"], b["text"]) for b in back] == [
        ("L001", "B1", 899.0, "fact", ["E015"], "解说一"), ("L002", "B2", 65.0, "quote", [], "“你好”"),
        ("L003", "B2", 4000.0, "essay", ["E001", "E002"], "我想")]


def test_script_text_new_lines_get_ids_and_garbage_is_ignored():
    back = TP.script_from_text("# 注释\n+ | B1 | 1:30 | view | | 新加的一句\n随便什么\nL005 | B1 | 02:00 | fact | E001 | 原来的")
    assert [b["text"] for b in back] == ["新加的一句", "原来的"]
    assert back[0]["id"].startswith("L9") and back[0]["at"] == 90.0
    with pytest.raises(ValueError):
        TP.script_from_text("没有任何一句")


# ---------------------------------------------------------------------------------------------- clean narration

def test_similarity_and_repeats():
    assert TP.similarity("丈夫为何哭求绝症妻子活下去", "龙马痛苦哭喊绝不愿等她死去") < 0.3
    assert TP.similarity("结婚生子只为逃避不安", "人们或是结婚生子或许只为了逃避无尽的不安") > 0.5
    lines = [{"id": "a", "text": "亨特把整个家的重担都推给了女儿", "type": "fact"},
             {"id": "b", "text": "亨特把整个家的重担全推给了女儿", "type": "fact"},
             {"id": "c", "text": "窗外的雪下了一整夜", "type": "fact"},
             {"id": "d", "text": "亨特把整个家的重担都推给了女儿", "type": "essay"}]
    kept, gone = TP.drop_repeats(lines)
    assert gone == ["b"] and [k["id"] for k in kept] == ["a", "c", "d"]  # the closing words may repeat the story


def test_a_quote_is_not_quoted_twice():
    lines = [{"id": "a", "text": "“我快要窒息了。”", "type": "quote"}, {"id": "b", "text": "别的话", "type": "fact"},
             {"id": "c", "text": "“我快要窒息了。”", "type": "quote"}]
    kept, gone = TP.drop_repeated_quotes(lines)
    assert gone == ["c"] and [k["id"] for k in kept] == ["a", "b"]


def test_banned_words_sign_offs_and_axioms():
    assert TP.banned_in("他毫不犹豫地彻底放弃了") == ["彻底", "毫不犹豫", "毫不"]
    assert TP.banned_in("她轻轻点了点头") == []
    assert TP.sign_off_in("感谢大家观看，点赞关注") == ["感谢", "点赞", "关注", "观看"]
    assert TP.is_axiom("爱不是独自撑伞，而是风雨同行")
    assert TP.is_axiom("真正的陪伴从来不是形影不离而是在场")
    assert not TP.is_axiom("他今天没有回家")


def test_opening_streaks():
    lines = [{"id": str(i), "text": t, "type": "fact"} for i, t in enumerate(["他走了", "他停了", "他回头", "雪落下来", "她笑了"])]
    assert TP.opening_streaks(lines) == ["2"]


def test_trim_to_budget_keeps_the_main_line():
    lines = [{"id": "o", "text": "x" * 20, "type": "fact", "role": "hook", "events": ["E1"]},
             {"id": "f1", "text": "x" * 20, "type": "fact", "events": ["E2"]},       # trivial event
             {"id": "f2", "text": "x" * 20, "type": "fact", "events": ["E3"]},       # must-tell
             {"id": "v1", "text": "x" * 20, "type": "view", "events": ["E3"]},
             {"id": "q", "text": "x" * 20, "type": "quote", "events": ["E3"]},
             {"id": "e", "text": "x" * 20, "type": "essay", "role": "outro", "events": []}]
    importance = {"E1": 3, "E2": 1, "E3": 3}
    est = lambda ln: 5.0  # noqa: E731
    assert TP.trim_to_budget(lines, importance, est, 100.0) == []
    gone = TP.trim_to_budget(lines, importance, est, 20.0)
    assert gone == ["f1", "v1"]  # trivial facts go first, then comments; the opening, quote, closing words and must-tell facts stay


# ---------------------------------------------------------------------------------------------- picture windows

def test_find_free_avoids_shown_footage_and_cuts():
    used = TP.Used()
    used.add(5.0, 9.0)
    t = TP.find_free(6.0, 4.0, used, 0.0, 60.0, [])
    assert used.overlap(t, t + 4.0) <= 0.3 * 4.0 and t >= 6.0  # forward first
    assert TP.find_free(30.0, 4.0, used, 0.0, 60.0, []) == 30.0  # nothing shown there: stays
    assert TP.find_free(100.0, 4.0, used, 0.0, 60.0, []) == 56.0  # clamped to the film
    cuts = [30.1]
    t = TP.find_free(30.0, 4.0, used, 0.0, 60.0, cuts)
    assert not TP.has_flash(cuts, t, t + 4.0) if hasattr(TP, "has_flash") else abs(t - 30.1) < 0.7


def test_split_pieces_cuts_where_the_film_cuts():
    cuts = [10.0, 12.5, 15.0, 20.0]
    assert TP.split_pieces(9.0, 3.0, cuts, 0.0, 60.0) == [(9.0, 3.0)]              # short: one shot
    assert TP.split_pieces(30.0, 6.0, cuts, 0.0, 60.0) == [(30.0, 6.0)]            # a long take: stays one shot
    assert TP.split_pieces(9.0, 6.0, [], 0.0, 60.0) == [(9.0, 6.0)]                # no cuts known
    pieces = TP.split_pieces(9.0, 6.0, cuts, 0.0, 60.0)
    assert pieces == [(9.0, 3.0), (12.5, 3.0)]
    assert sum(d for _s, d in pieces) == pytest.approx(6.0)
    # never past the end of the film
    assert TP.split_pieces(9.0, 6.0, cuts, 0.0, 14.0) == [(9.0, 6.0)]


def test_piece_frames_add_up():
    pieces = [(9.0, 2.04), (12.5, 2.04), (20.0, 2.04)]
    frames = TP.piece_frames(pieces, 24.0, 147)
    assert sum(frames) == 147 and all(f >= 1 for f in frames)
    assert TP.piece_frames([(1.0, 0.01)], 24.0) == [1]


def test_assign_acts_spreads_beats_evenly():
    beats = [{"id": f"B{i}"} for i in range(8)]
    acts = TP.assign_acts(beats, {b["id"]: 5 for b in beats})
    assert [acts[f"B{i}"] for i in range(8)] == [1, 1, 2, 2, 3, 3, 4, 4]


def test_assign_windows_never_show_the_same_footage_twice():
    lines = [T.Line(id=f"L{i}", text="x", at=100.0, audio_dur=3.5) for i in range(6)]
    T._assign_windows(lines, [], 0.0, 1000.0, True)
    spans = sorted((a, a + d) for ln in lines for a, d in ln.pieces)
    for (a0, b0), (a1, _b1) in zip(spans, spans[1:]):
        assert a1 >= b0 - 0.31 * 3.62  # at most the tolerated overlap
    assert all(ln.src_out - ln.src_in == pytest.approx(ln.audio_dur + T.GAP) for ln in lines)
    assert lines[0].src_in == 100.0  # the first line gets what it asked for


def test_assign_windows_stay_inside_the_story():
    lines = [T.Line(id="L1", text="x", at=995.0, audio_dur=6.0), T.Line(id="L2", text="x", at=-5.0, audio_dur=6.0)]
    T._assign_windows(lines, [], 10.0, 1000.0, False)
    assert lines[0].src_out <= 999.5 + 1e-6
    assert lines[1].src_in >= 10.0


# ---------------------------------------------------------------------------------------------- picture copies

def test_hdr_kind():
    assert S.hdr_kind("smpte2084") == "pq"
    assert S.hdr_kind("arib-std-b67") == "hlg"
    assert S.hdr_kind("bt709") == "" and S.hdr_kind("") == ""


def test_parse_cropdetect_and_union_of_dark_frames():
    err = "x crop=3840:1604:0:278\n crop=3672:1604:0:278\n"
    assert S.parse_cropdetect(err) == (3672, 1604, 0, 278)
    assert S.parse_cropdetect("nothing") is None
    boxes = [(3672, 1604, 0, 278), (2634, 1492, 1206, 278), (3840, 1604, 0, 278)]
    assert S.union_boxes(boxes, 3840, 2160) == (0, 278, 3840, 1604)  # a dark frame cannot make the picture smaller
    assert S.union_boxes([], 3840, 2160) is None


def test_plan_crop_full_screen_of_a_letterboxed_film():
    # 2.4:1 picture inside a 16:9 frame: bars cut, then the sides to 16:9 around the centre
    crop, fit = S.plan_crop((3840, 2160), (0, 280, 3840, 1600), 16 / 9, True)
    assert not fit and crop[1] == 280 and crop[3] == 1600
    assert abs(crop[2] / crop[3] - 16 / 9) < 0.01
    assert abs(crop[0] - (3840 - crop[2]) / 2) <= 2  # centred (even numbers only)
    assert all(v % 2 == 0 for v in crop)


def test_plan_crop_keeps_the_picture_when_asked_not_to_fill():
    crop, fit = S.plan_crop((3840, 2160), (0, 280, 3840, 1600), 16 / 9, False)
    assert crop == (0, 280, 3840, 1600) and fit  # bars gone, picture whole, black bars left and right
    assert S.plan_crop((1920, 1080), None, 16 / 9, True) == (None, False)  # a plain 16:9 picture needs nothing


def test_plan_crop_does_not_cut_an_old_4_3_film_to_a_strip():
    crop, fit = S.plan_crop((1440, 1080), (0, 0, 1440, 1080), 16 / 9, True)
    assert fit and crop == (0, 0, 1440, 1080)  # 25% of the height would go: black bars left and right instead
    crop, fit = S.plan_crop((1620, 1080), (0, 0, 1620, 1080), 16 / 9, True)  # 3:2 loses 16%: filled
    assert not fit and crop[3] == 910 and crop[2] == 1620


def test_plan_crop_stays_above_burned_in_subtitles():
    crop, fit = S.plan_crop((1920, 1080), (0, 0, 1920, 1080), 16 / 9, True, bottom_limit=900)
    assert not fit and crop[3] <= 900 and crop[1] == 0
    assert abs(crop[2] / crop[3] - 16 / 9) < 0.02


def test_build_filter_hdr_goes_through_the_lattice_on_16_bit_rgb():
    spec = S.ProxySpec("film.mkv", "pq", 1920, 1080, 24.0, (498, 280, 2844, 1600), False)
    graph, needs_clut = S.build_filter(spec)
    assert needs_clut
    assert graph.startswith("[0:v]crop=2844:1600:498:280,scale=1920:1080")
    assert "in_color_matrix=bt2020" in graph and "rgb48le" in graph and "haldclut" in graph and "out_color_matrix=bt709" in graph
    assert "gbrp" not in graph  # haldclut mixes up the colours on planar RGB


def test_build_filter_plain_and_fitted():
    graph, needs_clut = S.build_filter(S.ProxySpec("a.mp4", "", 1920, 1080, 25.0))
    assert not needs_clut and "haldclut" not in graph and graph.endswith("format=yuv420p[v]")
    fit_graph, _ = S.build_filter(S.ProxySpec("a.mp4", "", 1920, 1080, 25.0, None, True))
    assert "force_original_aspect_ratio=decrease" in fit_graph and "pad=1920:1080" in fit_graph


def test_proxy_names_differ_by_window_and_crop(tmp_path):
    f = tmp_path / "a.mkv"
    f.write_bytes(b"x")
    a = S.ProxySpec(str(f), "pq", 1920, 1080, 24.0)
    b = S.ProxySpec(str(f), "pq", 1920, 1080, 24.0, (0, 280, 3840, 1600))
    names = {S.proxy_name(a, 10.0, 96), S.proxy_name(a, 10.0, 97), S.proxy_name(a, 11.0, 96), S.proxy_name(b, 10.0, 96)}
    assert len(names) == 4
    assert S.proxy_name(a, 10.0, 96) == S.proxy_name(a, 10.0, 96)


# ---------------------------------------------------------------------------------------------- the time lines in the pipeline

import asyncio  # noqa: E402


class Ctx:
    def progress(self, *_a, **_k):
        pass


class TaggingWriter:
    def __init__(self, got):
        self.got = got
        self.calls = 0

    async def tag_eras(self, rows):
        self.calls += 1
        return self.got


def prep_stub(tmp_path):
    return T.Prep(tr={}, segments=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  speech=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  scenes=[], cuts=[], cutoff=5000.0, band=None, visuals=[], vis_by={},
                  ledger=[], key={"path": "film.mkv", "size": 1, "mtime": 1})


def test_eras_are_asked_once_cached_and_dropped_for_a_film_with_one_time_line(tmp_path):
    rows = rows_for(20)
    prep = prep_stub(tmp_path)
    report = {}
    w = TaggingWriter({"past": ["E004", "E005", "E006", "E007"], "imagined": ["E012", "E099"]})
    eras = asyncio.run(T._eras(Ctx(), prep, rows, w, tmp_path, report))
    assert eras == {"past": ["E004", "E005", "E006", "E007"], "imagined": ["E012"]}  # unknown ids are dropped
    assert report["eras"] == {"past": 4, "imagined": 1}
    asyncio.run(T._eras(Ctx(), prep, rows, w, tmp_path, report))
    assert w.calls == 1  # the second run reads the cache
    # two events of thirty: that is noise, not a second time line
    quiet = asyncio.run(T._eras(Ctx(), prep, rows_for(30), TaggingWriter({"past": ["E003", "E004"]}), tmp_path / "other", {}))
    assert quiet == {"past": [], "imagined": []}


def test_eras_fall_back_to_one_time_line_when_the_model_fails(tmp_path):
    class Broken:
        async def tag_eras(self, rows):
            raise RuntimeError("接口出错")
    report = {}
    eras = asyncio.run(T._eras(Ctx(), prep_stub(tmp_path), rows_for(10), Broken(), tmp_path, report))
    assert eras == {"past": [], "imagined": []} and "接口出错" in report["eras_error"]


def test_set_eras_marks_the_rows():
    rows = rows_for(5)
    emap = T._set_eras(rows, {"past": ["E002"], "imagined": ["E004"]})
    assert [r["era"] for r in rows] == ["present", "past", "present", "imagined", "present"]
    assert emap["E002"] == "past"
    T._set_eras(rows, None)
    assert {r["era"] for r in rows} == {"present"}


class ScriptedWriter:
    """Plans the beats it is given and records how every beat was asked for."""

    def __init__(self, beats):
        self.beats = beats
        self.asked = []

    async def plan_beats(self, *_a, **_k):
        return [dict(b) for b in self.beats]

    async def write_beat(self, theme, beat, evs, around, material, cast, prev_tail, humor, quotes, first_story=False, **kw):
        self.asked.append({"id": beat["id"], "era": kw.get("era"), "transition": kw.get("transition"), "first_story": first_story,
                           "already": kw.get("already")})
        return [{"text": f"{beat['id']}的第{k}句", "type": "fact", "events": [e["id"] for e in evs][:1], "at": f"{k}:00"}
                for k in range(1, 3)]


def test_beats_are_written_in_the_order_of_the_structure_and_the_narrator_changes_time_line(tmp_path):
    rows = rows_for(12, eras={"past": ["E004", "E005", "E006", "E007"]})
    theme = {"keep": [], "reveal": {"event": "E011"}, "cold_open": {"event": "E009"}, "structure": "frame", "thesis": "t",
             "angle": "a", "eras": {"past": ["E004", "E005", "E006", "E007"], "imagined": []}}
    w = ScriptedWriter([beat_dict("B1", "cold_open", ["E009"], 2),
                        beat_dict("B2", "story", ["E001", "E002", "E003", "E004", "E005", "E006", "E007", "E008"], 8),
                        beat_dict("B3", "turn", ["E010", "E011"], 4), beat_dict("B4", "essay", [], 2)])
    s = {"rate": 22.0, "target_sec": 600.0, "hook_note": "", "extra": "", "humor": "light", "quotes": True,
         "ending_note": "", "start_sec": 0.0}
    report = {}
    beats, lines = asyncio.run(T._write_lines(Ctx(), None, s, prep_stub(tmp_path), rows, {"characters": []}, theme, w, report))
    assert [b["era"] for b in beats if b["role"] not in ("cold_open", "essay")] == ["present", "past", "present", "present"]
    asked = {a["id"]: a for a in w.asked}
    order = [a["id"] for a in w.asked]
    assert order[0] == "B1" and order[-1] == "B4"
    story_ids = order[1:-1]
    assert story_ids == ["B2a", "B2b", "B2c", "B3"]
    # the first story beat has the 'back to the beginning' bridge, not an era note
    assert asked["B2a"]["first_story"] and asked["B2a"]["transition"] == ""
    assert "拨回过去" in asked["B2b"]["transition"]
    assert "回到现在" in asked["B2c"]["transition"]
    assert asked["B3"]["transition"] == ""  # present after present
    assert asked["B2b"]["era"] == "past"
    assert [ln["id"] for ln in lines] == [f"L{k:03d}" for k in range(1, len(lines) + 1)]
    assert {ln["beat"] for ln in lines} == {"B1", "B2a", "B2b", "B2c", "B3", "B4"}
    assert report["beats"][2]["era"] == "past"


def test_a_film_with_one_time_line_is_written_without_any_era_note(tmp_path):
    rows = rows_for(8)
    theme = {"keep": [], "reveal": {"event": "E008"}, "cold_open": {"event": "E005"}, "structure": "film", "thesis": "t",
             "angle": "a", "eras": {"past": [], "imagined": []}}
    w = ScriptedWriter([beat_dict("B1", "cold_open", ["E005"], 2), beat_dict("B2", "story", ["E001", "E002", "E003"], 6),
                        beat_dict("B3", "story", ["E004", "E006", "E008"], 6), beat_dict("B4", "essay", [], 2)])
    s = {"rate": 22.0, "target_sec": 600.0, "hook_note": "", "extra": "", "humor": "light", "quotes": True,
         "ending_note": "", "start_sec": 0.0}
    asyncio.run(T._write_lines(Ctx(), None, s, prep_stub(tmp_path), rows, {"characters": []}, theme, w, {}))
    assert [a["id"] for a in w.asked] == ["B1", "B2", "B3", "B4"]
    assert all(a["transition"] == "" for a in w.asked)
    assert all(a["era"] in ("present", None) or a["id"] in ("B1", "B4") for a in w.asked)
