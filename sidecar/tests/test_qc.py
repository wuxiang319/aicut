"""Offline tests for the quality check (ffmpeg log parsing and the issue rules)."""

from aicut_agent import qc

LOG = """
[Parsed_ebur128_0 @ 0x1] t: 0.4      TARGET:-23 LUFS    M: -30.2 S:-120.7     I: -30.2 LUFS       LRA:   0.0 LU  FTPK: -10.1 dBFS  TPK: -10.1 dBFS
[Parsed_ebur128_0 @ 0x1] t: 0.5      TARGET:-23 LUFS    M: -16.0 S:-120.7     I: -20.0 LUFS       LRA:   0.0 LU  FTPK: -2.0 dBFS  TPK: -2.0 dBFS
[Parsed_ebur128_0 @ 0x1] t: 0.6      TARGET:-23 LUFS    M: -15.0 S:-120.7     I: -20.0 LUFS
[Parsed_ebur128_0 @ 0x1] t: 1.6      TARGET:-23 LUFS    M: -14.0 S:-120.7     I: -20.0 LUFS
[Parsed_ebur128_0 @ 0x1] t: 1.7      TARGET:-23 LUFS    M: -inf S:-120.7     I: -20.0 LUFS
[Parsed_ebur128_0 @ 0x1] t: 2.0      TARGET:-23 LUFS    M: -26.0 S:-120.7     I: -20.0 LUFS
[silencedetect @ 0x2] silence_start: 5.2
[silencedetect @ 0x2] silence_end: 8.7 | silence_duration: 3.5
[blackdetect @ 0x3] black_start:0 black_end:0.8 black_duration:0.8
[blackdetect @ 0x3] black_start:10.2 black_end:11.4 black_duration:1.2
[freezedetect @ 0x4] lavfi.freezedetect.freeze_start: 12.0
[freezedetect @ 0x4] lavfi.freezedetect.freeze_end: 24.5
[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         -24.3 LUFS
    Threshold: -34.4 LUFS

  Loudness range:
    LRA:         6.1 LU
    Threshold: -44.4 LUFS
    LRA low:   -28.0 LUFS
    LRA high:  -21.9 LUFS

  True peak:
    Peak:        0.4 dBFS
"""


def test_parse_log():
    s = qc.parse_ffmpeg_log(LOG)
    assert s["integrated"] == -24.3 and s["lra"] == 6.1 and s["true_peak"] == 0.4
    assert s["silence"] == [(5.2, 8.7)]
    assert s["black"] == [(0.0, 0.8), (10.2, 11.4)]
    assert s["freeze"] == [(12.0, 24.5)]
    assert (0.5, -16.0) in s["momentary"] and all(m > -100 for _, m in s["momentary"])


def test_assess():
    s = qc.parse_ffmpeg_log(LOG)
    issues = qc.assess(s, 30.0, -14.0)
    text = " ".join(x["what"] for x in issues)
    assert "低 10.3 dB" in text
    assert "已经削波" in text
    jumps = [x for x in issues if "突然变响" in x["what"]]
    # -16 at 0.5 s is only 8.3 LU above the programme (-24.3); -15 and -14 are over the 9 LU line
    assert jumps and jumps[0]["start"] == 0.6 and jumps[0]["end"] == 1.6
    silence = [x for x in issues if "没有声音" in x["what"]][0]
    assert silence["level"] == "warn" and silence["start"] == 5.2
    blacks = [x for x in issues if "黑屏" in x["what"]]
    assert [b["level"] for b in blacks] == ["info", "warn"]  # the opening fade is fine
    assert any("静止画面" in x["what"] for x in issues)


def test_quiet_programme_and_no_audio():
    assert qc.loudness_jumps([(0.1, -10.0)], None) == []
    issues = qc.assess({"integrated": None, "true_peak": None}, 10.0, -14.0)
    assert issues[0]["level"] == "error"
