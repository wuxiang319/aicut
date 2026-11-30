"""Exporting the MP4 on the GPU (NVENC) first, on the CPU when there is none or the encoder cannot be opened - pipelines.py."""
import asyncio
from pathlib import Path

import pytest

from aicut_agent import pipelines
from aicut_agent.commentary import series


class Ctx:
    def progress(self, *a, **k):
        pass


class Sc:
    """Shotcut: export.start gives jobs 1, 2, ...; `plan[job]` is the list of states export.status reports for it, in order
    (the last one repeats)."""

    def __init__(self, plan):
        self.plan, self.started, self.n = plan, [], 0
        self.polls: dict[int, int] = {}

    async def call(self, method, params=None, **kw):
        params = params if params is not None else kw
        if method == "export.start":
            self.n += 1
            self.started.append(dict(params))
            return {"job": self.n}
        if method == "export.status":
            job = kw.get("job", (params or {}).get("job"))
            k = self.polls.get(job, 0)
            self.polls[job] = k + 1
            states = self.plan.get(job) or [{"state": "running", "percent": 1}]
            st = states[min(k, len(states) - 1)]
            return {"job": job, "path": "x.mp4", "size_bytes": 5 * 1024 * 1024, "percent": 0, **st}
        raise AssertionError(method)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(pipelines, "GPU_PROBE_SEC", 2.0)
    pipelines._gpu_jobs.clear()
    yield
    pipelines._gpu_jobs.clear()


@pytest.fixture
def nvidia(monkeypatch):
    monkeypatch.setattr(pipelines.shutil, "which", lambda name: "C:/nvidia-smi.exe" if name == "nvidia-smi" else None)


@pytest.fixture
def no_nvidia(monkeypatch):
    monkeypatch.setattr(pipelines.shutil, "which", lambda name: None)


class Cfg:
    def __init__(self, export_gpu):
        self.v = export_gpu

    def get(self, section, key):
        return self.v if (section, key) == ("commentary", "export_gpu") else None


def run(coro):
    return asyncio.run(coro)


def test_with_an_nvidia_gpu_the_export_goes_to_nvenc(nvidia, tmp_path):
    sc = Sc({1: [{"state": "running", "percent": 3}]})
    job = run(pipelines.start_export(sc, tmp_path / "a.mp4"))
    assert job == 1 and len(sc.started) == 1
    p = sc.started[0]
    assert p["vcodec"] == "h264_nvenc" and p["kind"] == "video" and p["options"] == {"rc": "vbr", "cq": 24, "preset": "p5"}
    assert "crf" not in p                                          # x264's quality setting means nothing to NVENC
    assert 1 in pipelines._gpu_jobs


def test_when_the_gpu_encoder_cannot_be_opened_the_cpu_renders_it(nvidia, tmp_path):
    sc = Sc({1: [{"state": "running", "percent": 0}, {"state": "failed", "log": "Cannot load nvcuda.dll"}]})
    job = run(pipelines.start_export(sc, tmp_path / "a.mp4"))
    assert job == 2 and len(sc.started) == 2
    assert "vcodec" not in sc.started[1] and sc.started[1]["path"].endswith("a.mp4")      # Shotcut's own default: x264
    assert pipelines._gpu_jobs == {}


def test_a_gpu_render_that_fails_later_is_done_again_on_the_cpu(nvidia, tmp_path):
    sc = Sc({1: [{"state": "running", "percent": 5}, {"state": "failed", "log": "driver reset"}],
             2: [{"state": "running", "percent": 40}, {"state": "done"}]})
    path, line = run(pipelines.export_result(Ctx(), sc, tmp_path / "a.mp4", 90, 100))
    assert path == "x.mp4" and "改用" not in line and "GPU 失败后重做" in line
    assert [("vcodec" in p) for p in sc.started] == [True, False]


def test_a_gpu_render_that_works_is_reported_as_gpu(nvidia, tmp_path):
    sc = Sc({1: [{"state": "running", "percent": 5}, {"state": "done"}]})
    path, line = run(pipelines.export_result(Ctx(), sc, tmp_path / "a.mp4", 90, 100))
    assert path == "x.mp4" and "GPU（NVENC）" in line and len(sc.started) == 1


def test_without_an_nvidia_gpu_nothing_changes(no_nvidia, tmp_path):
    sc = Sc({})
    assert run(pipelines.start_export(sc, tmp_path / "a.mp4")) == 1
    assert sc.started == [{"path": str(tmp_path / "a.mp4"), "kind": "video"}]       # exactly what was sent before
    assert pipelines._gpu_jobs == {}


def test_the_setting_can_switch_the_gpu_off(nvidia, tmp_path):
    sc = Sc({})
    run(pipelines.start_export(sc, tmp_path / "a.mp4", Cfg(False)))
    assert "vcodec" not in sc.started[0]
    sc = Sc({})
    run(pipelines.start_export(sc, tmp_path / "a.mp4", Cfg(True)))
    assert sc.started[0]["vcodec"] == "h264_nvenc"
    assert pipelines.gpu_export_wanted(Cfg(None)) is True               # not set: on


def test_export_video_auto_uses_the_gpu_and_keeps_x264s_crf_for_the_fallback(nvidia, tmp_path, monkeypatch):
    monkeypatch.setattr(pipelines, "_require_timeline", lambda sc: asyncio.sleep(0))
    sc = Sc({1: [{"state": "running", "percent": 0}, {"state": "failed", "log": "x"}], 2: [{"state": "done"}]})
    res = run(pipelines.export_video(Ctx(), None, sc, path=str(tmp_path / "a.mp4"), vcodec="auto", crf=18, width=1280, height=720))
    assert sc.started[0]["vcodec"] == "h264_nvenc" and "crf" not in sc.started[0] and sc.started[0]["width"] == 1280
    assert "vcodec" not in sc.started[1] and sc.started[1]["crf"] == 18 and sc.started[1]["height"] == 720
    assert "CPU（x264）" in res["summary"]


def test_export_video_with_a_codec_of_its_own_is_left_alone(nvidia, tmp_path, monkeypatch):
    monkeypatch.setattr(pipelines, "_require_timeline", lambda sc: asyncio.sleep(0))
    sc = Sc({1: [{"state": "done"}]})
    res = run(pipelines.export_video(Ctx(), None, sc, path=str(tmp_path / "a.mp4"), vcodec="libx264", crf=22))
    assert sc.started == [{"path": str(tmp_path / "a.mp4"), "kind": "video", "vcodec": "libx264", "crf": 22}]
    assert "libx264" in res["summary"]


def test_an_episode_rendered_in_the_background_is_done_again_on_the_cpu_when_the_gpu_fails(nvidia, tmp_path):
    sc = Sc({1: [{"state": "running", "percent": 5}, {"state": "failed", "log": "x"}], 2: [{"state": "done"}]})
    job = run(pipelines.start_export(sc, tmp_path / "e1.mp4"))
    row = {"label": "第1集"}
    pending = [{"row": row, "job": job}]
    run(series._poll_exports(Ctx(), sc, pending, wait=True))
    assert row["state"] == "done" and pending == [] and len(sc.started) == 2 and "vcodec" not in sc.started[1]
