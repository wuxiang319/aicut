"""Theme commentary: the whole-film overview after the cold open, and the storyline / subtitles in the prompts of every step.
Nothing here needs a model: the writer is a recorder."""
import asyncio

from aicut_agent.commentary import theme as T
from aicut_agent.commentary.themewriter import ThemeWriter
from aicut_agent.config import Config

STORY = "【全片故事线】\n人物：\n- 阿明：健身教练\n完整故事（按真实发生的顺序）：\n他先……后来……\n"
BRIEF = "【全片故事线】\n人物：\n- 阿明：健身教练\n"


class Ctx:
    def progress(self, *_a, **_k):
        pass


def rows_for(n, span=60.0, imp=None):
    return [{"id": f"E{k:03d}", "start": 100.0 * k, "end": 100.0 * k + 30, "span": span, "importance": (imp or {}).get(k, 2),
             "time": f"{(100 * k) // 60:02d}:{(100 * k) % 60:02d}", "end_time": "00:30", "event": f"事件{k}", "era": "present"}
            for k in range(1, n + 1)]


def beat(i, role, events, lines=12):
    return {"id": i, "role": role, "title": "t", "events": events, "lines": lines, "purpose": "", "mood": ""}


def prep(storyline="", brief=""):
    return T.Prep(tr={}, segments=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  speech=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  scenes=[], cuts=[], cutoff=5000.0, band=None, visuals=[], vis_by={},
                  ledger=[], key={"path": "film.mkv", "size": 1, "mtime": 1},
                  storyline=storyline, storyline_brief=brief)


# ---------------------------------------------------------------------------------------------- the beat
def test_overview_events_are_the_must_tell_moments_without_the_reveal_and_thinned_evenly():
    rows = rows_for(60, imp={k: 3 for k in range(1, 61)})
    got = T._overview_events(rows, "E030")
    assert len(got) == T.OVERVIEW_EVENTS and "E030" not in got
    assert got == sorted(got)
    # a film where nothing is marked must-tell still gets an overview
    plain = T._overview_events(rows_for(5), "E002")
    assert plain == ["E001", "E003", "E004", "E005"]


def test_fix_beats_puts_the_overview_after_the_cold_open_and_keeps_the_budget():
    rows = rows_for(12, imp={3: 3, 6: 3, 9: 3, 11: 3})
    theme = {"keep": [], "reveal": {"event": "E011"}, "cold_open": {"event": "E009"}, "structure": "film"}
    beats = [beat("B1", "cold_open", ["E009"], 5), beat("B2", "story", ["E001", "E002", "E003", "E004", "E005", "E006"], 90),
             beat("B3", "turn", ["E010", "E011"], 90), beat("B4", "essay", [], 6)]
    out = T._fix_beats(beats, rows, theme, 100, overview=True)
    assert [b["role"] for b in out][:2] == ["cold_open", "overview"] and out[-1]["role"] == "essay"
    ov = out[1]
    assert ov["lines"] == 12 and "cap" not in ov
    assert ov["events"] == ["E003", "E006", "E009"]            # must-tell, in the film's order, the reveal left out
    assert sum(b["lines"] for b in out) <= 100 + 6              # the story beats gave up what the overview takes
    assert len({b["id"] for b in out}) == len(out)


def test_fix_beats_without_the_option_is_what_it_was():
    rows = rows_for(8)
    theme = {"keep": [], "reveal": {"event": "E008"}, "cold_open": {"event": "E005"}, "structure": "film"}
    beats = [beat("B1", "story", ["E001", "E002"]), beat("B2", "story", ["E003", "E004"])]
    assert [b["role"] for b in T._fix_beats(beats, rows, theme, 30)] == ["cold_open", "story", "story", "essay"]
    # a model that wrote an 'overview' beat on its own is not listened to when the program adds the section
    again = [beat("B1", "overview", ["E001"]), beat("B2", "story", ["E003"])]
    roles = [b["role"] for b in T._fix_beats(again, rows, theme, 30, overview=True)]
    assert roles.count("overview") == 1 and roles[1] == "overview"


