"""Explain lines (role "explain"): lines about the story whose picture only has to be on the same subject."""
import asyncio

from aicut_agent.commentary import pipeline as P
from aicut_agent.commentary.writer import Writer
from aicut_agent.config import Config


def test_picture_review_is_relaxed_for_explain_lines_only():
    assert P.relax_verdict("explain", "mismatch", "content") == ("ok", "")
    assert P.relax_verdict("explain", "mismatch", "scene_jump") == ("ok", "")
    assert P.relax_verdict("explain", "mismatch", "speaker") == ("ok", "")
    assert P.relax_verdict("explain", "mismatch", "blank") == ("mismatch", "blank")   # a black frame is still wrong
    assert P.relax_verdict("explain", "ok", "") == ("ok", "")
    assert P.relax_verdict("", "mismatch", "content") == ("mismatch", "content")      # ordinary lines are unchanged
    assert P.relax_verdict("outro", "mismatch", "scene_jump") == ("mismatch", "scene_jump")


def test_late_picture_is_not_marked_for_explain_lines():
    def unit(role):
        return P.Unit(id="u_001", kind="narr", act=1, text="这是一条讲解", anchor="x", role=role, shift=9.0)

    layout = [(unit("explain"), 0, 50), (unit(""), 100, 50)]
    marks = P._review_markers(layout, 25.0, {}, {}, [])
    assert [m["text"].startswith("AI审查·时间") for m in marks] == [True]            # only the ordinary line
    assert marks[0]["start"] == 100


def test_comprehension_is_off_and_storyline_on_by_default():
    s = P._settings({"source": "x.mp4"}, Config())
    assert s["comprehension"] is False and s["storyline"] is True
    assert P._settings({"source": "x.mp4", "comprehension": True}, Config())["comprehension"] is True


class Capture(Writer):
    def __init__(self):
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"lines": []}


def _act_prompt(storyline):
    w = Capture()
    act = {"act": 1, "title": "建置", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
    s = {"kind": "film", "mode": "story", "hook_style": "auto"}
    dossier = {"characters": [], "events": [], "theme": ""}
    asyncio.run(w.act_lines(act, "S001 [00:00-00:10]\n  00:01 台词", dossier, s, False, False, [], storyline=storyline))
    return w.prompts[0]


def test_the_act_writer_is_told_how_to_write_explain_lines():
    p = _act_prompt("【全片故事线】\n人物：…")
    assert '"role": "explain"' in p and "每幕最多 8 句" in p                           # film: 40 lines -> at most 8 (n // 5)
    assert "声画不必逐句对应" in p and "【推断】【推测】" in p
    assert "explain" not in _act_prompt("")                                         # no storyline, no explain lines

def test_an_episode_keeps_the_smaller_explain_allowance():
    w = Capture()
    act = {"act": 1, "title": "x", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
    s = {"kind": "recap", "mode": "story", "hook_style": "auto"}
    asyncio.run(w.act_lines(act, "S001 [00:00-00:10]\n  00:01 台词", {"characters": [], "events": [], "theme": ""}, s,
                            False, False, [], storyline="【全片故事线】\n人物：…"))
    assert "每幕最多 5 句" in w.prompts[0]


def test_the_outro_role_is_shown_only_in_the_prompt_of_the_last_act():
    def prompt(is_last):
        w = Capture()
        act = {"act": 4 if is_last else 1, "title": "x", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
        s = {"kind": "film", "mode": "story", "hook_style": "auto", "ending_style": "auto"}
        asyncio.run(w.act_lines(act, "S001 [00:00-00:10]\n  00:01 台词", {"characters": [], "events": [], "theme": ""}, s,
                                False, is_last, []))
        return w.prompts[0]
    assert "outro" not in prompt(False)                                   # neither the instruction nor the example line
    last = prompt(True)
    assert '"role": "outro"' in last and '"chapter": "终章"}' in last
