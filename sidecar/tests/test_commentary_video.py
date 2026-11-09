"""The video model option (commentary/video.py): off = the old behaviour, on = video where it helps and the old reading
wherever the video model fails."""
import asyncio
import subprocess

import pytest

from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.commentary import story as story_lib
from aicut_agent.commentary import video as V
from aicut_agent.commentary import visuals as VIS
from aicut_agent.commentary import pipeline as P
from aicut_agent.commentary.writer import LlmError, Writer
from aicut_agent.config import Config


def run(coro):
    return asyncio.run(coro)


# --- the setting -------------------------------------------------------------------------------------------------

class Cfg:
    def __init__(self, on):
        self.on = on

    def get(self, section, key):
        return {"video_model": self.on, "video_concurrency": 4}.get(key)


def test_the_option_is_off_by_default_and_the_run_parameter_wins(tmp_path):
    assert V.enabled(Cfg(False)) is False and V.enabled(Cfg(True)) is True
    assert V.enabled(Cfg(False), True) is True and V.enabled(Cfg(True), False) is False
    cfg = Config(tmp_path / "none.toml")                                           # the shipped defaults, not this machine's settings
    assert P._settings({"source": "x.mp4"}, cfg)["video_model"] is False
    assert P._settings({"source": "x.mp4", "video_model": True}, cfg)["video_model"] is True


def test_the_settings_dialog_gets_the_option_from_the_schema(tmp_path):
    sec = next(s for s in Config(tmp_path / "none.toml").schema()["sections"] if s["id"] == "commentary")
    f = {x["key"]: x for x in sec["fields"]}
    assert f["video_model"]["type"] == "bool" and f["video_model"]["value"] in (False, 0, "0", "false")
    assert f["video_model_name"]["value"].startswith("nvidia/nemotron")


def test_the_clock_text():
    assert V.clock(4760.4) == "01:19:20" and V.clock(0) == "00:00:00" and V.clock(-3) == "00:00:00"


# --- the seer: counts, falls back, gives up --------------------------------------------------------------------------

class W:
    video_model = "video-x"


def test_the_seer_switches_off_after_three_failures_in_a_row(monkeypatch):
    async def fake_clip(cfg, src, start, dur):
        return "data:video/mp4;base64,AAAA"

    monkeypatch.setattr(V, "clip", fake_clip)
    seer = V.Seer(Cfg(True), W(), "film.mp4")

    async def bad(url):
        raise LlmError("接口断了")

    async def good(url):
        return "ok"

    async def go():
        for _ in range(2):
            with pytest.raises(LlmError):
                await seer.run("x", 0, 5, bad)
        assert await seer.run("x", 0, 5, good) == "ok"       # a success resets the count
        for _ in range(3):
            with pytest.raises(LlmError):
                await seer.run("x", 0, 5, bad)
        assert seer.disabled and not seer.usable
        with pytest.raises(V.VideoError):
            await seer.run("x", 0, 5, good)                   # no more calls once switched off

    run(go())
    rep = seer.report()
    assert rep["calls"] == 6 and rep["ok"] == 1 and rep["failed"] == 5 and rep["disabled"] is True
    assert rep["model"] == "video-x"


def test_a_real_clip_is_small_and_has_the_clock(tmp_path):
    exe, env = find_ffmpeg(Config())
    src = tmp_path / "t.mp4"
    subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
                    "-t", "6", "-pix_fmt", "yuv420p", str(src)], check=True, env=env)
    url = run(V.clip(Config(), src, 1.0, 3.0))
    assert url.startswith("data:video/mp4;base64,") and len(url) < 400_000


# --- the writer: a video the gateway dropped is an error ---------------------------------------------------------------

def test_a_dropped_video_is_detected():
    w = Writer(Config())

    async def fake_ask_json(system, user, **kw):
        kw["usage"].update({"prompt_tokens": 75})
        return {"text": "您好，您尚未上传视频"}

    w.ask_json = fake_ask_json
    with pytest.raises(LlmError):
        run(w.ask_video_json("s", "q", "data:video/mp4;base64,AAAA"))

    async def real_ask_json(system, user, **kw):
        kw["usage"].update({"prompt_tokens": 4816})
        assert kw["model"] == w.video_model and kw["stream"] is False
        assert user[1]["type"] == "video_url"
        return {"text": "ok"}

    w.ask_json = real_ask_json
    assert run(w.ask_video_json("s", "q", "data:video/mp4;base64,AAAA")) == {"text": "ok"}


