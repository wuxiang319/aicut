import array
import wave

import pytest

from aicut_agent import ytdub


def W(w, s, e):
    return {"w": w, "s": s, "e": e}


def test_sentences_from_words_cut_at_full_stop():
    segs = [{"start": 0, "end": 5, "text": "x", "words": [
        W(" The", 0.5, 0.7), W(" hero", 0.7, 1.0), W(" walks", 1.0, 1.4), W(" in.", 1.4, 1.8),
        W(" He", 2.5, 2.7), W(" stops.", 2.7, 3.0),  # too short to end a sentence
        W(" Then", 3.2, 3.4), W(" he", 3.4, 3.5), W(" runs", 3.5, 3.8), W(" away!", 3.8, 4.2)]}]
    out = ytdub.sentences_from_segments(segs)
    assert [o["en_text"] for o in out] == ["The hero walks in.", "He stops. Then he runs away!"]
    assert out[0]["start"] == 0.5 and out[1]["end"] == 4.2


def test_sentences_fall_back_to_segments_without_words():
    out = ytdub.sentences_from_segments([{"start": 1, "end": 3, "text": "Hello there my friend."},
                                         {"start": 4, "end": 6, "text": "Bye now ok then."}], min_words=1)
    assert len(out) == 2 and out[1]["start"] == 4


def test_units_budget_formula():
    anchors = [{"start": 10.0, "end": 13.0, "en_text": "a"}, {"start": 14.0, "end": 20.0, "en_text": "b"}]
    u = ytdub.make_units(anchors, 5.0, video_end=22.0)
    assert u[0]["gap"] == 4.0 and u[0]["budget"] == int((4.0 - 0.2) * 5.0)
    assert u[1]["gap"] == 8.0  # last one: until the video ends (end + 4 s at most)
    close = [{"start": 0, "end": 0.5, "en_text": "x"}, {"start": 1.0, "end": 2.0, "en_text": "y"}]
    assert ytdub.make_units(close, 5.0)[0]["budget"] == 5  # floor for a 1 s slot
    roomy = [{"start": 0, "end": 2.0, "en_text": "x"}, {"start": 2.5, "end": 3.0, "en_text": "y"}]
    assert ytdub.make_units(roomy, 5.0)[0]["budget"] == 11
    ok = [{"start": 0, "end": 2.0, "en_text": "x"}, {"start": 2.4, "end": 3.0, "en_text": "y"}]
    assert ytdub.make_units(ok, 5.0)[0]["budget"] == 10


def test_cps_scales_with_rate():
    assert ytdub.cps_for_rate(22) == pytest.approx(5.0)
    assert ytdub.cps_for_rate(0) < 5.0


def test_intro_slots():
    assert ytdub.intro_slots(6.0) == []
    slots = ytdub.intro_slots(40.0)
    assert 1 <= len(slots) <= 7
    assert slots[0]["start"] == 1.0
    assert slots[-1]["start"] + slots[-1]["gap"] <= 40.0 - 1.5 + 0.01


def test_clean_zh_endings():
    assert ytdub.clean_zh("1. 他冲进了大楼，") == "他冲进了大楼。"
    assert ytdub.clean_zh("“她终于明白了真相”") == "她终于明白了真相。"
    assert ytdub.clean_zh("警察赶到！") == "警察赶到！"
    assert not ytdub.clean_zh("他把枪对准了在").endswith("在。")


def test_wrap2_at_most_two_lines():
    short = "他推开门。"
    assert ytdub.wrap2(short) == short
    long = "雨夜里他独自走进废弃的工厂，手电筒照亮墙上的血迹，一个熟悉的身影突然出现在楼梯尽头。"
    out = ytdub.wrap2(long)
    assert out.count("\n") == 1 and out.replace("\n", "") == long
    assert out.split("\n")[0].endswith("，")


