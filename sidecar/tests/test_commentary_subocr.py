"""The hard subtitles read as text (commentary/subocr.py): off = the old flow; on = Chinese subtitles next to the transcript."""
import asyncio
import json

import pytest

from aicut_agent.commentary import pipeline as P
from aicut_agent.commentary import scenes as SC
from aicut_agent.commentary import subocr as S
from aicut_agent.commentary import visuals as VIS
from aicut_agent.commentary.writer import Writer
from aicut_agent.config import Config


def run(coro):
    return asyncio.run(coro)


def seg(start, end, text):
    return {"start": float(start), "end": float(end), "text": text}


# --- the option -------------------------------------------------------------------------------------------------------

def test_off_by_default_and_the_run_parameter_wins(tmp_path):
    cfg = Config(tmp_path / "none.toml")                                           # the shipped defaults, not this machine's settings
    assert S.enabled(cfg) is False and S.enabled(cfg, True) is True
    assert P._settings({"source": "x.mp4"}, cfg)["subtitle_ocr"] is False
    assert P._settings({"source": "x.mp4", "subtitle_ocr": True}, cfg)["subtitle_ocr"] is True


def test_the_settings_dialog_gets_it_from_the_schema(tmp_path):
    sec = next(s for s in Config(tmp_path / "none.toml").schema()["sections"] if s["id"] == "commentary")
    f = next(x for x in sec["fields"] if x["key"] == "subtitle_ocr")
    assert f["type"] == "bool" and f["value"] in (False, 0, "0", "false")


# --- reading the strip ----------------------------------------------------------------------------------------------------

def test_the_band_is_cut_a_little_wider_and_never_thinner_than_the_minimum():
    f = S.crop_filter([0.863, 0.941])
    assert "crop=iw:ih*0.1020:0:ih*0.8510" in f and f.endswith("tile=1x15") and "fps=1/2" in f
    thin = S.crop_filter([0.90, 0.92])
    h = float(thin.split("crop=iw:ih*")[1].split(":")[0])
    assert h >= S.MIN_BAND_H - 1e-6
    assert "ih*1.0" not in S.crop_filter([0.99, 1.0])                                  # stays inside the frame


def test_the_answer_is_cut_or_padded_to_one_line_per_sample():
    assert S.parse_lines({"lines": ["a", " b  c "]}) == ["a", "b c"] + [""] * 13
    assert len(S.parse_lines({"lines": ["x"] * 40})) == 15
    assert S.parse_lines("kaputt") == [""] * 15


def test_samples_become_subtitle_events():
    samples = [(100, ""), (102, "真的特别后悔"), (104, "真的特别后悔"), (106, ""), (108, "[画面] 加油！"), (110, "杏"),
               (112, "那天晚上 我把她带到我家里就好了"), (114, "那天晚上 我把她带到我家里就好了！"), (120, "□□")]
    evs = S.events_from_samples(samples)
    assert [(e["start"], e["end"], e["text"], e["screen"]) for e in evs] == [
        (102, 106, "真的特别后悔", False), (108, 110, "加油！", True),
        (112, 116, "那天晚上 我把她带到我家里就好了！", False)]                     # "杏" (1 char) and "□□" are noise


# --- combining with the transcript -----------------------------------------------------------------------------------------

def test_a_subtitle_on_a_transcript_line_is_attached_the_rest_become_z_items():
    segments = [seg(100, 103, "すげー後悔して"), seg(110, 112, "草上県"), seg(200, 230, "一行很长的识别")]
    events = [
        {"start": 100.5, "end": 104.5, "text": "真的特别后悔", "screen": False},
        {"start": 110.0, "end": 113.0, "text": "我可一直都很信任您的 草壁警部", "screen": False},
        {"start": 150.0, "end": 152.0, "text": "Whisper 没听到的一句", "screen": False},      # nothing near it
        {"start": 153.0, "end": 155.0, "text": "紧接着的下一句", "screen": False},          # joins the one before
        {"start": 210.0, "end": 212.0, "text": "在很长的一行下面", "screen": False},         # the line is 30 s: no attach
        {"start": 300.0, "end": 303.0, "text": "加油！", "screen": True},
    ]
    subs = S.attach(segments, events)
    assert segments[0]["zh"] == "真的特别后悔" and segments[1]["zh"] == "我可一直都很信任您的 草壁警部"
    assert "zh" not in segments[2]
    assert [(z["id"], z["text"], z["screen"]) for z in subs] == [
        ("Z001", "Whisper 没听到的一句 / 紧接着的下一句", False), ("Z002", "在很长的一行下面", False), ("Z003", "加油！", True)]
    assert subs[0]["start"] == 150.0 and subs[0]["end"] == 155.0 and subs[0]["kind"] == "sub" and subs[0]["important"]


