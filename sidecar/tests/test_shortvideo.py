"""Offline tests for 一键生成小视频 helpers."""

import pytest

from aicut_agent import shortvideo as sv


def test_cover_rect():
    assert sv.cover_rect(1920, 1080, 1920, 1080) is None
    # landscape footage in a portrait frame: scaled to the height, centred, sides cropped
    assert sv.cover_rect(1920, 1080, 1080, 1920) == "-108%/0%:316%x100%"
    # portrait footage in a landscape frame
    assert sv.cover_rect(1080, 1920, 1920, 1080) == "0%/-108%:100%x316%"


def test_timings_and_read_seconds():
    spans, total = sv.timings([2.0, 3.0])
    assert spans == [(0.6, 2.6), (3.3, 6.3)] and total == 7.5
    assert sv.read_seconds("短") == 2.5 and sv.read_seconds("这是一句有十五个字的比较长的文案句子") > 5


def test_plan_cover_repeats_and_alternates():
    clips = sv.plan_cover([("a.mp4", 5.0), ("b.mp4", 4.0)], 12.0)
    assert [(c["path"], c["out_sec"], c["position_sec"]) for c in clips] == [
        ("a.mp4", 5.0, 0.0), ("b.mp4", 4.0, 5.0), ("a.mp4", 3.0, 9.0)]
    with pytest.raises(ValueError):
        sv.plan_cover([("a.mp4", 0.0)], 5)


def test_user_lines():
    assert sv.user_lines("第一句。第二句！\n\n  第三句  \n") == ["第一句。", "第二句！", "第三句"]
