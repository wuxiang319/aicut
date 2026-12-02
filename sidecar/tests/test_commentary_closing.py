"""The closing words play over highlights of the film, and the end of the story is not taken from inside the credits."""
import asyncio

from aicut_agent.commentary import closing as C
from aicut_agent.commentary import ending as E
from aicut_agent.commentary.pipeline import Unit, _assign_windows


def ledger(n=30, step=100.0):
    return [{"start": step * k, "text": f"事件{k}", "importance": 3 if k % 3 == 0 else 1} for k in range(1, n + 1)]


def test_moments_are_the_must_tell_events_and_leave_out_the_last_stretch():
    ms = C.moments(ledger(), 0.0, 3000.0)
    assert ms and all(m["t"] <= 3000.0 - C.TAIL_SKIP for m in ms)
    assert [m["t"] for m in ms] == sorted(m["t"] for m in ms)
    assert all(m["text"] in {f"事件{k}" for k in range(3, 31, 3)} for m in ms)
    assert len(ms) == 9 and ms[0]["key"] == "M01"


def test_moments_fall_back_to_important_events_then_to_given_times():
    weak = [{"start": 100.0 * k, "text": "x", "importance": 2} for k in range(1, 10)]
    assert len(C.moments(weak, 0.0, 2000.0)) == 9
    assert [m["t"] for m in C.moments([], 0.0, 2000.0, [500.0, 100.0])] == [100.0, 500.0]
    assert C.moments([], 0.0, 2000.0) == []


def test_moments_are_thinned_evenly():
    many = [{"start": 10.0 * k, "text": "x", "importance": 3} for k in range(1, 400)]
    ms = C.moments(many, 0.0, 5000.0)
    assert len(ms) == C.MAX_MOMENTS and ms[0]["t"] == 10.0


def test_choose_keeps_good_picks_and_replaces_repeats_and_unknowns():
    ms = C.moments(ledger(), 0.0, 3000.0)
    got = C.choose(["a", "b", "c", "d"], {"a": "M02", "b": "M02", "c": "M99"}, ms)
    assert got["a"] == ms[1]["t"]
    assert len(got) == 4 and len(set(got.values())) == 4
    ts = sorted(got.values())
    assert all(y - x >= C.MIN_GAP for x, y in zip(ts, ts[1:]))
    # nothing picked at all: spread over the film, early to late
    spread = C.choose(["a", "b", "c"], {}, ms)
    assert spread["a"] < spread["b"] < spread["c"]


class W:
    def __init__(self, picks=None, fail=False):
        self.picks, self.fail, self.asked = picks or {}, fail, None

    async def pick_closing_footage(self, lines, moments):
        self.asked = (lines, moments)
        if self.fail:
            raise RuntimeError("down")
        return self.picks


def units():
    us = [Unit(id="u_1", kind="narr", act=1, text="故事", anchor="", match_start=200.0, src_in=200.0)]
    for k in range(2, 5):
        us.append(Unit(id=f"u_{k}", kind="narr", act=4, text=f"终章{k}", anchor="", match_start=2990.0, role="outro"))
    return us


def test_pin_outro_pins_only_the_closing_lines_and_survives_a_model_failure():
    us = units()
    note = asyncio.run(C.pin_outro(W({"u_2": "M01"}), us, ledger(), 0.0, 3000.0))
    assert us[0].pin is None and all(u.pin is not None for u in us[1:])
    assert us[1].pin == 300.0 and note["by_model"] == 1
    again = units()
    note = asyncio.run(C.pin_outro(W(fail=True), again, ledger(), 0.0, 3000.0))
    assert "error" in note and all(u.pin is not None for u in again[1:])
    assert asyncio.run(C.pin_outro(W(), [again[0]], ledger(), 0.0, 3000.0)) == {}