def test_assemble_never_overlaps():
    spans = ytdub.assemble([0.0, 2.0, 2.5, 10.0], [3.0, 1.0, 1.0, 1.0])
    assert spans[0] == (0.0, 3.0)
    assert spans[1][0] == pytest.approx(3.18)  # pushed behind the first line plus a breath
    assert spans[2][0] == pytest.approx(spans[1][1] + 0.18)
    assert spans[3][0] == 10.0  # back on its anchor
    for a, b in zip(spans, spans[1:]):
        assert b[0] >= a[1] + 0.18 - 1e-6


def test_overrunning_finds_the_long_line():
    targets, durs = [0.0, 3.0, 6.0, 9.0], [5.5, 2.0, 2.0, 2.0]
    spans = ytdub.assemble(targets, durs)
    assert ytdub.overrunning(targets, durs, spans) == [0]
    ok = ytdub.assemble(targets, [2.0, 2.0, 2.0, 2.0])
    assert ytdub.overrunning(targets, [2.0] * 4, ok) == []


def test_gate():
    units = [{"start": 0.0, "budget": 10}, {"start": 3.0, "budget": 10}, {"start": 6.0, "budget": 10}]
    lines = ["他走进房间。", "她回头看他，", "两人沉默了很久很久很久很久很久很久很久很久。"]
    spans = [(0.0, 2.0), (3.0, 5.0), (13.0, 15.0)]
    subs = ["他走进房间。", "她回头看他，", "两人\n沉默\n了"]
    r = ytdub.gate(units, lines, spans, subs)
    assert any("句子不完整" in e for e in r["errors"])
    assert any("超过 2 行" in e for e in r["errors"])
    assert any("超过预算" in w for w in r["warnings"])
    assert any("晚 7.0 秒" in w for w in r["warnings"])
    assert r["drift"]["max"] == 7.0
    good = ytdub.gate(units[:2], ["他走进房间。", "她回头看他。"], spans[:2], ["他走进房间。", "她回头看他。"])
    assert good["errors"] == [] and good["warnings"] == []


def test_srt():
    s = ytdub.to_srt([(1.5, 3.25, "第一句。"), (3661.0, 3662.0, "两行\n字幕")])
    assert "1\n00:00:01,500 --> 00:00:03,250\n第一句。\n\n" in s
    assert "2\n01:01:01,000 --> 01:01:02,000\n两行\n字幕\n" in s


def test_audio_filter_keeps_intro_only_before_narration():
    graph, out = ytdub.audio_filter(120.0, 30.0, True, True, 3.0, -8.0)
    assert out == "[aout]"
    assert "[0:a]aresample=48000,atrim=0:30.00" in graph and "afade=t=out:st=29.20" in graph
    assert "amix=inputs=3:duration=first:dropout_transition=0,volume=3[aout]" in graph
    assert graph.count("apad=whole_dur=120.000") == 2  # voice and the intro sound last the whole video
    assert graph.index("[vox]") < graph.index("[orig]")  # the full-length voice comes first
    graph, out = ytdub.audio_filter(120.0, 3.0, True, False, 0.0, 0.0)  # narration starts at once
    assert out == "[vox]" and "[0:a]" not in graph


def test_video_filter_delogo_validation():
    assert "delogo=x=1:y=2:w=3:h=4" in ytdub.video_filter("x=1:y=2:w=3:h=4", 1080)
    assert "scale=-2:1080" in ytdub.video_filter("", 2160)
    with pytest.raises(ytdub.DubError):
        ytdub.video_filter("x=1;rm -rf", 1080)


def test_slug_and_progress():
    assert ytdub.slugify('A/B: "Film" (2026)?') == "A_B_Film_(2026)"
    assert ytdub.slugify("   ", "abc") == "abc"
    assert ytdub.ytdlp_percent("[download]  45.3% of 120.00MiB at 3.2MiB/s") == 45.3
    assert ytdub.ytdlp_percent("[Merger] Merging formats") is None


