"""Offline tests: timeline layout of a commentary, detection of edited subtitle lines and the
cues written for a re-voiced line."""

from aicut_agent.commentary.revoice import changed_lines, cue_range, layout, line_cues, new_cues


def unit(kind, a, b, text=""):
    return {"kind": kind, "src_in": a, "src_out": b, "text": text}


UNITS = [unit("narr", 10.0, 13.0, "第一句。"), unit("quote", 20.0, 22.5, "原声"),
         unit("narr", 30.0, 34.0, "第二句，没改，但是很长要分成两行显示"), unit("narr", 40.0, 42.0, "第三句")]


def test_layout_and_changes():
    lay = layout(UNITS, 25.0)
    # frames are rounded like the pipeline does (22.5 s * 25 = 562.5 -> 562)
    assert [round(s, 2) for _, s, _ in lay] == [0.0, 3.0, 5.48, 9.48]
    narr = [x for x in lay if x[0]["kind"] == "narr"]
    cues = [{"index": 0, "start_sec": 0.0, "text": "第一句"},          # punctuation only: unchanged
            {"index": 1, "start_sec": 3.0, "text": "原声"},            # a quote, not narration
            {"index": 2, "start_sec": 5.48, "text": "第二句 没改"},     # a line split over two cues
            {"index": 3, "start_sec": 7.2, "text": "但是很长要分成两行显示"},
            {"index": 4, "start_sec": 9.48, "text": "第三句改成"},
            {"index": 5, "start_sec": 10.4, "text": "这样"}]
    assert changed_lines(narr, cues) == [(2, "第三句改成这样")]
    # cues outside every narration slot do not belong to a line
    assert changed_lines(narr, [{"index": 0, "start_sec": 4.0, "text": "别的"}]) == []
    assert [c["index"] for c in line_cues(narr[1][1], narr[1][2], cues)] == [2, 3]


def test_join_keeps_spaces_between_words():
    narr = [(unit("narr", 0, 4, "He walks in"), 0.0, 4.0)]
    cues = [{"start_sec": 0.0, "text": "He walks"}, {"start_sec": 1.5, "text": "out"}]
    assert changed_lines(narr, cues) == [(0, "He walks out")]


def test_new_cues_stay_in_the_line_range():
    start, slot, dur = 9.48, 2.0, 1.9
    a, b = cue_range(start, slot)
    cues = new_cues("这是一句比较长的新解说需要分两行来显示才行", start, dur, slot, 12)
    assert len(cues) >= 2
    assert cues[0]["start_sec"] >= a and cues[-1]["end_sec"] <= b
    assert all(x["end_sec"] <= y["start_sec"] for x, y in zip(cues, cues[1:]))
    assert "".join(c["text"] for c in cues).startswith("这是一句")


# --- 声纹换声: the re-voiced lines must go through the converter when it is on ---------------------------------------

import asyncio
import json
import wave

import pytest

from aicut_agent.commentary import revoice as rv


def _wav(path, sec):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * sec))


class _Ctx:
    def progress(self, *a, **k):
        pass


class _Cfg:
    def __init__(self, **v):
        self.v = v

    def get(self, sec, key=None):
        return self.v.get(key)


class _Sc:
    def __init__(self, project):
        self.project, self.calls = project, []

    async def call(self, method, params=None, **kw):
        self.calls.append((method, kw or params))
        if method == "project.info":
            return {"file": str(self.project), "profile": {"fps": 25}}
        if method == "subtitles.list":
            return {"tracks": []}
        if method == "timeline.state":
            return {"tracks": [{"type": "audio", "name": rv.NARR_TRACK, "index": 3, "clips": []}]}
        return {}


class _Vc:
    def __init__(self, ok):
        self.ok, self.closed = ok, False

    async def submit(self, src):
        if not self.ok:
            return None
        dst = src.parent.parent / "tts_vc" / src.name
        dst.parent.mkdir(exist_ok=True)
        _wav(dst, 1.0)
        return dst

    async def close(self):
        self.closed = True


def _setup(tmp_path, monkeypatch, vc, enabled=True, swapped=0):
    project = tmp_path / "x.mlt"
    project.write_text("")
    units = [{"id": "u1", "kind": "narr", "src_in": 0.0, "src_out": 4.0, "text": "旧", "role": ""}]
    (tmp_path / "report.json").write_text(json.dumps({"units": units, "settings": {"engine": "azure", "voice": "v"},
                                                      "voice_convert": {"swapped": swapped}}), encoding="utf-8")

    async def fake_tts(cfg, engine, text, voice, rate, dst, style=None):
        _wav(dst, 1.0)

    monkeypatch.setattr(rv.tts, "synthesize_to_wav", fake_tts)
    monkeypatch.setattr(rv, "vc_enabled", lambda cfg: enabled)
    monkeypatch.setattr(rv.VoiceConverter, "create", classmethod(lambda cls, cfg, work: vc))
    return _Sc(project)


def test_revoice_places_the_converted_file(tmp_path, monkeypatch):
    vc = _Vc(True)
    sc = _setup(tmp_path, monkeypatch, (vc, ""))
    out = asyncio.run(rv.revoice(_Ctx(), _Cfg(), sc, changes=[{"line": 1, "text": "新句子"}]))
    placed = [p for m, p in sc.calls if m == "edit.batch"][0]["calls"][0]["params"]["clips"][0]["path"]
    assert "tts_vc" in placed and out["revoiced"] == 1 and vc.closed


def test_revoice_skips_a_line_that_could_not_be_converted(tmp_path, monkeypatch):
    vc = _Vc(False)
    sc = _setup(tmp_path, monkeypatch, (vc, ""))
    out = asyncio.run(rv.revoice(_Ctx(), _Cfg(), sc, changes=[{"line": 1, "text": "新句子"}]))
    assert out["revoiced"] == 0 and not any(m == "edit.batch" for m, _ in sc.calls) and vc.closed


def test_revoice_refuses_when_conversion_is_on_but_unavailable(tmp_path, monkeypatch):
    sc = _setup(tmp_path, monkeypatch, (None, "换声已开启，但没有找到声纹录音，这次用原配音"))
    with pytest.raises(RuntimeError, match="没有重配"):
        asyncio.run(rv.revoice(_Ctx(), _Cfg(), sc, changes=[{"line": 1, "text": "新句子"}]))
    assert not any(m == "edit.batch" for m, _ in sc.calls)


def test_revoice_without_conversion_keeps_the_plain_voice(tmp_path, monkeypatch):
    sc = _setup(tmp_path, monkeypatch, (None, ""), enabled=False)
    out = asyncio.run(rv.revoice(_Ctx(), _Cfg(), sc, changes=[{"line": 1, "text": "新句子"}]))
    placed = [p for m, p in sc.calls if m == "edit.batch"][0]["calls"][0]["params"]["clips"][0]["path"]
    assert "tts_vc" not in placed and out["revoiced"] == 1