def test_the_overview_is_a_setting_with_a_default_on(tmp_path):
    cfg = Config(tmp_path / "none.toml")
    assert T._settings({}, cfg)["overview"] is True
    assert T._settings({"overview": False}, cfg)["overview"] is False
    assert any(f["key"] == "theme_overview" for sec in cfg.schema()["sections"] if sec["id"] == "commentary"
               for f in sec["fields"])


# ---------------------------------------------------------------------------------------------- writing it
class Recorder:
    def __init__(self, beats):
        self.beats = beats
        self.plan = {}
        self.asked = []

    async def plan_beats(self, *_a, **k):
        self.plan = k
        return [dict(b) for b in self.beats]

    async def write_beat(self, theme, beat, evs, around, material, cast, prev_tail, humor, quotes, first_story=False, **kw):
        self.asked.append({"id": beat["id"], "role": beat["role"], "first_story": first_story, "around": around,
                           "events": [e["id"] for e in evs], "material": material, **kw})
        if beat["role"] == "overview":   # the model asks for a comment and quotes a time from the end of the film
            return [{"text": "阿明是个健身教练。", "type": "view", "events": ["E003"], "at": "30:00"},
                    {"text": "后来他出事了。", "type": "quote", "events": ["E006"], "at": "80:00"}]
        return [{"text": f"{beat['id']}第{k}句", "type": "fact", "events": [e["id"] for e in evs][:1], "at": f"{k}:00"}
                for k in (1, 2)]


S = {"rate": 22.0, "target_sec": 600.0, "hook_note": "", "extra": "", "humor": "light", "quotes": True, "ending_note": "",
     "start_sec": 0.0}
THEME = {"keep": [], "reveal": {"event": "E011", "why": "真相"}, "cold_open": {"event": "E009"}, "structure": "film",
         "thesis": "t", "angle": "a", "eras": {"past": [], "imagined": []}}


def run(overview, storyline=STORY, brief=BRIEF):
    rows = rows_for(12, imp={3: 3, 6: 3, 9: 3, 11: 3})
    w = Recorder([beat("B1", "cold_open", ["E009"], 2), beat("B2", "story", ["E001", "E002", "E003"], 6),
                  beat("B3", "turn", ["E010", "E011"], 4), beat("B4", "essay", [], 2)])
    s = dict(S, overview=overview)
    beats, lines = asyncio.run(T._write_lines(Ctx(), None, s, prep(storyline, brief), rows, {"characters": []}, dict(THEME), w, {}))
    return w, beats, lines


def test_overview_is_written_from_the_whole_film_with_the_full_storyline():
    w, beats, lines = run(True)
    assert w.plan["overview"] is True and w.plan["storyline"] == BRIEF
    assert [a["id"] for a in w.asked] == ["B1", "BO", "B2", "B3", "B4"]
    ov = w.asked[1]
    assert ov["storyline"] == STORY and ov["around"] == [] and "E011" not in ov["events"]
    assert "全片的重要时刻" in ov["material"] and "事件3" in ov["material"]
    assert ov["first_story"] is True                      # it opens the story: the 'from the beginning' bridge goes here
    story = {a["id"]: a for a in w.asked}
    assert story["B2"]["after_overview"] is True and story["B2"]["first_story"] is False
    assert story["B3"]["after_overview"] is False
    assert all(story[i]["overview_done"] and story[i]["storyline"] == BRIEF for i in ("B2", "B3"))
    mine = [ln for ln in lines if ln["beat"] == "BO"]
    assert [ln["role"] for ln in mine] == ["overview", "overview"]
    assert [ln["type"] for ln in mine] == ["fact", "fact"]  # no comment, no quoted line
    assert [ln["at"] for ln in mine] == [1800.0, 4800.0]    # any time of the film is allowed, unlike a story beat
    assert [b["id"] for b in beats][:2] == ["B1", "BO"]


def test_without_the_option_nothing_is_added():
    w, beats, lines = run(False, storyline="", brief="")
    assert w.plan["overview"] is False and w.plan["storyline"] == ""
    assert [a["id"] for a in w.asked] == ["B1", "B2", "B3", "B4"]
    assert not any(a["overview_done"] or a["after_overview"] for a in w.asked)
    assert all(ln["role"] != "overview" for ln in lines)


# ---------------------------------------------------------------------------------------------- the prompts
class Prompts(ThemeWriter):
    def __init__(self, answer):
        self.answer = answer
        self.user = ""

    async def ask_json(self, system, user, **_k):
        self.user = user
        return self.answer