def test_a_stretch_of_subtitles_is_cut_into_items_of_at_most_twelve_seconds():
    loose = [{"start": 100.0 + 2 * k, "end": 102.0 + 2 * k, "text": f"第{k}句", "screen": False} for k in range(10)]
    out = S.blocks(loose)
    assert len(out) == 2 and all(z["end"] - z["start"] <= S.BLOCK_MAX for z in out)
    assert out[0]["text"].startswith("第0句 / 第1句") and out[1]["id"] == "Z002"


def test_subtitles_count_as_speech_when_wordless_stretches_are_searched():
    segments = [seg(0, 5, "a"), seg(400, 405, "b")]
    events = [{"start": float(t), "end": t + 2.0, "text": "字幕", "screen": False} for t in range(20, 380, 4)]
    events.append({"start": 100.0, "end": 103.0, "text": "标题", "screen": True})
    assert VIS.find_gaps(segments, 0, 405, []) != []                              # without: one long wordless stretch
    marks = S.speech_marks(segments, events)
    assert all(g[1] <= 20.5 or g[0] >= 377.5 for g in VIS.find_gaps(marks, 0, 405, []))   # with: nothing wordless between 20 s and 378 s
    assert len(marks) == 2 + len(events) - 1                                      # screen text is not speech


# --- what the writers read ---------------------------------------------------------------------------------------------------

def make_scenes(segments):
    tokens = SC.build_tokens(segments)
    return SC.build_scenes(segments, tokens)


def test_the_scene_text_shows_the_subtitle_beside_the_line_and_the_z_items():
    segments = [seg(10, 12, "すげー後悔して")]
    plain = SC.scene_text(make_scenes(segments), segments)
    assert plain == "S001 [00:10-00:12]\n  00:10 すげー後悔して"                      # no subtitle: the old text, character for character
    segments[0]["zh"] = "真的特别后悔"
    subs = [{"id": "Z001", "start": 20.0, "end": 31.0, "text": "漏掉的一句", "important": True, "kind": "sub", "screen": False},
            {"id": "Z002", "start": 32.0, "end": 35.0, "text": "加油！", "important": True, "kind": "sub", "screen": True}]
    scenes = make_scenes(segments)
    text = SC.scene_text(scenes, segments, visuals=VIS.for_scenes(subs, scenes))
    assert "  00:10 すげー後悔して ｜字幕：真的特别后悔" in text
    assert "  00:20 [字幕 Z001 · 11 秒] 漏掉的一句" in text and "  00:32 [画面文字 Z002 · 3 秒] 加油！" in text
    assert SC.has_subtitles(text) and not SC.has_subtitles(plain)
    assert SC.sub_note(plain) == "" and "以字幕为准" in SC.sub_note(text)


@pytest.mark.parametrize("anchor,want", [("Z003", "Z003"), ("[字幕 Z003]", "Z003"), ("[画面文字 Z003]", "Z003"), ("V012", "V012"),
                                         ("[画面 V012]", "V012"), ("画面V012", "V012"), ("すげー後悔して", "すげー後悔して")])
def test_an_anchor_that_names_an_item(anchor, want):
    assert VIS.item_key(anchor) == want


def test_the_dialogue_the_review_reads_carries_the_subtitle():
    segs = [{**seg(1, 3, "すげー後悔して"), "zh": "真的特别后悔"}, seg(4, 6, "うん")]
    assert P._dialogue_at(segs, 0, 10) == "すげー後悔して〔字幕：真的特别后悔〕 / うん"


class Capture(Writer):
    def __init__(self):
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"lines": [], "events": []}


def act_prompt(scenes_text):
    w = Capture()
    act = {"act": 1, "title": "建置", "lines": 40, "first_scene": "S001", "last_scene": "S009"}
    s = {"kind": "film", "mode": "story", "hook_style": "auto"}
    run(w.act_lines(act, scenes_text, {"characters": [], "events": [], "theme": ""}, s, False, False, []))
    return w.prompts[0]


