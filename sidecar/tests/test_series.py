"""剧集解说 batch: episode order, chaining (前情承接 + names), skipping, failures; the export step."""

import asyncio
import json

import pytest

from aicut_agent import pipelines
from aicut_agent.commentary import series


@pytest.mark.parametrize("name,num", [
    ("Show.S01E03.1080p.WEB-DL.x264.mkv", 3), ("漫长的季节.第12集.mp4", 12), ("EP07.mp4", 7),
    ("Ep 2 [4K].mkv", 2), ("show 05 1080p.mp4", 5), ("Movie.2023.mkv", None), ("第1话.mp4", 1),
])
def test_episode_number(name, num):
    assert series.episode_number(name) == num


def test_collect_episodes_orders_and_skips_our_output(tmp_path):
    for n in ("第10集.mp4", "第2集.mp4", "第1集.mkv", "第1集-解说.mp4", "notes.txt"):
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "第1集.aicut解说").mkdir()
    eps = series.collect_episodes([str(tmp_path), str(tmp_path / "第2集.mp4")])  # duplicate given twice
    assert [p.name for p in eps] == ["第1集.mkv", "第2集.mp4", "第10集.mp4"]
    with pytest.raises(FileNotFoundError):
        series.collect_episodes([str(tmp_path / "nope.mp4")])


def _fake_run(tmp_path, monkeypatch, fail=()):
    calls = []

    async def fake_commentary(ctx, cfg, sc, **p):
        calls.append(p)
        ctx.progress(50, "半路")
        src = series.Path(p["source"])
        if src.name in fail:
            raise RuntimeError("台词太少")
        work = src.parent / f"{src.stem}.aicut解说"
        work.mkdir(exist_ok=True)
        (work / "dossier.json").write_text(json.dumps({"characters": [
            {"name": f"人物{src.stem}", "orig": "X", "note": "主角"}]}, ensure_ascii=False), encoding="utf-8")
        video = series.output_video(src)
        video.write_bytes(b"mp4")
        return {"video": str(video), "project": str(work / "a.mlt"), "duration_sec": 480}

    monkeypatch.setattr(series, "make_commentary", fake_commentary)
    return calls


class Ctx:
    def __init__(self):
        self.seen = []

    def progress(self, value, message=None):
        self.seen.append((round(value, 1), message))


def test_series_chains_episodes_and_ends_each_with_its_video(tmp_path, monkeypatch):
    for n in ("E01.mp4", "E02.mp4", "E03.mp4"):
        (tmp_path / n).write_bytes(b"x")
    calls = _fake_run(tmp_path, monkeypatch)
    ctx = Ctx()
    res = asyncio.run(series.make_series(ctx, None, None, episodes=[str(tmp_path)], title="漫长的季节",
                                         prev_source="", target_minutes=8, force=False))
    assert res["done"] == 3 and res["failed"] == 0 and len(res["videos"]) == 3
    assert [c["prev_source"] for c in calls] == ["", str(tmp_path / "E01.mp4"), str(tmp_path / "E02.mp4")]
    assert [c["finale"] for c in calls] == [False, False, True]
    assert [c["force"] for c in calls] == [False, True, True]
    assert all(c["kind"] == "recap" and c["export"] and c["target_minutes"] == 8 for c in calls)
    assert [c["title"] for c in calls] == ["漫长的季节 第1集", "漫长的季节 第2集", "漫长的季节 第3集"]
    assert calls[0]["series_cast"] == "" and "人物E01" in calls[1]["series_cast"]
    assert "人物E01" in calls[2]["series_cast"] and "人物E02" in calls[2]["series_cast"]
    # progress: episode 2 half way = (1 + 0.5) / 3
    assert (50.0, "第 2/3 集（第2集）：半路") in ctx.seen


def test_series_skips_done_and_goes_on_after_a_failure(tmp_path, monkeypatch):
    for n in ("E01.mp4", "E02.mp4", "E03.mp4"):
        (tmp_path / n).write_bytes(b"x")
    series.output_video(tmp_path / "E01.mp4").write_bytes(b"old")
    calls = _fake_run(tmp_path, monkeypatch, fail={"E02.mp4"})
    res = asyncio.run(series.make_series(Ctx(), None, None, episodes=[str(tmp_path)], finale_last=False))
    assert [r["state"] for r in res["episodes"]] == ["skipped", "failed", "done"]
    assert [series.Path(c["source"]).name for c in calls] == ["E02.mp4", "E03.mp4"]
    assert calls[1]["prev_source"] == str(tmp_path / "E02.mp4")  # still recaps the failed one
    assert not any(c["finale"] for c in calls)
    assert "失败 1 集" in res["summary"] and "台词太少" in res["summary"] and "跳过 1 集" in res["summary"]


def test_series_rejects_a_missing_previous_episode(tmp_path, monkeypatch):
    (tmp_path / "E05.mp4").write_bytes(b"x")
    _fake_run(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError):
        asyncio.run(series.make_series(Ctx(), None, None, episodes=[str(tmp_path)], prev_source=str(tmp_path / "E04.mp4")))


def test_failed_export_does_not_fail_the_generation(tmp_path):
    class Sc:
        async def call(self, method, params=None, **kw):
            if method == "export.start":
                return {"job": 1}
            return {"state": "failed", "log": "encoder error"}

    path, line = asyncio.run(pipelines.export_result(Ctx(), Sc(), tmp_path / "a.mp4", 90, 100))
    assert path is None and "导出成片失败" in line and "encoder error" in line


def test_export_result_reports_the_file(tmp_path):
    class Sc:
        async def call(self, method, params=None, **kw):
            if method == "export.start":
                assert params["path"].endswith("a.mp4") and params["kind"] == "video"
                return {"job": 7}
            return {"state": "done", "path": str(tmp_path / "a.mp4"), "size_bytes": 3 * 1024 * 1024}

    path, line = asyncio.run(pipelines.export_result(Ctx(), Sc(), tmp_path / "a.mp4", 90, 100))
    assert path.endswith("a.mp4") and "3.0 MB" in line
