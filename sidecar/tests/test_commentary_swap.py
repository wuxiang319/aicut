"""Offline tests: footage-swap candidates and pinned windows in the commentary pipeline."""

from aicut_agent.commentary.pipeline import GAP, Unit, _assign_windows, footage_candidates


def narr(i, match, dur=3.0):
    return Unit(id=f"u_{i:03d}", kind="narr", act=1, text="x", anchor="x", match_start=match, match_end=match + 2,
                audio_dur=dur)


def test_candidates_stay_between_neighbours_and_off_cuts():
    units = [narr(1, 10.0), narr(2, 30.0), narr(3, 60.0)]
    _assign_windows(units, 0.0, 120.0)
    mid = units[1]
    cuts = [27.0, 33.4, 40.0]
    cands = footage_candidates(units, 1, 0.0, 120.0, cuts, None)
    length = mid.src_out - mid.src_in
    assert cands, cands
    for t in cands:
        assert t >= units[0].src_out - 1e-6 and t + length <= units[2].src_in + 1e-6
        assert abs(t - mid.src_in) >= 1.2
        # no cut within 0.25 s inside the window edges, unless the window starts exactly on it
        assert all(not (t + 0.01 < c < t + 0.25 or t + length - 0.25 < c < t + length - 0.01) for c in cuts), (t, cuts)
    assert len(set(cands)) == len(cands) <= 4


def test_candidates_skip_excluded_and_tight_gaps():
    units = [narr(1, 10.0), narr(2, 14.0), narr(3, 18.0)]  # back-to-back: no room to move
    _assign_windows(units, 0.0, 60.0)
    assert footage_candidates(units, 1, 0.0, 60.0, None, None) == []
    units = [narr(1, 10.0), narr(2, 40.0), narr(3, 80.0)]
    _assign_windows(units, 0.0, 120.0)
    cands = footage_candidates(units, 1, 0.0, 120.0, None, [(41.0, 50.0)])
    length = units[1].src_out - units[1].src_in
    assert all(t + length <= 41.0 or t >= 50.0 for t in cands), cands


def test_pinned_window_is_kept():
    units = [narr(1, 10.0), narr(2, 30.0), narr(3, 60.0)]
    _assign_windows(units, 0.0, 120.0)
    units[1].pin = 36.0
    _assign_windows(units, 0.0, 120.0)
    assert units[1].src_in == 36.0 and abs(units[1].src_out - (36.0 + 3.0 + GAP)) < 1e-9
    assert units[2].src_in >= units[1].src_out - 0.05
