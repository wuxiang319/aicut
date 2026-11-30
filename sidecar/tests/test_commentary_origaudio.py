"""The film's own sound on the timeline: a surround track keeps its center channel (the dialogue) - commentary/origaudio.py."""
import asyncio
import re
import subprocess

import pytest

from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.commentary import origaudio as O
from aicut_agent.commentary.media import loudness
from aicut_agent.config import Config


def run(coro):
    return asyncio.run(coro)


def test_the_downmix_puts_the_center_first_and_leaves_the_lfe_out():
    f6 = O.stereo_filter(6)
    assert f6 == "pan=stereo|c0=0.5*c0+0.7*c2+0.35*c4|c1=0.5*c1+0.7*c2+0.35*c5"
    assert "c3" not in f6                                    # the LFE is rumble, not speech
    f8 = O.stereo_filter(8)
    assert "0.7*c2" in f8 and "c6" in f8 and "c7" in f8     # 7.1: the side channels join
    assert O.stereo_filter(2) is None and O.stereo_filter(1) is None and O.stereo_filter(4) is None


def _tools(tmp_path):
    cfg = Config(tmp_path / "config.toml")
    try:
        exe, env = find_ffmpeg(cfg)
        subprocess.run([exe, "-version"], capture_output=True, env=env, check=True)
        return cfg, exe, env
    except Exception:  # noqa: BLE001
        pytest.skip("ffmpeg not available")


def _film(tmp_path, exe, env, layout):
    """A 3 s film whose sound is a tone in the CENTER channel only (like the dialogue of a 5.1 film), or in the left channel."""
    out = tmp_path / f"{layout}.mp4"
    if layout == "center51":
        pan = "pan=5.1|c0=0*c0|c1=0*c0|c2=c0|c3=0*c0|c4=0*c0|c5=0*c0"
    elif layout == "left51":
        pan = "pan=5.1|c0=c0|c1=0*c0|c2=0*c0|c3=0*c0|c4=0*c0|c5=0*c0"
    else:
        pan = "pan=stereo|c0=c0|c1=c0"
    subprocess.run([exe, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=25:d=3", "-f", "lavfi", "-i",
                    "sine=f=440:d=3", "-af", pan, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
                   env=env, check=True)
    return out


def _mean_db(exe, env, path):
    r = subprocess.run([exe, "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, env=env)
    m = re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else -99.0


def test_a_surround_film_gets_a_stereo_clip_with_the_dialogue_in_it(tmp_path):
    cfg, exe, env = _tools(tmp_path)
    src = _film(tmp_path, exe, env, "center51")
    oa = run(O.OrigAudio(cfg, src, tmp_path).open())
    assert oa.channels == 6 and oa.downmix
    path, start = run(oa.clip("q_001", 0.5, 1.5))
    assert path != src and start == 0.0 and path.suffix == ".wav" and path.parent == tmp_path / "orig"
    assert _mean_db(exe, env, path) > -35                    # the center tone is there (a mean of -50 or less is "silent")
    assert run(loudness(cfg, path, 0.0, 1.5)) is not None
    assert oa.info() == {"channels": 6, "downmixed": 1}


def test_the_dialogue_is_there_after_the_downmix_and_what_the_editor_would_play_lacks_it(tmp_path):
    cfg, exe, env = _tools(tmp_path)
    src = _film(tmp_path, exe, env, "center51")
    # what taking the first two channels does (the editor's way for an unnamed layout): the center is gone
    editor_way = tmp_path / "fl_fr.wav"
    subprocess.run([exe, "-y", "-v", "error", "-i", str(src), "-af", "pan=stereo|c0=c0|c1=c1", str(editor_way)], env=env, check=True)
    oa = run(O.OrigAudio(cfg, src, tmp_path).open())
    path, _start = run(oa.clip("q", 0.0, 2.0))
    assert _mean_db(exe, env, editor_way) < -60 < -35 < _mean_db(exe, env, path)


def test_a_stereo_film_is_played_as_it_is(tmp_path):
    cfg, exe, env = _tools(tmp_path)
    src = _film(tmp_path, exe, env, "stereo")
    oa = run(O.OrigAudio(cfg, src, tmp_path).open())
    assert oa.channels == 2 and not oa.downmix
    assert run(oa.clip("q_001", 0.5, 1.5)) == (src, 0.5)
    assert not (tmp_path / "orig").exists() and oa.info() == {"channels": 2, "downmixed": 0}


def test_a_failed_cut_falls_back_to_the_source(tmp_path):
    cfg, exe, env = _tools(tmp_path)
    src = _film(tmp_path, exe, env, "center51")
    oa = run(O.OrigAudio(cfg, src, tmp_path).open())
    got = run(oa.clip("q_001", 99.0, 1.0))                  # beyond the end of the film: nothing to cut
    assert got == (src, 99.0) and oa.info()["downmixed"] == 0


def test_a_file_that_cannot_be_read_has_no_channels(tmp_path):
    cfg, *_ = _tools(tmp_path)
    assert run(O.audio_channels(cfg, tmp_path / "nothing.mp4")) == 0


def test_the_gain_brings_the_film_to_the_narrator_but_not_into_clipping():
    from aicut_agent.commentary import playscene as PS

    assert PS.MAX_GAIN_DB == 12.0                                       # was 6: dialogue 11 dB under the voice stayed 5 dB under
    assert PS.match_gain(-18.0, -29.3, -20.0, 12.0) == 11.3             # 11.3 dB short of the voice, the peak has room (+18.5)
    assert PS.match_gain(-18.0, -35.0, -10.4, 12.0) == 8.9              # needs 17: capped by 12, and the peak (-10.4) allows only 8.9
    assert PS.match_gain(-18.0, -40.0, None, 12.0) == 12.0              # peak unknown: the cap alone
    assert PS.match_gain(-18.0, -12.0, -3.0, 12.0) == -6.0              # louder than the voice: turned down, by 6 at most
    assert PS.match_gain(-18.0, None, -3.0, 12.0) == 0.0                # loudness unknown: left alone
    assert PS.match_gain(-18.0, -20.0, -0.5, 12.0) == -1.0              # already hot: turned down to the ceiling


def test_the_peak_of_a_section_is_measured(tmp_path):
    from aicut_agent.commentary.media import peak_db

    cfg, exe, env = _tools(tmp_path)
    src = _film(tmp_path, exe, env, "stereo")
    p = run(peak_db(cfg, src, 0.0, 2.0))
    assert p is not None and -20 < p < 0
    assert run(peak_db(cfg, tmp_path / "nothing.mp4")) is None
