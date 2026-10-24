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
    longer = quote + [(1.35, 1.7, "right"), (1.75, 2.1, "now."), (2.2, 2.5, "next")]
    assert abs(finish_end(longer, 1.6, 3.0) - 2.4) < 1e-6
    # the quote already ends the sentence -> unchanged even if someone answers quickly
    done = quote[:-1] + [(0.9, 1.3, "to go.")] + [(1.4, 1.8, "okay")]
    assert finish_end(done, 1.6, 3.0) == 1.6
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
