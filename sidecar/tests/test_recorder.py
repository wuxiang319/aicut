from aicut_agent import recorder as r


def test_peak_db():
    assert r.peak_db(0) == -90.0
    assert abs(r.peak_db(32768)) < 1e-6
    assert abs(r.peak_db(16384) + 6.02) < 0.01
    assert r.peak_db(1) == -90.0 or r.peak_db(1) < -80


def test_clock():
    assert r.clock(0) == "00:00:00"
    assert r.clock(3725) == "01:02:05"
    assert r.clock(-4) == "00:00:00"


def test_silence_to_pad():
    # in step with the wall clock -> nothing to pad
    assert r.silence_to_pad(48000, 47000, 1024, 4800) == 0
    # 2 s behind -> the missing frames minus the chunk about to be written
    assert r.silence_to_pad(96000, 0, 1024, 4800) == 96000 - 1024
    # small gap below the tolerance is left alone
    assert r.silence_to_pad(10000, 5000, 1024, 4800) == 0


def test_clean_pauses():
    assert r.clean_pauses([], 10) == []
    assert r.clean_pauses([(5, 6), (1, 2)], 10) == [(1, 2), (5, 6)]
    assert r.clean_pauses([(1, 3), (2, 4)], 10) == [(1, 4)]
    assert r.clean_pauses([(9, 20)], 10) == [(9, 10)]
    assert r.clean_pauses([(1, 1.01)], 10) == []


def test_cut_expr_and_kept():
    e = r.cut_expr([(1, 2), (5, 6.5)])
    assert e == "not(between(t,1.000,2.000)+between(t,5.000,6.500))"
    assert r.kept_duration(10, [(1, 2), (5, 6.5)]) == 7.5
    assert r.kept_duration(1, [(0, 5)]) == 0.0


def test_audio_graph_single():
    g, out = r.audio_graph([[{"index": 0, "offset": 0.0}]], 10.0, [], 1, 48000, "stereo")
    assert out == "[amix]"
    assert "[1:a]aresample=48000" in g
    assert "apad=whole_dur=10.000" in g
    assert "adelay" not in g and "aselect" not in g


def test_audio_graph_two_sources_offsets_and_pauses():
    tracks = [[{"index": 0, "offset": 0.0}, {"index": 1, "offset": 2.5}], [{"index": 2, "offset": 0.0}]]
    g, out = r.audio_graph(tracks, 20.0, [(3.0, 4.0)], 1, 16000, "mono")
    assert out == "[aout]"
    assert "adelay=2500" in g and "adelay=2500|2500" not in g  # mono: a single delay value
    assert "volume=2" in g  # amix 1/N compensation for both the parts and the sources
    assert "aselect='not(between(t,3.000,4.000))'" in g
    assert g.count("amix=inputs=2") == 2


def test_audio_graph_negative_offset_and_stereo_delay():
    g, _ = r.audio_graph([[{"index": 0, "offset": -1.5}], [{"index": 1, "offset": 1.0}]], 5.0, [], 0, 48000, "stereo")
    assert "atrim=start=1.500" in g
    assert "adelay=1000|1000" in g


def test_slug():
    assert r.slug('a/b:c*d?') == "a_b_c_d"
    assert r.slug("") == ""
