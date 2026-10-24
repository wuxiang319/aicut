"""Unit tests for the commentary checks (no Shotcut, LLM, ffmpeg or GPU needed)."""

from aicut_agent.commentary.checks import finish_end, has_flash, snap_window, speaker_claim
from aicut_agent.commentary.resolve import find_anchor_between
from aicut_agent.commentary.scenes import build_scenes, build_tokens


def test_snap_moves_start_onto_a_cut_near_the_head():
    cuts = [10.1]
    assert has_flash(cuts, 10.0, 13.0)
    s = snap_window(cuts, 10.0, 3.0, lo=9.0, hi=100.0)
    assert abs(s - 10.1) < 1e-6 and not has_flash(cuts, s, s + 3.0)


def test_snap_moves_end_onto_a_cut_near_the_tail():
    cuts = [12.9]
    s = snap_window(cuts, 10.0, 3.0, lo=9.0, hi=100.0)
    assert abs((s + 3.0) - 12.9) < 1e-6


def test_snap_respects_lower_bound_and_limit():
    # ending on the cut would need to move back past lo; starting on it is > 0.6 s away
    assert snap_window([12.9], 10.0, 3.0, lo=10.0, hi=100.0) == 10.0
    assert snap_window([], 10.0, 3.0, lo=0, hi=100) == 10.0


def test_speaker_claim():
    names = ["妮基", "克洛伊", "亚当"]
    assert speaker_claim("妮基冷冷地说，这事没完。", names) == "妮基"
    assert speaker_claim("克洛伊追问父亲的下落。", names) == "克洛伊"
    assert speaker_claim("两人摊牌：这事没完。", names) is None
    assert speaker_claim("妮基砸碎了车窗。", names) is None


def test_finish_end():
    quote = [(0.1, 0.5, "we"), (0.5, 0.9, "need"), (0.9, 1.3, "to go")]
    # cut at 1.6 (= last word 1.3 + 0.3); next word only after a long pause -> unchanged
    assert finish_end(quote + [(2.0, 2.4, "later")], 1.6, 3.0) == 1.6
    # speaker keeps talking right after the quote -> extend to the end of that sentence
    longer = quote + [(1.35, 1.7, "right"), (1.75, 2.1, "now."), (2.6, 2.9, "next")]
    assert abs(finish_end(longer, 1.6, 3.0) - 2.4) < 1e-6
    # ... but stop before the next sentence if it starts within the pad
    fast = longer[:-1] + [(2.25, 2.5, "next")]
    assert abs(finish_end(fast, 1.6, 3.0) - 2.22) < 1e-6
    # the quote already ends the sentence -> unchanged even if someone answers quickly
    done = quote[:-1] + [(0.9, 1.3, "to go.")] + [(1.4, 1.8, "okay")]
    assert finish_end(done, 1.6, 3.0) == 1.6
    assert finish_end(quote[:-1] + [(0.9, 1.3, "女儿﹔"), (1.4, 1.8, "他")], 1.6, 3.0) == 1.6
    # Whisper's punctuation as its own, stretched "word" is not speech (q_042 on the zh film)
    assert finish_end(quote[:-1] + [(0.9, 1.3, "女儿"), (1.3, 3.2, "﹔")], 1.6, 2.0) == 1.6
    # Whisper stretched the quote's last word past the cut: not a continuation
    stretched = quote[:-1] + [(0.9, 2.6, "to go")]
    assert finish_end(stretched, 1.6, 2.0) == 1.6
    # would need more than the limit -> None (drop)
    assert finish_end(longer, 1.6, 2.0) is None


def _seg(a, b, text):
    return {"start": a, "end": b, "text": text}


def test_scenes_split_on_soft_cut_after_45s():
    segs = [_seg(t, t + 2, "hello there friend") for t in range(0, 100, 4)]
    tokens = build_tokens(segs)
    one = build_scenes(segs, tokens, cuts=[])
    assert len(one) == 1  # no cuts, gaps of 2 s < 3 s
    split = build_scenes(segs, tokens, cuts=[50.5])
    assert len(split) == 2 and split[1].start == 52


def test_find_anchor_between_only_looks_in_window():
    segs = [_seg(0, 2, "we need to go now"), _seg(30, 32, "we need to go now")]
    tokens = build_tokens(segs)
    m = find_anchor_between("we need to go now", tokens, segs, 20, 40)
    assert m is not None and m.start >= 30
    assert find_anchor_between("we need to go now", tokens, segs, 5, 20) is None


# --- items 6-10 -------------------------------------------------------------------------
from aicut_agent.commentary import dialogue, episode, mix  # noqa: E402
from aicut_agent.commentary.pipeline import Unit, _assign_windows  # noqa: E402


def test_dialogue_rules():
    names = ["妮基", "亚当"]
    lines = [("u1", "妮基冷冷地说，这事没完。"), ("u2", "亚当追问女儿的下落。"), ("u3", "车队冲进了雨夜。"),
             ("u4", "他说自己什么都不知道。"), ("u5", "仓库里只剩一盏灯。")]
    r = dialogue.check(lines, names)
    assert r["tagged"] == 3
    assert r["issues"]["u2"] == "chain"
    assert r["issues"]["u4"] == "bare_pronoun"
    # 5 lines -> at most 0 tagged allowed (18%), so u1 is rewritten too
    assert set(r["issues"]) == {"u1", "u2", "u4"}
    clean = dialogue.check([("a", "车队冲进雨夜。"), ("b", "撒谎的理由，成了她最想知道的事。")], names)
    assert clean["issues"] == {}


def test_parse_and_skip_ranges():
    rs = episode.parse_ranges("0:00-1:30, 1:20-2:00；44:10-45:00")
    assert rs == [(0.0, 120.0), (2650.0, 2700.0)]
    segs = [{"start": 100, "end": 103}, {"start": 130, "end": 133}]
    assert episode.drop_excluded(segs, rs) == [segs[1]]
    assert episode.skip_excluded(118.0, 4.0, rs) == 120.05
    assert episode.skip_excluded(200.0, 4.0, rs) == 200.0


def test_mix_plan_gain_and_duck():
    tl = mix.Timeline(20)
    tl.add_voice(0, [-20.0] * 40)                  # 20 s of voice at -20 dBFS
    tl.add_voice(12, [-20.0] * 8, quote=True)      # 4 s marked as a quote
    bgm = [-30.0] * len(tl.voice)                  # BGM file at -30 dBFS (gain 0)
    w = mix.gap_windows(tl, bgm, 0, len(tl.voice))
    assert w and all(abs(g - 10.0) < 0.6 or q for _, g, q in w)  # voice is ~10 dB over BGM (quote windows sum two voices)
    plan = mix.plan_gain(w, fallback=-20.0)
    assert abs(plan["gain"] - (10.0 - 17.0)) < 0.6 and plan["median_gap"] == 17.0
    assert mix.quote_duck(w, plan["gain"]) >= mix.MIN_DUCK


def test_assign_windows_prev_episode_and_excluded():
    class Prev:
        cutoff, cuts = 600.0, []

    a = Unit(id="r_001", kind="narr", act=1, text="上集", anchor="", match_start=500.0, source="prev.mp4", role="recap")
    b = Unit(id="u_002", kind="narr", act=1, text="本集", anchor="", match_start=50.0)
    a.audio_dur = b.audio_dur = 3.0
    _assign_windows([a, b], 0.0, 1000.0, [], excluded=[(40.0, 60.0)], prev=Prev())
    assert abs(a.src_in - 499.75) < 1e-6          # previous episode keeps its own clock
    assert b.src_in >= 60.0                       # moved past the excluded range