def test_write_master_places_lines(tmp_path):
    def tone(path, n, v):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(array.array("h", [v] * n).tobytes())

    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    tone(a, 2400, 1000)
    tone(b, 2400, 2000)
    out = tmp_path / "m.wav"
    ytdub.write_master([a, b], [(0.0, 0.1), (1.0, 1.1)], out, tail=0.5)
    with wave.open(str(out), "rb") as w:
        pcm = array.array("h", w.readframes(w.getnframes()))
    assert len(pcm) == int(1.6 * 24000)
    assert pcm[100] == 1000 and pcm[12000] == 0 and pcm[24000 + 10] == 2000


def test_trim_silence(tmp_path):
    p = tmp_path / "t.wav"
    pcm = [0] * 12000 + [3000] * 24000 + [0] * 12000  # 0.5 s silence, 1 s tone, 0.5 s silence at 24 kHz
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(array.array("h", pcm).tobytes())
    new = ytdub.trim_silence(p)
    assert 1.0 <= new <= 1.15
    assert ytdub.wav_seconds(p) == pytest.approx(new)


def test_merge_short_sentences():
    a = [{"start": 0.0, "end": 1.0, "en_text": "Hi."}, {"start": 1.2, "end": 2.0, "en_text": "Go."},
         {"start": 2.5, "end": 5.0, "en_text": "They run."}, {"start": 6.0, "end": 9.0, "en_text": "Long one."},
         {"start": 20.0, "end": 21.0, "en_text": "Late."}]
    m = ytdub.merge_short(a)
    assert [x["en_text"] for x in m] == ["Hi. Go.", "They run.", "Long one.", "Late."]
    assert m[0]["start"] == 0.0 and m[0]["end"] == 2.0
    # never grows a slot past max_gap: "b" would make the slot 0 -> 15 s
    b = [{"start": 0.0, "end": 1.0, "en_text": "a"}, {"start": 1.0, "end": 2.0, "en_text": "b"},
         {"start": 15.0, "end": 16.0, "en_text": "c"}]
    assert [x["en_text"] for x in ytdub.merge_short(b, max_gap=9.0)] == ["a", "b", "c"]


def test_netscape_cookies_keeps_youtube_and_google_only():
    txt = ytdub.netscape_cookies([
        {"domain": ".youtube.com", "path": "/", "secure": True, "expires": 1893456000.5, "name": "LOGIN_INFO", "value": "a"},
        {"domain": "accounts.google.com", "path": "/", "secure": False, "expires": -1, "name": "SID", "value": "b"},
        {"domain": ".example.com", "path": "/", "secure": False, "expires": 0, "name": "x", "value": "c"}])
    lines = [l for l in txt.splitlines() if l and not l.startswith("#")]
    assert txt.startswith("# Netscape HTTP Cookie File")
    assert lines[0].split("\t") == [".youtube.com", "TRUE", "/", "TRUE", "1893456000", "LOGIN_INFO", "a"]
    assert lines[1].split("\t") == ["accounts.google.com", "FALSE", "/", "FALSE", "0", "SID", "b"]
    assert len(lines) == 2


def test_cookie_args_and_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_PUBLISH_DIR", str(tmp_path))
    assert ytdub._cookie_args("none") == []
    assert ytdub._cookie_args("firefox") == ["--cookies-from-browser", "firefox"]
    assert ytdub._cookie_args("file:C:/x/cookies.txt") == ["--cookies", "C:/x/cookies.txt"]
    assert ytdub._resolve_cookies("auto") == "none"  # no AICut Chrome login yet
    assert ytdub._resolve_cookies("edge") == "chrome"  # Edge has Chrome's lock / encryption problem
    (ytdub.youtube_profile() / "Default").mkdir(parents=True)
    assert ytdub._resolve_cookies("auto") == "chrome"


def test_cookie_problem_detection():
    assert ytdub._cookie_problem("ERROR: Could not copy Chrome cookie database. See https://github.com/yt-dlp/yt-dlp/issues/7271")
    assert ytdub._cookie_problem("ERROR: Failed to decrypt with DPAPI. cookie")
    assert not ytdub._cookie_problem("ERROR: [youtube] abc: Sign in to confirm you're not a bot")
