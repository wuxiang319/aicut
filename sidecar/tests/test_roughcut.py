"""Offline tests for 智能粗剪: silence parsing and cuts, retakes, script matching, fillers."""

import pytest

from aicut_agent import roughcut as rc

LOG = """
[silencedetect @ 0x1] silence_start: 0
[silencedetect @ 0x1] silence_end: 1.2 | silence_duration: 1.2
[silencedetect @ 0x1] silence_start: 5.0
[silencedetect @ 0x1] silence_end: 5.4 | silence_duration: 0.4
[silencedetect @ 0x1] silence_start: 8.0
[silencedetect @ 0x1] silence_end: 10.0 | silence_duration: 2
[silencedetect @ 0x1] silence_start: 19.1
"""


def seg(start, end, text, words=None):
    s = {"start": start, "end": end, "text": text}
    if words:
        s["words"] = [{"w": w, "s": a, "e": b} for w, a, b in words]
    return s


def test_silence_cuts():
    sil, open_start = rc.parse_silences(LOG)
    assert sil == [(0.0, 1.2), (5.0, 5.4), (8.0, 10.0)] and open_start == 19.1
    cuts = rc.silence_cuts(sil, 20.0, min_silence=0.6, pad=0.1, open_start=open_start)
    # head silence goes to 0, the 0.4 s pause stays, the tail runs to the end
    assert cuts == [(0.0, 1.1), (8.1, 9.9), (19.2, 20.0)]


def test_merge_and_complement():
    assert rc.merge([(3, 4), (1, 2), (1.9, 2.5)]) == [(1, 2.5), (3, 4)]
    assert rc.merge([(1, 1.1), (2, 3)], min_len=0.25) == [(2, 3)]
    assert rc.complement([(1, 2), (4, 5)], 6) == [(0.0, 1), (2, 4), (5, 6)]


def test_retakes_keep_last_take_and_drop_false_starts():
    segs = [seg(0, 2, "大家好，今天我们来聊聊剪辑"),
            seg(2.5, 4.5, "大家好今天我们来聊一聊剪辑"),   # retake of 0
            seg(5, 5.8, "首先"),                            # false start of 3
            seg(6, 8, "首先要准备好素材"),
            seg(9, 11, "然后打开软件")]
    keep, dropped = rc.drop_retakes(segs)
    assert keep == [1, 3, 4]
    assert [(i, why) for i, _j, why in dropped] == [(0, "重说"), (2, "说了一半")]


def test_match_script_last_take_per_line():
    script = "大家好，今天聊剪辑。第一步准备素材。最后导出视频。"
    segs = [seg(0, 2, "大家好今天聊剪辑"),
            seg(3, 4, "第一步准备"),            # partial take ...
            seg(4.2, 5, "嗯这个不对"),          # not in the script
            seg(6, 8, "第一步准备素材"),        # ... retaken
            seg(9, 11, "最后导出视频")]
    keep, unmatched, missing = rc.match_script(segs, script)
    assert keep == [0, 3, 4] and unmatched == [2] and missing == []
    # Whisper's own punctuation (﹔) and a false start right before the last take
    segs2 = [seg(0, 1, "首先﹔"), seg(1, 3, "首先要准备好素材﹔")]
    assert rc.match_script(segs2, "首先要准备好素材。")[0] == [1]
    assert rc.drop_retakes(segs2)[0] == [1]
    keep, _u, missing = rc.match_script(segs[:2], script)
    assert missing == ["最后导出视频。"]
    with pytest.raises(ValueError):
        rc.match_script(segs, "  ，。 ")


def test_speech_cuts_use_word_times_and_keep_short_gaps():
    segs = [seg(0.0, 3.0, "你好世界", [("你好", 0.5, 1.0), ("世界", 1.1, 1.8)]),
            seg(2.0, 4.0, "再见", [("再见", 2.0, 2.6)]),
            seg(5.0, 7.0, "删掉", [("删掉", 5.2, 6.0)])]
    cuts = rc.speech_cuts(segs, [0, 1], 8.0, pad=0.1)
    # 1.9..2.0 is a short gap (kept); everything after "再见" goes
    assert cuts == [(0.0, 0.4), (2.7, 8.0)]


def test_filler_cuts():
    segs = [seg(0, 3, "嗯我们开始", [("嗯", 0.0, 0.3), ("我们", 0.4, 0.8), ("呃", 0.9, 0.95), ("开始", 1.0, 1.5)])]
    assert rc.filler_cuts(segs) == [(0.0, 0.3)]  # the 0.05 s one is too short to cut
    assert rc.filler_cuts(segs, keep=set()) == []
