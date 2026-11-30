"""The film's own sound on the timeline (the 原声 track: quotes and the scenes that play by themselves).

The timeline editor plays the sound of the source file itself. A surround track (5.1 / 7.1, 6 or 8 channels) comes out of its
own down-mix to stereo, and that is not the one a viewer would hear: the dialogue of a film is mostly in the CENTER channel,
and for a track whose channel layout the file does not name ("unknown", which a lot of AAC 5.1 encodes are) the editor
takes the first two channels, the front left and right, and leaves the center out. The quotes and the play-through scenes
came out nearly silent (mean -58 dB where the center channel had -29 dB), while the loudness measured for matching them to
the narrator (ffmpeg's own down-mix, which has the center) said they were fine.

For a source with more than two channels the sound of every clip is cut out once as a stereo file with a down-mix that keeps the
dialogue (center first), and the timeline plays that file; a stereo or mono source is played as it is. The same file is what
the level is measured on, so the level that is matched is the level that is heard.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..ai.audio import find_ffmpeg
from ..config import Config
from .media import _ffprobe, _run

log = logging.getLogger("aicut.commentary.origaudio")

TAIL = 0.25          # seconds cut after the end of a clip, so a rounding of the frames never plays into silence
RATE = 48000


def stereo_filter(channels: int) -> str | None:
    """The down-mix of a surround track, by channel number (the file may not name its layout). Dialogue first: the center
    channel is the loudest part. 5.1 is FL FR FC LFE BL BR, 7.1 adds SL SR; the LFE is left out (rumble, not speech).
    None for mono / stereo (nothing to do) and for layouts that are not known (-ac 2 does the best it can)."""
    if channels == 6:
        return "pan=stereo|c0=0.5*c0+0.7*c2+0.35*c4|c1=0.5*c1+0.7*c2+0.35*c5"
    if channels == 8:
        return "pan=stereo|c0=0.5*c0+0.7*c2+0.3*c4+0.3*c6|c1=0.5*c1+0.7*c2+0.3*c5+0.3*c7"
    return None


async def audio_channels(cfg: Config, path: Path) -> int:
    """Channels of the first audio stream (0 when there is none or the file cannot be read)."""
    exe, env = _ffprobe(cfg)
    rc, out, _ = await _run(exe, ["-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels", "-of",
                                  "json", str(path)], env)
    if rc != 0:
        return 0
    try:
        return int((json.loads(out).get("streams") or [{}])[0].get("channels") or 0)
    except (ValueError, TypeError, IndexError):
        return 0


class OrigAudio:
    """Where the sound of a clip of the source comes from: (file, start second inside the file).

    ``await clip(name, start, dur)`` -> (path, start): the source itself and `start` when it has one or two channels, else a
    stereo file cut for this clip (start 0). Failing to cut it falls back to the source (the old behaviour)."""

    def __init__(self, cfg: Config, src: Path, work: Path):
        self.cfg, self.src, self.dir = cfg, src, work / "orig"
        self.channels = 0
        self.cut: dict[str, str] = {}      # name -> file, for the report

    async def open(self) -> "OrigAudio":
        self.channels = await audio_channels(self.cfg, self.src)
        return self

    @property
    def downmix(self) -> bool:
        return self.channels > 2

    async def clip(self, name: str, start: float, dur: float) -> tuple[Path, float]:
        if not self.downmix:
            return self.src, start
        out = self.dir / f"{name}.wav"
        flt = stereo_filter(self.channels)
        exe, env = find_ffmpeg(self.cfg)
        self.dir.mkdir(parents=True, exist_ok=True)
        rc, _, err = await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, start):.3f}",
                                      "-t", f"{dur + TAIL:.3f}", "-i", str(self.src), "-map", "0:a:0", "-vn",
                                      *(["-af", flt] if flt else ["-ac", "2"]), "-ar", str(RATE), "-c:a", "pcm_s16le",
                                      str(out)], env)
        if rc != 0 or not out.exists() or out.stat().st_size < 1000:
            log.warning("stereo cut of %s failed: %s", name, err.strip()[-200:])
            return self.src, start
        self.cut[name] = str(out)
        return out, 0.0

    def info(self) -> dict[str, Any]:
        return {"channels": self.channels, "downmixed": len(self.cut) if self.downmix else 0}
