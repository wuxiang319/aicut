"""The read-back of the narration: names are never rewritten, and a name Whisper spells differently is not a finding."""
import array
import asyncio

from aicut_agent.commentary import checks as C
from aicut_agent.commentary import theme as T
from aicut_agent.commentary.writer import Writer


def test_keeps_names():
    names = ["车英锡", "石焕", "Red"]
    assert C.keeps_names("车英锡告诫兄妹俩要低调", "车英锡劝诫兄妹俩要低调", names)
    assert not C.keeps_names("车英锡告诫兄妹俩要低调", "车英西告诫兄妹俩要低调", names)
    assert C.keeps_names("没有人名的一句话", "换个说法的一句话", names)
    assert C.keeps_names("只有石焕", "只有石焕", names + ["", "艺"])   # empty and one-character names are not checked


def _fake_whisper(monkeypatch, heard):
    async def extract(cfg, wav, a, b, pcm):
        return True
    monkeypatch.setattr(C, "extract_wav", extract)
    monkeypatch.setattr(C, "_read_pcm", lambda p: (array.array("h", [0] * 1600), 16000))

    async def transcribe(cfg, clips, tmpd, language, model):
        return [[(0.0, 1.0, h)] for h in heard]
    monkeypatch.setattr(C, "transcribe_clips", transcribe)


def test_a_name_spelled_differently_by_whisper_is_not_flagged(monkeypatch):
    text = "石焕走进了昏暗的房间，看见桌上放着一封信。"
    _fake_whisper(monkeypatch, ["石幻走进了昏暗的房间，看见桌上放着一封信。"])
    got = asyncio.run(C.narration_asr(None, [("a", "x.wav", text)], ["石焕"], None))
    assert got[0]["flagged"] is False
    got = asyncio.run(C.narration_asr(None, [("a", "x.wav", text)], ["石焕"], None, flag_names=True))
    assert got[0]["flagged"] and got[0]["why"] == ["name:石焕"]


def test_digits_and_latin_letters_are_still_flagged(monkeypatch):
    _fake_whisper(monkeypatch, ["代号瑞德的兵器复活了。"])
    got = asyncio.run(C.narration_asr(None, [("a", "x.wav", "代号Red的兵器复活了。")], ["石焕"], None))
    assert got[0]["flagged"] and "digits_or_latin" in got[0]["why"]


def test_the_prompt_says_names_are_not_to_be_changed():
    import inspect
    assert "人物的名字一律不要改" in inspect.getsource(Writer.fix_pronunciation)


class Fixer:
    async def fix_pronunciation(self, items):
        # one fix turns the name into a homophone, one changes a number
        return {"L1": "车英西告诫兄妹俩做人要低调。", "L2": "一共有七十二个小时。"}


def test_a_fix_that_changes_a_name_is_dropped_and_the_line_stays(monkeypatch):
    async def asr(cfg, items, names, model):
        return [{"id": i, "heard": "x", "similarity": 0.5, "flagged": True, "why": ["low_similarity"]} for i, _, _ in items]
    monkeypatch.setattr(T, "narration_asr", asr)

    class Cfg:
        def get(self, *a):
            return "medium"
    lines = [T.Line(id="L1", text="车英锡告诫兄妹俩做人要低调。", audio="a.wav"),
             T.Line(id="L2", text="一共有72个小时。", audio="b.wav")]
    resynth = []

    async def synth(ln, n):
        resynth.append(ln.id)
    stats = {}
    asyncio.run(T._read_back(type("C", (), {"progress": lambda *a, **k: None})(), Cfg(), Fixer(), lines, ["车英锡"], synth,
                             stats, None, {}))
    assert lines[0].text == "车英锡告诫兄妹俩做人要低调。" and lines[1].text == "一共有七十二个小时。"
    assert resynth == ["L2"] and stats["name_guard"] == 1 and stats["misread"] == 1