from aicut_agent.commentary.transcript_fix import split_bridged
from aicut_agent.commentary.visuals import find_gaps, plain


def _seg(words):
    ws = [{"w": w, "s": s, "e": e, "p": 0.9} for w, s, e in words]
    return {"start": ws[0]["s"], "end": ws[-1]["e"], "text": "".join(w["w"] for w in ws).strip(), "words": ws}


def test_bridged_line_is_cut_at_the_long_pause():
    seg = _seg([(" I", 4402.5, 4403.2), (" don't", 5479.1, 5479.6), (" die.", 5479.6, 5479.7)])
    out, cut = split_bridged([seg])
    assert cut == 1
    assert [(round(s["start"]), round(s["end"]), s["text"]) for s in out] == [(4402, 4403, "I"), (5479, 5480, "don't die.")]


def test_normal_lines_are_untouched():
    seg = _seg([(" Let's", 10.0, 10.3), (" go.", 10.4, 10.8)])
    out, cut = split_bridged([seg, {"start": 20.0, "end": 22.0, "text": "no words"}])
    assert cut == 0 and out[0] is seg and len(out) == 2


def test_gap_finder_sees_the_silence_again():
    seg = _seg([(" You", 3687.5, 3687.9), (" keep", 4086.4, 4086.7), (" up.", 4086.7, 4087.9)])
    before = find_gaps([seg], 0, 4200, None)
    after = find_gaps(split_bridged([seg])[0], 0, 4200, None)
    assert not [g for g in before if 3700 < g[0] < 4000]
    assert [g for g in after if 3700 < g[0] < 4000]


def test_event_chain_tag_is_not_kept_in_a_written_line():
    assert plain("【结局】艾莉在逃命中深陷泥潭，没入泥浆窒息溺亡。") == "艾莉在逃命中深陷泥潭，没入泥浆窒息溺亡。"
    assert plain("他说了【真相】两个字") == "他说了两个字"
