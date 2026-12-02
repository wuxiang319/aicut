"""The story of an episode must not be cut before its last picture-only seconds.

Trinity S01E02: the last spoken line ends at 1957.8 s. Then a gunman aims (1958), the countdown on a phone runs 03, 02, 01
(1959 - 1961), a bomb goes off (1961.5), and at 1962.544 s the end credits begin on black. The story was cut at
last line + 2 s = 1959.79 s: the first frame that was looked at (1962.8 s) was a credit card, so the code believed there
was nothing after the last line, and the shot, the countdown and the explosion were never told."""
import asyncio

import pytest

from aicut_agent.commentary import ending as E
import aicut_agent.commentary.media as M

LAST, DURATION = 1957.8, 2164.9
CREDITS_AT = 1962.544
CUTS = [1943.4, 1956.121, 1958.498, 1959.791, 1960.584, CREDITS_AT, 2025.774]
BLACK = [(CREDITS_AT, 1994.7), (1996.0, 2010.0)]


class Labeller:
    """Labels by time: the story until `story_until`, credits after (or whatever `after` says)."""

    def __init__(self, story_until=CREDITS_AT, after="credits", flash=None):
        self.story_until, self.after, self.flash = story_until, after, flash
        self.asked: list[float] = []

    async def label_tail_frames(self, image, times):
        self.asked += list(times)
        out = []
        for t in times:
            if self.flash and self.flash[0] <= t < self.flash[1]:
                out.append("credits")           # the pink flash of the explosion, taken for a credit card
            else:
                out.append("story" if t < self.story_until else self.after)
        return out


def run(monkeypatch, labeller, blacks=BLACK, last=LAST, duration=DURATION, cuts=CUTS):
    async def strip(cfg, src, times, width=224):
        return "img"

    async def black_runs(cfg, path, start=0.0, min_dur=1.0):
        return [b for b in blacks if b[1] > start]
    monkeypatch.setattr(M, "strip_jpeg", strip)
    monkeypatch.setattr(M, "black_runs", black_runs)
    return asyncio.run(E.story_end(None, labeller, "film.mkv", last, duration, cuts))


def test_the_finale_after_the_last_line_stays_in_the_story(monkeypatch):
    out = run(monkeypatch, Labeller())
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=0.01)        # not 1959.79
    assert out["tail"] == pytest.approx(CREDITS_AT - LAST, abs=0.1) and out["black_from"] == pytest.approx(CREDITS_AT, abs=0.01)


def test_the_first_seconds_after_the_last_line_are_looked_at_one_by_one(monkeypatch):
    lab = Labeller()
    run(monkeypatch, lab)
    first = sorted(t for t in lab.asked if t < CREDITS_AT)
    assert first[0] < LAST + 1.0 and all(b - a <= 1.01 for a, b in zip(first, first[1:]))


def test_a_flash_labelled_credits_right_before_the_black_does_not_end_the_story(monkeypatch):
    out = run(monkeypatch, Labeller(flash=(1961.7, 1962.5)))
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=0.01)


def test_the_black_picture_ends_the_story_when_the_frames_say_nothing(monkeypatch):
    class Mute:
        async def label_tail_frames(self, image, times):
            return []
    out = run(monkeypatch, Mute())
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=0.01)


def test_a_model_that_never_answers_still_leaves_the_story_at_the_black(monkeypatch):
    class Boom:
        async def label_tail_frames(self, image, times):
            raise RuntimeError("down")
    out = run(monkeypatch, Boom())
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=0.01)


def test_frames_inside_the_black_are_not_asked_about(monkeypatch):
    lab = Labeller(after="story")           # a model that calls credit cards on black 'story'
    out = run(monkeypatch, lab)
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=0.01)
    assert all(t < CREDITS_AT for t in lab.asked)