def ask(answer, name, *a, **k):
    w = Prompts(answer)
    asyncio.run(getattr(w, name)(*a, **k))
    return w.user


def test_theme_and_plan_prompts_carry_the_storyline_only_when_there_is_one():
    rows = rows_for(4)
    with_story = ask({"themes": []}, "propose_themes", "场景", rows, "", 3, "", "", storyline=STORY)
    assert "阿明：健身教练" in with_story and "沿用故事线里的人物和译名" in with_story
    plain = ask({"themes": []}, "propose_themes", "场景", rows, "", 3, "", "")
    assert "故事线" not in plain and "字幕" not in plain
    subs = ask({"themes": []}, "propose_themes", "场景\n[00:01] 日语 ｜字幕：你好", rows, "", 3, "", "")
    assert "官方" in subs or "字幕" in subs

    plan = ask({"beats": []}, "plan_beats", dict(THEME), rows, "", 60, 10, storyline=BRIEF, overview=True)
    assert "阿明：健身教练" in plan and "整体介绍" in plan
    assert "整体介绍" not in ask({"beats": []}, "plan_beats", dict(THEME), rows, "", 60, 10)


def beat_prompt(role, **k):
    rows = rows_for(4)
    material = k.pop("material", "[00:10] 台词")
    return ask({"lines": []}, "write_beat", dict(THEME), beat("B1", role, ["E001"], 8), rows[:1], [], material, "", [], "light",
               True, first_story=k.pop("first_story", False), **k)


def test_beat_prompt_for_the_overview_hides_the_reveal_and_forbids_comment():
    p = beat_prompt("overview", storyline=STORY, first_story=True)
    assert "这一段是整体介绍" in p and "E011" in p and "不要讲穿" in p
    assert "type 一律写 fact" in p and "他先……后来……" in p       # the full storyline, synopsis included
    assert "整体介绍刚讲完" not in p and "不要再复述梗概" not in p


def test_story_beats_after_an_overview_do_not_retell_it():
    p = beat_prompt("story", storyline=BRIEF, overview_done=True, after_overview=True)
    assert "不要再复述梗概" in p and "整体介绍刚讲完" in p and "他先……后来……" not in p
    later = beat_prompt("story", storyline=BRIEF, overview_done=True)
    assert "不要再复述梗概" in later and "整体介绍刚讲完" not in later
    old = beat_prompt("story")
    assert "整体介绍" not in old and "故事线" not in old and "字幕" not in old


def test_quote_lines_follow_the_official_subtitle_when_the_material_has_one():
    p = beat_prompt("story", material="[00:10] S001 日语 ｜字幕：我不会放弃")
    assert "以这条字幕为准" in p
    assert "以这条字幕为准" not in beat_prompt("story")


# ---------------------------------------------------------------------------------------------- the check
class Tidy:
    def __init__(self):
        self.calls = []

    async def rewrite_lines(self, items, instruction):
        return {}

    async def verify_facts(self, items, window, cast, material):
        self.calls.append(([r["id"] for r in window], material))
        return {}


def test_the_overview_is_checked_against_the_storyline_and_not_the_whole_ledger():
    rows = rows_for(12, imp={3: 3, 6: 3, 9: 3, 11: 3})
    beats = [dict(beat("BO", "overview", ["E003", "E006", "E009"], 6)), dict(beat("B2", "story", ["E004", "E005"], 6))]
    lines = [{"id": "L001", "text": "阿明是个健身教练，一个人住。", "type": "fact", "beat": "BO", "events": ["E003"], "at": 300.0, "role": "overview"},
             {"id": "L002", "text": "后来他认识了一个新朋友。", "type": "fact", "beat": "B2", "events": ["E004"], "at": 400.0, "role": ""}]
    w = Tidy()
    s = dict(S, overview=True)
    asyncio.run(T._tidy(Ctx(), s, lines, rows, {"characters": []}, w, {}, prep(STORY, BRIEF), beats))
    by_first = {tuple(c[0]): c for c in w.calls}
    ov = by_first[("E003", "E006", "E009")]
    assert STORY in ov[1]
    story_call = next(c for c in w.calls if "E004" in c[0])
    assert STORY not in story_call[1]