# --- the long sequences and the sudden windows ---------------------------------------------------------------------------

class FakeWriter:
    def __init__(self, video_ok=True):
        self.video_ok = video_ok
        self.calls = []

    async def read_sequence_video(self, ch, url, before, earlier, cast, props):
        self.calls.append("video")
        if not self.video_ok:
            raise LlmError("视频不行")
        return {"synopsis": "视频版经过", "windows": [{"id": w["id"], "text": f"视频：{w['id']}", "important": True,
                                                     "sudden": False} for w in ch]}

    async def read_sequence(self, ch, sheets, before, earlier, cast, props):
        self.calls.append("stills")
        return {"synopsis": "截图版经过", "windows": [{"id": w["id"], "text": f"截图：{w['id']}", "important": True,
                                                     "sudden": False} for w in ch]}

    async def look_video(self, url, a, b, before, cast):
        self.calls.append("look")
        if not self.video_ok:
            raise LlmError("视频不行")
        return "一双运动鞋在车窗外晃动"

    async def merge_visual_views(self, items):
        self.calls.append("merge")
        return {it["id"]: f"{it['a']}／{it['b']}" for it in items}


def windows():
    # one 60 s wordless run (3 windows) and, far away from it, a short window with a sudden event
    return [{"id": "V001", "start": 100.0, "end": 120.0, "text": "a", "important": True, "sudden": False},
            {"id": "V002", "start": 120.0, "end": 140.0, "text": "b", "important": True, "sudden": False},
            {"id": "V003", "start": 140.0, "end": 160.0, "text": "c", "important": True, "sudden": True},
            {"id": "V004", "start": 500.0, "end": 510.0, "text": "短窗口", "important": True, "sudden": True},
            {"id": "V005", "start": 800.0, "end": 810.0, "text": "平静", "important": False, "sudden": False}]


def make_seer(monkeypatch, w):
    async def fake_clip(cfg, src, start, dur):
        return "data:video/mp4;base64,AAAA"

    monkeypatch.setattr(V, "clip", fake_clip)
    return V.Seer(Cfg(True), w, "film.mp4")


def test_a_long_sequence_is_read_as_video_and_a_sudden_window_gets_a_second_look(monkeypatch):
    w = FakeWriter()
    seer = make_seer(monkeypatch, w)
    out = windows()
    run(VIS.read_sequences(Config(), w, "film.mp4", out, [], seer=seer))
    run(VIS.second_look(seer, w, out, [], ""))
    by = {v["id"]: v for v in out}
    assert by["V001"]["text"] == "视频：V001" and by["V001"]["video"] and by["V001"]["seq"]
    assert by["V004"]["text"] == "短窗口／一双运动鞋在车窗外晃动" and by["V004"]["video"]
    assert by["V005"]["text"] == "平静" and "video" not in by["V005"]          # nothing sudden: left alone
    assert "stills" not in w.calls                                             # the stills were not needed
    assert seer.report()["ok"] == 2 and seer.report()["failed"] == 0


def test_when_the_video_fails_the_old_reading_runs(monkeypatch):
    async def fake_grid(cfg, src, t, dur, **kw):
        return "data:image/jpeg;base64,AAAA"

    import aicut_agent.commentary.media as media
    monkeypatch.setattr(media, "grid_jpeg", fake_grid)
    w = FakeWriter(video_ok=False)
    seer = make_seer(monkeypatch, w)
    out = windows()
    run(VIS.read_sequences(Config(), w, "film.mp4", out, [], seer=seer))
    run(VIS.second_look(seer, w, out, [], ""))
    by = {v["id"]: v for v in out}
    assert by["V001"]["text"] == "截图：V001" and "video" not in by["V001"]      # read from stills, as without the option
    assert by["V004"]["text"] == "短窗口"                                         # the second look failed: unchanged
    assert seer.report()["fallbacks"] == {"sequence": 1, "sudden": 1}


def test_without_a_seer_nothing_about_the_video_runs(monkeypatch):
    async def fake_grid(cfg, src, t, dur, **kw):
        return "data:image/jpeg;base64,AAAA"

    import aicut_agent.commentary.media as media
    monkeypatch.setattr(media, "grid_jpeg", fake_grid)
    w = FakeWriter()
    out = windows()
    run(VIS.read_sequences(Config(), w, "film.mp4", out, [], seer=None))
    assert w.calls == ["stills"] and out[0]["text"] == "截图：V001"


