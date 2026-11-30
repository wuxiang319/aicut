"""The series cast registry (cast.py): looks per person, labels that are not people, the IMDb title; and the previous
episode's own results for the 前情承接 (episode.py)."""

import json

from aicut_agent.commentary import cast, episode


def _registry(tmp_path, people, **extra):
    p = tmp_path / cast.FILE
    p.write_text(json.dumps({"people": people, **extra}, ensure_ascii=False), encoding="utf-8")
    reg = cast.CastRegistry(p)
    assert reg.load()
    return reg


def test_labels_registered_as_people_are_dropped(tmp_path):
    reg = _registry(tmp_path, [{"name": "金鹤柱", "orig": "김학주", "note": "前清扫王"},
                               {"name": "刺青男子", "orig": "", "note": "前清扫王"},
                               {"name": "姜母", "orig": "姜母", "note": "姜在熙母亲"}])
    assert reg.names() == ["金鹤柱", "姜母"] and reg.dropped == ["刺青男子"]
    assert reg.add([{"name": "黑衣人", "note": "跟踪者"}]) == 0
    assert reg.add([{"name": "白高珍", "orig": "백고진", "note": "女警"}]) == 1


def test_looks_are_updated_per_episode_and_shown(tmp_path):
    reg = _registry(tmp_path, [{"name": "姜在熙", "orig": "강재희", "note": "下士"}], imdb={"id": "tt33320428"})
    n = reg.update_looks([{"name": "姜在熙", "look": "短发，黑西装"}, {"name": "无人", "look": "x"}], 2)
    assert n == 1 and reg.people[0]["look"] == "短发，黑西装" and reg.people[0]["look_ep"] == 2
    # found by the original name when the storyline spelled the Chinese name differently
    reg.update_looks([{"name": "姜再熙", "orig": "강재희", "look": "长发，病号服"}], 9)
    assert reg.people[0]["look"] == "长发，病号服"
    assert "辨认：长发，病号服" in reg.as_text()
    reg.save()
    again = cast.CastRegistry(reg.path)
    again.load()
    assert again.imdb == {"id": "tt33320428"} and again.people[0]["look_ep"] == 9


def test_prev_results_prefer_the_named_descriptions(tmp_path):
    (tmp_path / "visual_gaps.json").write_text(json.dumps({"_key": {}, "value": [
        {"id": "V090", "start": 3400.0, "end": 3410.0, "text": "短发女子倒地", "important": True}]}, ensure_ascii=False),
        encoding="utf-8")
    (tmp_path / "visual_gaps_named.json").write_text(json.dumps([
        {"id": "V001", "start": 100.0, "end": 110.0, "text": "姜在熙进门", "important": True},
        {"id": "V090", "start": 3400.0, "end": 3410.0, "text": "姜在熙倒地，〔F07:黑衣男子〕逃走", "important": True}],
        ensure_ascii=False), encoding="utf-8")
    (tmp_path / "story.json").write_text(json.dumps({"_key": {}, "value": [
        {"id": "E001", "start": 200.0, "text": "早先的事"},
        {"id": "E090", "start": 3405.0, "text": "姜在熙用后背挡住狙击激光保护尹伊俊"}]}, ensure_ascii=False), encoding="utf-8")
    vis, evs = episode.prev_results(tmp_path, 3300.0, 3500.0)
    assert [v["id"] for v in vis] == ["PV090"] and vis[0]["text"] == "姜在熙倒地，黑衣男子逃走"
    assert evs == [{"start": 3405.0, "text": "姜在熙用后背挡住狙击激光保护尹伊俊"}]


def test_prev_episode_text_has_the_pictures_and_events():
    segs = [{"start": 3390.0, "end": 3393.0, "text": "안 돼!"}, {"start": 3420.0, "end": 3424.0, "text": "희준 씨…"}]
    prev = episode.PrevEpisode("10.mp4", segs, 3430.0, [], visuals=[
        {"id": "PV090", "start": 3400.0, "end": 3410.0, "text": "姜在熙扑倒尹伊俊", "important": True}],
        events=[{"start": 3405.0, "text": "姜在熙中弹"}])
    out = prev.text()
    assert "[画面 PV090" in out and "姜在熙扑倒尹伊俊" in out and "안 돼!" in out
    assert "整理好的剧情" in out and "姜在熙中弹" in out
    bare = episode.PrevEpisode("10.mp4", segs, 3430.0, [])
    assert "整理好的剧情" not in bare.text() and "안 돼!" in bare.text()