def test_closing_windows_come_from_the_highlights_not_from_the_end_of_the_film():
    us = units()
    asyncio.run(C.pin_outro(W(), us, ledger(), 0.0, 3000.0))
    for u in us:
        u.audio_dur = 4.0
    _assign_windows(us, 0.0, 3000.0, [])
    outro = us[1:]
    assert all(u.src_in < 2900 for u in outro)
    starts = [u.src_in for u in outro]
    assert len(set(starts)) == 3 and all(abs(u.src_out - u.src_in - (u.audio_dur + 0.0)) < 1.0 for u in outro)


def test_closing_windows_without_a_pin_are_what_they_were():
    us = units()
    for u in us:
        u.audio_dur = 4.0
    _assign_windows(us, 0.0, 3000.0, [])
    assert all(u.src_in > 2900 for u in us[1:])


# ---------------------------------------------------------------------------------------------- the end of the story
class Labeller:
    """Frames are labelled by their time: story before `credits_from`, credits after."""

    def __init__(self, credits_from):
        self.credits_from = credits_from
        self.calls = 0

    async def label_tail_frames(self, image, times):
        self.calls += 1
        return ["story" if t < self.credits_from else "credits" for t in times]


def run_end(monkeypatch, labeller, last_speech, duration, cuts=None):
    async def strip(cfg, src, times, width=224):
        return "img"
    async def no_black(cfg, path, start=0.0, min_dur=1.0):
        return []
    import aicut_agent.commentary.media as M
    monkeypatch.setattr(M, "strip_jpeg", strip)
    monkeypatch.setattr(M, "black_runs", no_black)
    return asyncio.run(E.story_end(None, labeller, "film.mp4", last_speech, duration, cuts))


def test_a_last_line_inside_the_credits_moves_the_cutoff_back_to_the_story(monkeypatch):
    # the credits start at 5825; a song over them reaches 5890; the film is 6071 s long
    out = run_end(monkeypatch, Labeller(5825.0), 5890.2, 6071.6, cuts=[5700.0, 5824.5, 5830.0])
    assert 5800 < out["cutoff"] <= 5830 and out["moved_back"] > 50


def test_a_last_line_on_the_story_keeps_the_cutoff(monkeypatch):
    out = run_end(monkeypatch, Labeller(5890.5), 5890.2, 6071.6)
    assert out["cutoff"] == 5892.2 and "moved_back" not in out


def test_a_short_tail_is_checked_too(monkeypatch):
    out = run_end(monkeypatch, Labeller(5825.0), 5990.0, 6000.0)
    assert out["cutoff"] < 5830


def test_a_failing_look_back_leaves_the_cutoff(monkeypatch):
    class Boom:
        async def label_tail_frames(self, image, times):
            raise RuntimeError("down")
    out = run_end(monkeypatch, Boom(), 5990.0, 6000.0)
    assert out["cutoff"] == 5992.0

def test_only_the_run_of_outro_lines_at_the_end_is_the_closing():
    us = units()                                  # u_1 (normal), then three outro lines
    mid = Unit(id="u_mid", kind="narr", act=2, text="幕末的一句", anchor="", match_start=900.0, role="outro", src_in=900.0)
    us.insert(1, mid)                             # the model also marked the last line of an act "outro"
    us.insert(2, Unit(id="u_next", kind="narr", act=3, text="下一幕", anchor="", match_start=1000.0, src_in=1000.0))
    assert [u.id for u in C.tail_run(us)] == ["u_2", "u_3", "u_4"]
    assert C.normalize_roles(us) == ["u_mid"] and mid.role == ""
    asyncio.run(C.pin_outro(W(), us, ledger(), 0.0, 3000.0))
    assert mid.pin is None and all(u.pin is not None for u in us if u.id in ("u_2", "u_3", "u_4"))


def test_no_closing_run_no_pins():
    us = units()
    us.append(Unit(id="u_last", kind="narr", act=4, text="没有标记的最后一句", anchor="", match_start=2999.0))
    assert C.tail_run(us) == []
    assert asyncio.run(C.pin_outro(W(), us, ledger(), 0.0, 3000.0)) == {}
    assert all(u.pin is None for u in us)