def test_only_chunks_where_something_happens_are_read_as_video(monkeypatch):
    async def fake_grid(cfg, src, t, dur, **kw):
        return "data:image/jpeg;base64,AAAA"

    import aicut_agent.commentary.media as media
    monkeypatch.setattr(media, "grid_jpeg", fake_grid)
    w = FakeWriter()
    seer = make_seer(monkeypatch, w)
    quiet = [{"id": "V010", "start": 100.0, "end": 130.0, "text": "短发青年专心开车", "important": True, "sudden": False},
             {"id": "V011", "start": 130.0, "end": 160.0, "text": "长发女子望着窗外", "important": True, "sudden": False}]
    run(VIS.read_sequences(Config(), w, "film.mp4", quiet, [], seer=seer))
    assert w.calls == ["stills"] and quiet[0]["text"] == "截图：V010"             # a drive: the stills, as before
    busy = [dict(v) for v in quiet]
    busy[1]["text"] = "男子双腿凌空蹬踹，窒息挣扎"
    w.calls.clear()
    run(VIS.read_sequences(Config(), w, "film.mp4", busy, [], seer=seer))
    assert w.calls == ["video"] and busy[0]["text"] == "视频：V010"


def test_what_counts_as_action():
    assert VIS.has_action([{"text": "悬空的他痛苦挣扎抓挠颈部"}]) and VIS.has_action([{"text": "x", "sudden": True}])
    assert not VIS.has_action([{"text": "夜雾弥漫的树林中，金发青年手持手电筒缓步前行"}])


# --- the gaps in the event chain ---------------------------------------------------------------------------------------

class BridgeWriter(FakeWriter):
    def __init__(self, video):
        super().__init__()
        self.video = video

    async def bridge_gap_video(self, prev, nxt, reason, url, a, b):
        self.calls.append("video")
        if self.video == "fail":
            raise LlmError("x")
        return [{"t": "00:03:30", "text": "男子被撞倒"}] if self.video == "found" else []

    async def bridge_gap(self, prev, nxt, reason, strips):
        self.calls.append("stills")
        return [{"t": 100.0, "text": "截图里找到的"}]


def chain():
    return [{"start": 60.0, "text": "前一件", "importance": 2, "gap": ""},
            {"start": 120.0, "text": "后一件", "importance": 2, "gap": "人突然不见了"}]


def test_a_gap_is_looked_at_as_video_first_and_the_time_is_clamped(monkeypatch):
    import aicut_agent.commentary.media as media

    async def fake_strip(cfg, src, times, width):
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(media, "strip_jpeg", fake_strip)
    w = BridgeWriter("found")
    seer = make_seer(monkeypatch, w)
    ev = chain()
    assert run(story_lib.bridge_gaps(Config(), w, "film.mp4", ev, [], None, seer=seer)) == 1
    new = [e for e in ev if e.get("source") == "bridge"][0]
    assert new["text"] == "男子被撞倒" and 60.5 <= new["start"] <= 119.5               # the clock said 3:30: clamped
    assert w.calls == ["video"]                                                       # the stills were not needed


@pytest.mark.parametrize("mode", ["fail", "nothing"])
def test_a_gap_falls_back_to_the_stills(monkeypatch, mode):
    import aicut_agent.commentary.media as media

    async def fake_strip(cfg, src, times, width):
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(media, "strip_jpeg", fake_strip)
    w = BridgeWriter(mode)
    seer = make_seer(monkeypatch, w)
    ev = chain()
    assert run(story_lib.bridge_gaps(Config(), w, "film.mp4", ev, [], None, seer=seer)) == 1
    assert [e for e in ev if e.get("source") == "bridge"][0]["text"] == "截图里找到的"
    assert w.calls == ["video", "stills"]


def test_without_a_seer_the_gap_is_looked_at_as_before(monkeypatch):
    import aicut_agent.commentary.media as media

    async def fake_strip(cfg, src, times, width):
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(media, "strip_jpeg", fake_strip)
    w = BridgeWriter("found")
    ev = chain()
    assert run(story_lib.bridge_gaps(Config(), w, "film.mp4", ev, [], None)) == 1
    assert w.calls == ["stills"]
