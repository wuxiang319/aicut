"""Play-through scenes must not end in the middle of the action they show (the second card of a showdown that was cut off),
and must not play bare-voiced: dialogue the transcript missed but the burned subtitles show (subocr speech_marks) still
becomes their subtitles."""

from __future__ import annotations

import asyncio

from aicut_agent.commentary import playscene as PS


def _ev(i, start, imp=3, end=None, text="事件"):
    d = {"id": f"E{i:03d}", "start": float(start), "importance": imp, "text": text}
    d["end"] = float(end) if end is not None else float(start) + 1.0
    return d


# the showdown of the film that went wrong: E147 turns the first card, E148 / E149 begin together, 22 s of film
# before E150, and the second card is turned late in E149
SHOWDOWN = [_ev(146, 6781), _ev(147, 6834, end=6856), _ev(148, 6856, end=6857), _ev(149, 6856, end=6878),
            _ev(150, 6878), _ev(151, 6885, imp=2), _ev(152, 6900, imp=1)]


def _cands(events=None, segments=None, cuts=None, **kw):
    return PS.build_candidates(events or SHOWDOWN, segments or [], cuts or [], 0.0, 7400.0, **kw)


def test_events_that_begin_together_share_the_time_up_to_the_next_event():
    evs = sorted((PS._event(e) for e in SHOWDOWN), key=lambda e: e["start"])
    PS._true_ends(evs)
    by = {e["id"]: e for e in evs}
    assert by["E148"]["end"] == 6878.0       # it was 6857: a second long
    assert by["E149"]["end"] == 6878.0
    assert by["E147"]["end"] == 6856.0


def test_a_silent_stretch_is_held_to_the_end_of_the_event_it_runs_into():
    cands = _cands()
    c = next(c for c in cands if c["start"] < 6840 < c["end"])
    assert c["end"] >= 6878.0, c               # the old window ended at 6863
    assert c["extended"] and not c["incomplete"]
    assert c["end"] - c["start"] <= PS.MAX_SEC + PS.CLIMAX_OVERRUN + 1.5


def test_the_extended_end_lands_on_a_hard_cut():
    c = next(c for c in _cands(cuts=[6879.5, 6890.0]) if c["start"] < 6840 < c["end"])
    assert c["end"] == 6879.5


def test_a_stretch_that_already_holds_its_events_is_left_alone():
    evs = [_ev(1, 100, end=110), _ev(2, 110, end=130), _ev(3, 130, imp=1)]
    c = _cands(evs)
    assert c and all(not x["extended"] and not x["incomplete"] for x in c)


def test_an_event_that_cannot_fit_even_at_the_longest_length_marks_the_stretch_incomplete_and_costs_score():
    evs = [_ev(1, 100, end=115), _ev(2, 115, end=190)]    # a 75 s event in a stretch that may take at most 52 s
    evs[1]["end"] = 190.0
    c = _cands(evs)
    assert c and all(x["incomplete"] for x in c if x["end"] - x["start"] > PS.MAX_SEC)


def test_an_important_event_that_begins_in_the_last_moments_does_not_pull_the_end_out():
    evs = [_ev(1, 100, end=130), _ev(2, 138.5, end=200)]   # the stretch is 99-139: E002 begins 0.5 s before its end
    c = _cands(evs)
    assert c and all(x["end"] - x["start"] <= PS.MAX_SEC + 1.5 for x in c)


# ------------------------------------------------------------------------------------------------ close_scene

class _Writer:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def ask_json(self, system, user, **kw):
        self.calls.append(user)
        return self.answers.pop(0)


async def _grab(t):
    return f"data:image/jpeg;base64,{int(t)}"


def _scene(end=6863.0):
    return {"id": "P1", "start": 6833.0, "end": end, "event_texts": ["亮出黑桃底牌"]}


def _run(writer, scene=None, **kw):
    kw.setdefault("cuts", [6872.0])
    return asyncio.run(PS.close_scene(writer, _grab, scene or _scene(), kw.pop("cuts"), hi=7400.0, limit=6885.0, **kw))


