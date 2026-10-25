"""Offline tests: timeline layout of a commentary, detection of edited subtitle lines and the
cues written for a re-voiced line."""

from aicut_agent.commentary.revoice import changed_lines, cue_range, layout, line_cues, new_cues


def unit(kind, a, b, text=""):
    return {"kind": kind, "src_in": a, "src_out": b, "text": text}


UNITS = [unit("narr", 10.0, 13.0, "第一句。"), unit("quote", 20.0, 22.5, "原声"),
         unit("narr", 30.0, 34.0, "第二句，没改，但是很长要分成两行显示"), unit("narr", 40.0, 42.0, "第三句")]


def test_layout_and_changes():
    lay = layout(UNITS, 25.0)
    # frames are rounded like the pipeline does (22.5 s * 25 = 562.5 -> 562)
    assert [round(s, 2) for _, s, _ in lay] == [0.0, 3.0, 5.48, 9.48]
    narr = [x for x in lay if x[0]["kind"] == "narr"]
    cues = [{"index": 0, "start_sec": 0.0, "text": "第一句"},          # punctuation only: unchanged
            {"index": 1, "start_sec": 3.0, "text": "原声"},            # a quote, not narration
            {"index": 2, "start_sec": 5.48, "text": "第二句 没改"},     # a line split over two cues
            {"index": 3, "start_sec": 7.2, "text": "但是很长要分成两行显示"},
            {"index": 4, "start_sec": 9.48, "text": "第三句改成"},
            {"index": 5, "start_sec": 10.4, "text": "这样"}]
    assert changed_lines(narr, cues) == [(2, "第三句改成这样")]
    # cues outside every narration slot do not belong to a line
    assert changed_lines(narr, [{"index": 0, "start_sec": 4.0, "text": "别的"}]) == []
    assert [c["index"] for c in line_cues(narr[1][1], narr[1][2], cues)] == [2, 3]


def test_join_keeps_spaces_between_words():
    narr = [(unit("narr", 0, 4, "He walks in"), 0.0, 4.0)]
    cues = [{"start_sec": 0.0, "text": "He walks"}, {"start_sec": 1.5, "text": "out"}]
    assert changed_lines(narr, cues) == [(0, "He walks out")]


def test_new_cues_stay_in_the_line_range():
    start, slot, dur = 9.48, 2.0, 1.9
    a, b = cue_range(start, slot)
    cues = new_cues("这是一句比较长的新解说需要分两行来显示才行", start, dur, slot, 12)
    assert len(cues) >= 2
    assert cues[0]["start_sec"] >= a and cues[-1]["end_sec"] <= b
    assert all(x["end_sec"] <= y["start_sec"] for x, y in zip(cues, cues[1:]))
    assert "".join(c["text"] for c in cues).startswith("这是一句")
