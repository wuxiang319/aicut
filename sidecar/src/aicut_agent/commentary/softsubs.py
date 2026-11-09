"""The film's own text subtitles (soft subtitles inside the .mkv / .mp4) as the transcript.

A file that carries a text subtitle track in the language of its sound has the dialogue already: written by people, with
the names spelled right, with the time of every line, and (in an SDH / closed-caption track) with who is speaking and what
is heard besides speech. Reading it takes a fraction of a second; Whisper needs ten minutes on the GPU, mis-hears names, and
on a long film can lose the dialogue of a whole stretch (Beware Boiuna: 40 minutes of the second half came back empty or as
one 18-minute "line", while the subtitle track has about 150 lines for every 10 minutes).

Only a text track (subrip / ass / webvtt / mov_text) in the language of the audio counts; picture subtitles (PGS, DVD) and
forced / commentary tracks do not, and so does a track that covers too little of the film. When nothing fits, the caller
runs Whisper as before. Sound descriptions ("[tense music]") are not dialogue: they are left out, so that a stretch with only
music is still a dialogue-free stretch to the picture description. The speaker tag of an SDH line ("[Lena] Please...") is kept
in the segment's "speaker"."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from ..config import Config
from ..ai.audio import find_ffmpeg
from .media import _ffprobe, _run

log = logging.getLogger("aicut.commentary.softsubs")

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "subviewer"}
MIN_CUES = 20            # dialogue lines at least ...
MIN_PER_SEC = 1 / 150    # ... and this many per second of film
MIN_SPAN = 0.5           # the last line of the track is at least this far into the film
SDH_KEEP = 0.9           # an SDH track is preferred when it has at least this share of the dialogue of the fullest one

_LANGS = {
    "en": {"eng", "en", "english"}, "zh": {"chi", "zho", "zh", "cmn", "yue", "chs", "cht", "chinese"},
    "ja": {"jpn", "ja"}, "ko": {"kor", "ko"}, "fr": {"fre", "fra", "fr"}, "de": {"ger", "deu", "de"},
    "es": {"spa", "es"}, "it": {"ita", "it"}, "pt": {"por", "pt"}, "ru": {"rus", "ru"}, "th": {"tha", "th"},
    "hi": {"hin", "hi"}, "ar": {"ara", "ar"}, "tr": {"tur", "tr"}, "pl": {"pol", "pl"}, "nl": {"dut", "nld", "nl"},
    "sv": {"swe", "sv"}, "id": {"ind", "id"}, "vi": {"vie", "vi"},
}


def enabled(cfg: Config, param: Any = None) -> bool:
    if param is not None:
        return bool(param)
    try:
        v = cfg.get("commentary", "soft_subs")
    except (AttributeError, KeyError, StopIteration):
        return True
    return True if v is None else bool(v)


def lang2(tag: str | None) -> str:
    """'eng' / 'en-US' / 'English' -> 'en'; '' when unknown or undetermined."""
    t = (tag or "").strip().lower().split("-")[0].split("_")[0]
    if t in ("", "und", "mis", "mul", "zxx"):
        return ""
    for k, names in _LANGS.items():
        if t == k or t in names:
            return k
    return t


# ----------------------------------------------------------------------------------------------------- one cue

_ASS = re.compile(r"\{[^}]*\}")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
_BRACKET = re.compile(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）|【[^】]*】")
_LEAD_TAG = re.compile(r"^\s*\[([^\[\]]{1,28})\]\s*(.*)$")
_CAPS_NAME = re.compile(r"^\s*([A-Z][A-Z0-9 .'\-]{1,24}):\s+(.*)$")
_NOTE = re.compile(r"[♪♫♬#]")
_HAS_WORD = re.compile(r"[A-Za-z\u00c0-\u024f\u0400-\u04ff\u0370-\u03ff\u0e00-\u0e7f\u0600-\u06ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def is_speaker(label: str) -> bool:
    """'[Lena]', '[Dr. Miguel]' name the speaker; '[gasps]', '[tense music]', '[Boiuna hisses]' are sounds."""
    words = label.replace(".", ". ").split()
    if not words or len(words) > 3 or any(ch.isdigit() for ch in label):
        return False
    return all(w[0].isupper() or not w[0].isalpha() for w in words)


def clean_cue(text: str) -> tuple[str, str]:
    """(dialogue, speaker) of one subtitle cue; dialogue is '' when the cue holds only sounds / music. The speaker is given
    only when it is certain: one line, or every line tagged with the same name (in a cue with a "-" turn for each of two
    people, the second one is not the first one's)."""
    text = _HTML.sub("", _ASS.sub("", text or "")).replace("\\N", "\n").replace("\\n", "\n")
    parts: list[tuple[str, str]] = []   # (speaker of the line, the line)
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or _NOTE.search(line):
            continue
        line = re.sub(r"^[-–—]\s*", "", line)
        who = ""
        m = _LEAD_TAG.match(line)
        while m:
            if is_speaker(m.group(1)) and m.group(2).strip():
                who = who or m.group(1).strip()
            line = m.group(2)
            m = _LEAD_TAG.match(line)
        m = _CAPS_NAME.match(line)
        if m:
            who = who or m.group(1).title().strip()
            line = m.group(2)
        line = _BRACKET.sub("", line).strip()
        line = re.sub(r"^[-–—]\s*", "", line)
        if line and _HAS_WORD.search(line):
            parts.append((who, line))
    names = {w for w, _ in parts}
    speaker = next(iter(names)) if len(names) == 1 else ""
    return " ".join(" ".join(t for _, t in parts).split()), speaker


def parse_srt(text: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\ufeff", "").strip()):
        lines = block.split("\n")
        for k, ln in enumerate(lines[:3]):
            m = re.match(r"\s*(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", ln)
            if m:
                a = [int(x) for x in m.groups()]
                cues.append({"start": a[0] * 3600 + a[1] * 60 + a[2] + a[3] / 1000,
                             "end": a[4] * 3600 + a[5] * 60 + a[6] + a[7] / 1000, "raw": "\n".join(lines[k + 1:])})
                break
    return cues


def to_segments(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    segs = []
    for c in sorted(cues, key=lambda x: (x["start"], x["end"])):
        text, speaker = clean_cue(c["raw"])
        if not text or c["end"] <= c["start"]:
            continue
        seg = {"start": round(c["start"], 3), "end": round(c["end"], 3), "text": text}
        if speaker:
            seg["speaker"] = speaker
        segs.append(seg)
    return segs


# ----------------------------------------------------------------------------------------------------- the file

async def _probe(cfg: Config, src: Path) -> dict[str, Any]:
    exe, env = _ffprobe(cfg)
    rc, out, err = await _run(exe, ["-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(src)], env)
    if rc != 0:
        raise RuntimeError(err.strip()[-200:])
    return json.loads(out)


def _is_sdh(st: dict[str, Any]) -> bool:
    title = str((st.get("tags") or {}).get("title") or "").lower()
    return bool((st.get("disposition") or {}).get("hearing_impaired")) or bool(re.search(r"\b(sdh|cc|hi)\b|closed|hearing", title))


async def load(cfg: Config, src: Path, language: str = "auto", duration: float = 0.0) -> dict[str, Any] | None:
    """The transcript made of the film's own subtitle track, in the shape of the Whisper result
    ({"language", "duration", "segments", "soft_subs": {...}}); None when the file has no usable track."""
    probed = await _probe(cfg, src)
    streams = probed.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    want = lang2(language if language not in ("", "auto", None) else (audio or {}).get("tags", {}).get("language"))
    if not want:
        return None   # the language of the sound is not known: a track might be a translation
    duration = duration or float((probed.get("format") or {}).get("duration") or 0)
    cands = []
    for st in streams:
        if st.get("codec_type") != "subtitle" or st.get("codec_name") not in TEXT_CODECS:
            continue
        tags, disp = st.get("tags") or {}, st.get("disposition") or {}
        title = str(tags.get("title") or "").lower()
        if disp.get("forced") or any(w in title for w in ("forced", "commentary", "sign", "song", "lyrics")):
            continue
        if lang2(tags.get("language")) != want:
            continue
        cands.append(st)
    if not cands:
        return None
    exe, env = find_ffmpeg(cfg)
    infos: list[dict[str, Any]] = []
    for st in cands:
        rc, out, _err = await _run(exe, ["-v", "error", "-i", str(src), "-map", f"0:{st['index']}", "-f", "srt", "-"], env)
        if rc != 0 or not out.strip():
            continue
        segs = to_segments(parse_srt(out))
        infos.append({"stream": st["index"], "title": (st.get("tags") or {}).get("title") or "", "sdh": _is_sdh(st),
                      "cues": len(segs), "segments": segs})
    if not infos:
        return None
    top = max(i["cues"] for i in infos)
    sdh = [i for i in infos if i["sdh"] and i["cues"] >= SDH_KEEP * top]   # tells who speaks: taken unless clearly thinner
    best = max(sdh or infos, key=lambda i: i["cues"])
    segs = best["segments"]
    if len(segs) < max(MIN_CUES, duration * MIN_PER_SEC) or (duration and segs[-1]["end"] < MIN_SPAN * duration):
        log.info("subtitle track %s too thin (%d lines)", best["stream"], len(segs))
        return None
    return {"event": "result", "language": want, "duration": duration, "device": "soft_subs", "segments": segs,
            "elapsed_sec": 0.0,
            "soft_subs": {"stream": best["stream"], "title": best["title"], "sdh": best["sdh"], "lines": len(segs),
                          "speakers": sum(1 for s in segs if s.get("speaker")), "language": want}}
