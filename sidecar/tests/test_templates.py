"""Offline tests for 模板: storage, validation, saving a clip's filters, applying through a fake editor."""

import asyncio

import pytest

from aicut_agent import templates as tp


@pytest.fixture(autouse=True)
def tmp_templates(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_TEMPLATES_DIR", str(tmp_path))


class FakeEditor:
    def __init__(self, filters=None, tracks=3, duration=20.0, subs=("AI 字幕",)):
        self.calls = []
        self.filters = filters or []
        self.tracks, self.duration, self.subs = tracks, duration, subs

    async def __call__(self, method, params):
        self.calls.append((method, params))
        if method == "filter.list":
            return {"filters": self.filters}
        if method == "project.info":
            return {"tracks": self.tracks, "duration": {"sec": self.duration}, "position": {"sec": 4.0}}
        if method == "timeline.add_text":
            return {"uuid": "t-1"}
        if method == "subtitles.list":
            return {"tracks": [{"name": n} for n in self.subs]}
        return {}


def test_builtins_listed_and_user_template_overrides():
    names = {t["name"] for t in tp.list_templates()}
    assert {"复古回忆", "简约片头", "抖音黄字"} <= names
    tp.save("电影感", "effects", {"presets": [{"preset": "warm"}]}, "我的")
    mine = tp.get("电影感")
    assert not mine["builtin"] and mine["data"]["presets"][0]["preset"] == "warm"
    tp.delete("电影感")
    assert tp.get("电影感")["builtin"]
    with pytest.raises(tp.TemplateError):
        tp.delete("电影感")  # built-in


def test_validation():
    with pytest.raises(tp.TemplateError):
        tp.save("x", "effects", {"presets": [{"preset": "nope"}]})
    with pytest.raises(tp.TemplateError):
        tp.save("x", "effects", {})
    with pytest.raises(tp.TemplateError):
        tp.save("x", "title", {"text": " "})
    with pytest.raises(tp.TemplateError):
        tp.save("  ", "subtitle_style", {})


def test_save_from_clip_keeps_the_look_not_the_clip():
    ed = FakeEditor(filters=[
        {"index": 0, "id": "sepia", "service": "sepia", "properties": {"u": "75", "v": "150", "in": "0", "out": "99",
                                                                     "mlt_service": "sepia", "shotcut:filter": "sepia"}},
        {"index": 1, "service": "frei0r.glow", "disabled": True, "properties": {"0": "0.5"}},
        {"index": 2, "service": "frei0r.vignette", "properties": {"aspect": "0.5", "_hidden": "1"}}])
    t = asyncio.run(tp.save_from_clip(ed, "老照片", uuid="u1"))
    assert t["data"]["filters"] == [{"properties": {"u": "75", "v": "150"}, "id": "sepia"},
                                    {"properties": {"aspect": "0.5"}, "service": "frei0r.vignette"}]
    asyncio.run(tp.apply(ed, "老照片", uuids=["a", "b"]))
    method, params = ed.calls[-1]
    assert method == "edit.batch" and len(params["calls"]) == 4
    assert params["calls"][0]["params"]["uuid"] == "a" and params["calls"][0]["params"]["id"] == "sepia"
    with pytest.raises(tp.TemplateError):
        asyncio.run(tp.save_from_clip(FakeEditor(), "空", uuid="u2"))


def test_apply_title_at_end_and_subtitle_style():
    ed = FakeEditor()
    r = asyncio.run(tp.apply(ed, "感谢观看片尾"))
    assert r["start_sec"] == 17.0 and r["text"] == "感谢观看"
    add = next(p for m, p in ed.calls if m == "timeline.add_text")
    assert add["duration_sec"] == 3.0 and "size" not in add and add["color"] == "#ffffffff"
    assert any(m == "edit.batch" for m, _ in ed.calls)  # the slide-in animation
    r = asyncio.run(tp.apply(ed, "简约片头", title="我们的旅行"))
    assert r["text"] == "我们的旅行" and r["start_sec"] == 0.0
    r = asyncio.run(tp.apply(ed, "抖音黄字"))
    assert r["subtitle_track"] == "AI 字幕"
    burn = next(p for m, p in ed.calls if m == "subtitles.burn_in")
    assert burn["color"] == "#ffffd400" and burn["name"] == "AI 字幕"
    with pytest.raises(tp.TemplateError):
        asyncio.run(tp.apply(FakeEditor(subs=()), "抖音黄字"))
    with pytest.raises(tp.TemplateError):
        asyncio.run(tp.apply(ed, "复古回忆"))  # no target