def test_without_black_picture_the_audit_moves_a_too_early_cutoff_on(monkeypatch):
    """No black stretch to go by (credits over footage). The first look says credits right after the last line (a model
    that is wrong), the story really runs to 1962.5: what is looked at after the cutoff moves it on."""
    class FirstWrong(Labeller):
        async def label_tail_frames(self, image, times):
            self.asked += list(times)
            # the sparse first look: everything after the last line is 'credits'; the audit (frames 1 s apart from the cutoff) sees the truth
            dense = len(times) == E.AUDIT_FRAMES and times[0] >= 1959.0
            return ["story" if (dense and t < CREDITS_AT) else ("story" if t < LAST + 0.1 else "credits") for t in times]
    out = run(monkeypatch, FirstWrong(), blacks=[])
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=1.0) and out["cutoff"] > 1961 and out.get("extended", 0) > 0


def test_a_story_that_really_ends_at_the_last_line_is_not_extended(monkeypatch):
    """The credits are already running 0.1 s after the last line (a song over them): nothing is added to the story."""
    out = run(monkeypatch, Labeller(story_until=LAST + 0.1), blacks=[(LAST + 2.5, 2100.0)], cuts=[LAST + 2.5])
    assert out["cutoff"] == pytest.approx(LAST + 2.0, abs=0.01) and "extended" not in out


def test_a_short_fade_inside_the_story_is_not_the_credits(monkeypatch):
    """A 3.5 s black stretch after the last line with story after it (the model says so) is not where the credits begin."""
    lab = Labeller(story_until=1990.0)
    out = run(monkeypatch, lab, blacks=[(1960.0, 1963.5), (1990.0, 2100.0)], cuts=[1960.0, 1990.0])
    assert out["cutoff"] == pytest.approx(1990.0, abs=0.6)


def test_black_runs_reads_ffmpeg_output(monkeypatch):
    err = ("[blackdetect @ 0000] black_start:6.544 black_end:38.743 black_duration:32.199\n"
           "[blackdetect @ 0000] black_start:46.25 black_end:50.755 black_duration:4.505\n")

    async def fake_run(exe, args, env, timeout=900.0):
        assert "-ss" in args and args[args.index("-ss") + 1] == "1956.000"
        return 0, "", err
    monkeypatch.setattr(M, "_run", fake_run)
    monkeypatch.setattr(M, "find_ffmpeg", lambda cfg: ("ffmpeg", {}))
    got = asyncio.run(M.black_runs(None, "film.mkv", 1956.0))
    assert got == [(pytest.approx(1962.544), pytest.approx(1994.743)), (pytest.approx(2002.25), pytest.approx(2006.755))]


def test_a_long_stretch_before_the_cutoff_that_nothing_reaches_is_reported():
    from aicut_agent.commentary import pipeline as P
    report: dict = {}
    ledger = [{"id": "E1", "start": 1900.0}, {"id": "E2", "start": 1943.0}]
    visuals = [{"id": "V1", "start": 1943.6, "end": 1955.8}]
    assert P._tail_untold(report, ledger, visuals, 1957.8, 1962.54) == pytest.approx(4.7, abs=0.05)
    assert P._tail_untold_line(report) == ""                                    # the closing seconds are covered
    assert P._tail_untold(report, ledger, visuals, 1957.8, 1990.0) == pytest.approx(32.2, abs=0.05)
    assert "最后 32 秒" in P._tail_untold_line(report) and report["story"]["tail_untold_sec"] == pytest.approx(32.2, abs=0.05)
    assert P._tail_untold({}, None, None, 100.0, 100.0) == 0.0


def test_a_failing_black_detection_leaves_the_frames_to_decide(monkeypatch):
    async def strip(cfg, src, times, width=224):
        return "img"

    async def boom(cfg, path, start=0.0, min_dur=1.0):
        raise RuntimeError("ffmpeg")
    monkeypatch.setattr(M, "strip_jpeg", strip)
    monkeypatch.setattr(M, "black_runs", boom)
    out = asyncio.run(E.story_end(None, Labeller(), "film.mkv", LAST, DURATION, CUTS))
    assert out["cutoff"] == pytest.approx(CREDITS_AT, abs=1.0) and "black_from" not in out