def test_a_scene_cut_before_the_action_ends_is_moved_on_to_the_next_cut():
    w = _Writer([{"complete": False, "last_frame": 4, "why": "第二张牌翻开"}, {"complete": True, "last_frame": 1}])
    out = _run(w)
    assert out["end"] == 6872.0                 # frame 4 is at 6870 (+0.5), the cut at 6872 is within CLOSURE_LAND
    assert out["moved"] == 9.0 and out["checked"] == 2
    assert len(w.calls) == 2 and isinstance(w.calls[0], list)    # text + 5 frames, each with a label


def test_a_complete_scene_stays_as_it_is():
    out = _run(_Writer([{"complete": True, "last_frame": 1, "why": "牌已翻完"}]))
    assert out["end"] == 6863.0 and out["moved"] == 0.0


def test_the_end_never_goes_past_the_limit():
    out = _run(_Writer([{"complete": False, "last_frame": 5, "why": "还在继续"}] * 2), cuts=[])
    assert out["end"] <= 6885.0


def test_it_does_not_run_into_a_range_that_may_not_be_used():
    out = _run(_Writer([{"complete": False, "last_frame": 4, "why": "x"}]), avoid=[(6866.0, 6900.0)])
    assert out["end"] == 6863.0 and "未延长" in out["why"]


def test_a_failing_model_leaves_the_scene_alone():
    class Boom(_Writer):
        async def ask_json(self, *a, **k):
            raise RuntimeError("down")

    out = _run(Boom([]))
    assert out["end"] == 6863.0 and out["checked"] == 0 and "收尾检查失败" in out["why"]


def test_nonsense_answers_do_not_move_the_end():
    for bad in ({"complete": False, "last_frame": 99}, {"complete": False}, "x", None):
        assert _run(_Writer([bad]))["end"] == 6863.0


# --- a scene whose dialogue only the burned subtitles saw ---------------------------------------------------------------

def test_ocr_lines_the_transcript_missed_still_become_the_subs_of_a_scene():
    """The film of the bug: Whisper heard nothing in the scene (the voices sit under fire SFX), so the old flow gave the
    play-through scene no subtitles; the OCR'd subtitle events (Chinese, 2 s apart samples) are the dialogue."""
    scene = {"start": 3545.0, "end": 3595.5}
    speech = [{"start": 3544.0, "end": 3546.0, "text": "滚回你的国家，快滚"},
              {"start": 3554.0, "end": 3556.0, "text": "继续待在这里，你也会没命的"},
              {"start": 3584.0, "end": 3586.0, "text": "你还好吗？"},
              {"start": 3594.0, "end": 3596.0, "text": "站得起来吗？"}]
    cues, note = asyncio.run(PS.scene_subs(None, scene, speech, 18))
    assert not note
    assert [c["text"] for c in cues] == ["滚回你的国家，快滚", "继续待在这里，你也会没命的", "你还好吗？", "站得起来吗？"]
    assert cues[0]["start"] >= 3545.0 and cues[-1]["end"] <= 3595.5


def test_the_scene_planner_sees_ocr_lines_as_speech():
    """build_candidates must not call a stretch wordless that the burned subtitles show dialogue in: the speech list it
    gets is the transcript plus the OCR events."""
    evs = [_ev(1, 3546, end=3576, text="崩溃闪回")]
    segs = [{"start": 3544.0, "end": 3546.0, "text": "滚回你的国家，快滚"},
            {"start": 3554.0, "end": 3556.0, "text": "继续待在这里，你也会没命的"},
            {"start": 3558.0, "end": 3560.0, "text": "乖乖听话"},
            {"start": 3568.0, "end": 3572.0, "text": "平悦害死我爸"}]
    cands = PS.build_candidates(evs, segs, [], 3400.0, 3700.0)
    assert cands, "the OCR'd lines must build a dialogue candidate"
    run = next((c for c in cands if c["start"] < 3550 < c["end"]), None)
    assert run is not None
    assert not run["wordless"], "a stretch with burned-subtitle dialogue is not wordless"
    assert run["lines"], "the picker must be shown the lines it will hear"