def test_the_writers_are_told_about_subtitles_only_when_the_text_has_them():
    old = act_prompt("S001 [00:10-00:12]\n  00:10 すげー後悔して")
    new = act_prompt("S001 [00:10-00:12]\n  00:10 すげー後悔して ｜字幕：真的特别后悔")
    assert "字幕与锚点" not in old and "字幕" not in old
    assert "字幕与锚点" in new and "Z012" in new and "subtitle 直接用这条字幕" in new.replace("，", " ").replace("：", " ") or "直接用这条字幕" in new

    w = Capture()
    run(w.extract_events("S001 [00:10-00:12]\n  00:10 すげー後悔して", [], ""))
    run(w.extract_events("S001 [00:10-00:12]\n  00:10 すげー後悔して ｜字幕：真的特别后悔", [], ""))
    assert "说明：台词行后面" not in w.prompts[0] and "说明：台词行后面" in w.prompts[1]


# --- the whole run, with a fake model and a fake ffmpeg --------------------------------------------------------------------------

class OcrWriter:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    async def ask_json(self, system, user, **kw):
        self.calls += 1
        if self.fail:
            raise RuntimeError("接口断了")
        lines = [""] * 15
        lines[1] = "真的特别后悔"
        lines[2] = "真的特别后悔"
        lines[8] = "漏掉的一句"
        return {"lines": lines}


def fake_sheet(monkeypatch):
    async def sheet_image(cfg, src, start, dur, band):
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(S, "sheet_image", sheet_image)

    async def nosleep(_):
        return None

    monkeypatch.setattr(S.asyncio, "sleep", nosleep)


def test_a_run_reads_attaches_caches_and_counts(monkeypatch, tmp_path):
    fake_sheet(monkeypatch)
    segments = [seg(2, 5, "すげー後悔して")]
    w = OcrWriter()
    out = run(S.run(Config(), w, "film.mp4", [0.86, 0.94], 0.0, 60.0, tmp_path, {"k": 1}, None, segments))
    assert w.calls == 2                                                            # 60 s = two sheets of 15 samples
    assert segments[0]["zh"] == "真的特别后悔"                                         # 2-6 s: attached
    # the fake model sees the same two subtitles on both sheets: the first one of the first sheet is on the transcript line,
    # the other three fall on no line
    assert [z["text"] for z in out["subs"]] == ["漏掉的一句", "真的特别后悔", "漏掉的一句"] and out["stats"]["failed"] == 0
    assert out["stats"]["events"] == 4 and out["stats"]["attached"] == 1
    # a second run (same key) reads nothing again
    again = run(S.run(Config(), w, "film.mp4", [0.86, 0.94], 0.0, 60.0, tmp_path, {"k": 1}, None, [seg(2, 5, "すげー後悔して")]))
    assert w.calls == 2 and again["stats"]["reused"] == 2
    # another source / band: asked again
    run(S.run(Config(), w, "film.mp4", [0.80, 0.90], 0.0, 60.0, tmp_path, {"k": 1}, None, [seg(2, 5, "x")]))
    assert w.calls == 4


def test_when_most_sheets_fail_the_subtitles_are_not_used(monkeypatch, tmp_path):
    fake_sheet(monkeypatch)
    segments = [seg(2, 5, "すげー後悔して")]
    out = run(S.run(Config(), OcrWriter(fail=True), "film.mp4", [0.86, 0.94], 0.0, 60.0, tmp_path, {}, None, segments))
    assert out["subs"] == [] and "不使用字幕" in out["stats"]["error"] and "zh" not in segments[0]
    assert out["marks"] == segments                                                # the transcript alone, as without the option


def test_subtitles_inside_excluded_ranges_do_not_get_into_the_story(monkeypatch, tmp_path):
    """An episode's opening song and "previously on" are cut out of the commentary; their lyrics must not come back as subtitles."""
    fake_sheet(monkeypatch)
    asked = []

    class W(OcrWriter):
        async def ask_json(self, system, user, **kw):
            asked.append(1)
            return await super().ask_json(system, user, **kw)

    segments = [seg(100, 103, "x")]
    out = run(S.run(Config(), W(), "film.mp4", [0.86, 0.94], 0.0, 90.0, tmp_path, {}, None, segments, excluded=[(0.0, 40.0)]))
    assert len(asked) == 2                                                          # the sheet 0-30 s lies inside: not read
    assert all(z["start"] >= 40.0 for z in out["subs"]) and all(m["start"] >= 40.0 or m in segments for m in out["marks"])
