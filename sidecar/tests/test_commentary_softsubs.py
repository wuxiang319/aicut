import asyncio
from pathlib import Path

from aicut_agent.commentary import softsubs
from aicut_agent.commentary.scenes import scene_text, Scene


def test_clean_cue_keeps_speech_and_drops_sounds():
    assert softsubs.clean_cue("-[low growling]\n-[rustling]") == ("", "")
    assert softsubs.clean_cue("[tense music]") == ("", "")
    assert softsubs.clean_cue("♪ la la ♪") == ("", "")
    assert softsubs.clean_cue("<i>Hello there.</i>") == ("Hello there.", "")
    assert softsubs.clean_cue("[Boiuna hisses] Run!") == ("Run!", "")


def test_speaker_tag_is_kept_only_when_it_is_certain():
    assert softsubs.clean_cue("[Lena] Please, please.") == ("Please, please.", "Lena")
    assert softsubs.clean_cue("LENA: Hi there") == ("Hi there", "Lena")
    # two people in one cue: the second line is not Lena's
    assert softsubs.clean_cue("-[Lena] No, I can't.\n-Look. Yeah, you can.") == ("No, I can't. Look. Yeah, you can.", "")
    assert softsubs.is_speaker("Lena") and softsubs.is_speaker("Dr. Miguel")
    assert not softsubs.is_speaker("gasps") and not softsubs.is_speaker("Boiuna hisses") and not softsubs.is_speaker("tense music")


def test_srt_is_parsed_into_segments_in_time_order():
    srt = ("1\n00:00:05,000 --> 00:00:07,500\n[Jorge] Lena!\n\n2\n00:00:01,000 --> 00:00:02,000\n[thunder rumbling]\n\n"
           "3\n00:00:03,000 --> 00:00:04,000\nHello.\n")
    segs = softsubs.to_segments(softsubs.parse_srt(srt))
    assert [(s["start"], s["end"], s["text"], s.get("speaker", "")) for s in segs] == [
        (3.0, 4.0, "Hello.", ""), (5.0, 7.5, "Lena!", "Jorge")]


def test_language_tags():
    assert softsubs.lang2("eng") == "en" and softsubs.lang2("en-US") == "en" and softsubs.lang2("chi") == "zh"
    assert softsubs.lang2("und") == "" and softsubs.lang2(None) == ""


def test_scene_text_shows_the_speaker():
    seg = [{"start": 10.0, "end": 12.0, "text": "I can't move!", "speaker": "Lena"}]
    out = scene_text([Scene(id="S001", start=9.0, end=13.0, segs=[0])], seg)
    assert "[Lena] I can't move!" in out


def _fake(monkeypatch, streams, cues_by_stream, duration=3600.0):
    async def probe(cfg, src):
        return {"streams": streams, "format": {"duration": str(duration)}}

    async def run(exe, args, env):
        idx = int(args[args.index("-map") + 1].split(":")[1])
        return 0, cues_by_stream[idx], ""

    monkeypatch.setattr(softsubs, "_probe", probe)
    monkeypatch.setattr(softsubs, "_run", run)
    monkeypatch.setattr(softsubs, "find_ffmpeg", lambda cfg: ("ffmpeg", {}))


def _srt(n, step=60.0, text="Some line of dialogue."):
    return "\n\n".join(f"{i}\n00:{int(i * step // 60):02d}:{int(i * step % 60):02d},000 --> 00:{int(i * step // 60):02d}:{int(i * step % 60) + 1:02d},000\n{text} {i}"
                       for i in range(1, n + 1))


def test_track_in_the_language_of_the_sound_is_used(monkeypatch):
    streams = [{"index": 1, "codec_type": "audio", "tags": {"language": "eng"}},
               {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "English"}},
               {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "English [SDH]"}},
               {"index": 4, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"}},
               {"index": 5, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "chi"}}]
    _fake(monkeypatch, streams, {2: _srt(55), 3: _srt(58, text="[Lena] Spoken line.")})
    got = asyncio.run(softsubs.load(object(), Path("x.mkv"), "auto"))
    assert got["soft_subs"]["stream"] == 3 and got["soft_subs"]["sdh"] and got["language"] == "en"
    assert got["segments"][0]["speaker"] == "Lena" and got["device"] == "soft_subs"


def test_track_that_does_not_fit_is_not_used(monkeypatch):
    audio = {"index": 1, "codec_type": "audio", "tags": {"language": "eng"}}
    sub = {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}
    _fake(monkeypatch, [audio, sub], {2: _srt(5)})                      # far too few lines
    assert asyncio.run(softsubs.load(object(), Path("x.mkv"), "auto")) is None
    _fake(monkeypatch, [audio, {**sub, "disposition": {"forced": 1}}], {2: _srt(55)})   # forced track
    assert asyncio.run(softsubs.load(object(), Path("x.mkv"), "auto")) is None
    _fake(monkeypatch, [{"index": 1, "codec_type": "audio", "tags": {"language": "jpn"}}, sub], {2: _srt(55)})   # a translation
    assert asyncio.run(softsubs.load(object(), Path("x.mkv"), "auto")) is None
    _fake(monkeypatch, [{"index": 1, "codec_type": "audio"}, sub], {2: _srt(55)})        # language of the sound unknown
    assert asyncio.run(softsubs.load(object(), Path("x.mkv"), "auto")) is None
