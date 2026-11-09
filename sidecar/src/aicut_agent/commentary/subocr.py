"""Hard subtitles read as text (OCR), next to the Whisper transcript.

Off by default (setting 一键解说 > 读原片自带字幕, or the parameter subtitle_ocr), and only for sources in which hard
subtitles were found (hardsub.py): nothing here runs otherwise, and the flow is exactly the old one.

Why: Whisper hears the dialogue of a foreign film in the foreign language, mis-hears names (タツヤ -> 立屋, 草壁 -> 草上県)
and sometimes drops whole stretches (2 min 48 s of one film); the subtitles on the picture are the translators' Chinese,
with the people's names written the same way everywhere. Measured on 11 minutes of that film: every Whisper line had a
subtitle near it; 20+ lines of dialogue that Whisper did not hear were recovered; of 41 pairs 4 disagreed and in every one
the subtitle was right.

How the two are combined (see the module's callers):
* Whisper stays the clock: word times, segments and the verbatim anchors the narration is bound to come from it.
* A subtitle that falls on a Whisper line (up to 15 s long) is attached to it as the field "zh"; the scene text shows
  `ja ｜字幕：zh` and the writers are told that names and meaning follow the subtitle, the Japanese being there to check it.
  Deciding where they disagree is left to the language model, which reads both.
* Subtitles that no Whisper line covers are dialogue Whisper missed (or text on the screen): they become "Z" items
  (like the "V" items of the picture descriptions: a line is bound to one by its id), shown in the scene text, counted as
  speech when the dialogue-free stretches are looked for.

The subtitle area is read from a strip of frames, every 2 s, 15 frames in one image, by the chat model."""

from __future__ import annotations

import asyncio
import base64
import difflib
import json
import logging
import time
from pathlib import Path
from typing import Any

from ..config import Config
from . import tuning
from .media import _pipe

log = logging.getLogger("aicut.commentary.subocr")

VERSION = 1
STEP = 2.0              # s between two samples of the subtitle area
PER_SHEET = 15          # samples in one image
SHEET_SEC = STEP * PER_SHEET
SHEET_WIDTH = 800       # px: a Chinese subtitle line is about 20 px high in this scale, which reads reliably
PAD = 0.012             # of the frame height, added above and below the detected band
MIN_BAND_H = 0.09
CONCURRENCY = 6
TOL = 1.5               # s: a subtitle this close to a Whisper line belongs to it
ATTACH_MAX_SEG = 15.0   # s: a longer Whisper line (it can swallow a whole stretch) gets no subtitles attached
BLOCK_GAP = 3.0         # s: unattached subtitles this close to each other form one Z item ...
BLOCK_MAX = 12.0        # ... of at most this length
MAX_FAIL_SHARE = 0.10   # more failed images than this: the OCR is not used at all


def enabled(cfg: Config, param: Any = None) -> bool:
    """The parameter of the run wins; None = the setting."""
    if param is not None:
        return bool(param)
    try:
        return bool(cfg.get("commentary", "subtitle_ocr"))
    except (KeyError, StopIteration):
        return False


# --- reading the subtitle area ----------------------------------------------------------------------------------

def crop_filter(band: list[float]) -> str:
    """ffmpeg filter that cuts the subtitle band (fractions of the height, a little wider than detected) and tiles
    PER_SHEET samples under each other."""
    y0, y1 = max(0.0, float(band[0]) - PAD), min(1.0, float(band[1]) + PAD)
    if y1 - y0 < MIN_BAND_H:
        mid = (y0 + y1) / 2
        y0, y1 = max(0.0, mid - MIN_BAND_H / 2), min(1.0, mid + MIN_BAND_H / 2)
    return (f"fps=1/{STEP:g},crop=iw:ih*{y1 - y0:.4f}:0:ih*{y0:.4f},scale={SHEET_WIDTH}:-2,tile=1x{PER_SHEET}")


async def sheet_image(cfg: Config, src: Path, start: float, dur: float, band: list[float]) -> str | None:
    args = ["-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", str(src),
            "-an", "-vf", crop_filter(band), "-frames:v", "1", "-q:v", "3", "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    data = await _pipe(cfg, args)
    return "data:image/jpeg;base64," + base64.b64encode(data).decode() if data else None


PROMPT = ("下面这张图从上到下是一部电影在 {n} 个相隔 {step:g} 秒的时间点上、画面最下方字幕区域的截图（按时间先后排列，第 1 格是最早的）。"
          "每格可能有字幕：电影自带的字幕可能是一行中文，也可能是中文加外文两行（通常中文在上，外文在下）；也可能是别的文字（标题、手机屏幕、招牌）。"
          "请逐格读出这一格里的**中文文字**；如果这格里的文字看起来不是对白字幕而是画面里的别的文字（标题、屏幕、招牌、问卷），"
          "在前面加“[画面]”；这一格没有中文文字就写空字符串。看不清的字写“□”，不要猜，不要翻译外文。"
          "只输出 JSON：{{\"lines\": [\"第1格\", \"第2格\", …]}}，正好 {n} 项。")


def parse_lines(data: Any, n: int = PER_SHEET) -> list[str]:
    lines = data.get("lines") if isinstance(data, dict) else data
    if not isinstance(lines, list):
        lines = []
    out = [" ".join(str(x or "").split()) for x in lines][:n]
    return out + [""] * (n - len(out))


def events_from_samples(samples: list[tuple[float, str]]) -> list[dict[str, Any]]:
    """Consecutive samples with (almost) the same text are one subtitle: [first sample, last sample + STEP)."""
    evs: list[dict[str, Any]] = []
    for t, raw in sorted(samples):
        screen = raw.startswith("[画面]")
        text = raw[4:].strip() if screen else raw
        if len(text.replace("□", "").strip(" .。…，,!！?？-—")) < 2:
            continue
        if evs and t - evs[-1]["end"] <= STEP + 0.01 and evs[-1]["screen"] == screen \
                and difflib.SequenceMatcher(None, evs[-1]["text"], text).ratio() >= 0.8:
            evs[-1]["end"] = t + STEP
            if len(text) > len(evs[-1]["text"]):
                evs[-1]["text"] = text
        else:
            evs.append({"start": t, "end": t + STEP, "text": text, "screen": screen})
    return evs


async def run(cfg: Config, writer, src: Path, band: list[float], start: float, cutoff: float, work: Path,
              key: dict[str, Any], progress=None, segments: list[dict[str, Any]] | None = None,
              excluded: list[tuple[float, float]] | None = None) -> dict[str, Any] | None:
    """Reads the subtitles of [start, cutoff], attaches them to `segments` (field "zh") and returns
    (excluded: ranges that are not part of the commentary - the opening song of an episode, "previously on" - whose
    subtitles must not get into the story; sheets inside them are not even read)
    {"subs": Z items, "marks": the dialogue as the dialogue-free stretches should see it, "stats": ...}.
    None when it cannot be used (the caller then goes on without it); the reason is in the stats it logs."""
    t0 = time.time()
    cache = work / "subtitles_ocr.json"
    ckey = {**key, "v": VERSION, "ocr": {"band": [round(float(b), 3) for b in band[:2]], "step": STEP, "start": round(start, 1),
                                          "cutoff": round(cutoff, 1)}}
    sheets: dict[str, list[str]] = {}
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("_key") == ckey:
            sheets = saved["sheets"]
    except (OSError, ValueError, KeyError):
        pass
    starts = []
    t = start
    while t < cutoff - 1.0:
        starts.append(round(t, 2))
        t += SHEET_SEC
    def inside(a: float, b: float) -> bool:
        return any(x0 <= a and b <= x1 for x0, x1 in (excluded or []))

    todo = [s for s in starts if str(s) not in sheets and not inside(s, min(s + SHEET_SEC, cutoff))]
    sem = asyncio.Semaphore(tuning.number(cfg, "ocr_concurrency", CONCURRENCY))
    done = 0
    failed: list[float] = []

    async def one(s: float) -> None:
        nonlocal done
        async with sem:
            url = await sheet_image(cfg, src, s, min(SHEET_SEC, cutoff - s), band)
            ok = False
            if url:
                for attempt in range(3):
                    try:
                        data = await writer.ask_json(
                            "你是准确的字幕识别员。只输出 JSON。",
                            [{"type": "text", "text": PROMPT.format(n=PER_SHEET, step=STEP)},
                             {"type": "image_url", "image_url": {"url": url}}], temperature=0.0)
                        sheets[str(s)] = parse_lines(data)
                        ok = True
                        break
                    except Exception as e:  # noqa: BLE001
                        log.warning("subtitle OCR %.0fs try %d/3: %s", s, attempt + 1, e)
                        await asyncio.sleep(3 * (attempt + 1) ** 2)
            if not ok:
                failed.append(s)
            done += 1
            if progress:
                progress(f"读原片自带的中文字幕（OCR）… {done}/{len(todo)}")

    await asyncio.gather(*(one(s) for s in todo))
    if todo:
        try:
            cache.write_text(json.dumps({"_key": ckey, "sheets": sheets}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    stats: dict[str, Any] = {"sheets": len(starts), "reused": len(starts) - len(todo), "failed": len(failed),
                             "seconds": round(time.time() - t0)}
    if len(failed) > MAX_FAIL_SHARE * max(1, len(starts)):
        stats["error"] = f"{len(failed)}/{len(starts)} 张字幕图没读成功，不使用字幕"
        log.warning(stats["error"])
        return {"subs": [], "marks": segments or [], "stats": stats, "events": []}
    samples = [(float(s) + STEP * k, line) for s, lines in sheets.items() for k, line in enumerate(lines)
               if start <= float(s) + STEP * k < cutoff and not inside(float(s) + STEP * k, float(s) + STEP * k + STEP)]
    events = events_from_samples(samples)
    subs = attach(segments or [], events)
    stats.update({"events": len(events), "screen_text": sum(1 for e in events if e["screen"]), "extra_items": len(subs),
                  "attached": sum(1 for s in (segments or []) if s.get("zh"))})
    return {"subs": subs, "marks": speech_marks(segments or [], events), "stats": stats, "events": events}


# --- combining with the transcript -----------------------------------------------------------------------------------

def attach(segments: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Subtitles that fall on a transcript line (<= ATTACH_MAX_SEG s long) are put into its field "zh". The others - dialogue
    the transcript missed, text on the screen, anything under a very long line - are returned as Z items."""
    loose: list[dict[str, Any]] = []
    for e in sorted(events, key=lambda e: e["start"]):
        best, best_ov = None, 0.5
        if not e["screen"]:
            for s in segments:
                if s["end"] - s["start"] > ATTACH_MAX_SEG:
                    continue
                ov = min(e["end"], s["end"] + TOL) - max(e["start"], s["start"] - TOL)
                if ov > best_ov:
                    best, best_ov = s, ov
        if best is not None:
            best.setdefault("_zh", []).append(e["text"])
        else:
            loose.append(e)
    for s in segments:
        if "_zh" in s:
            seen: list[str] = []
            for z in s.pop("_zh"):
                if z not in seen:
                    seen.append(z)
            s["zh"] = " / ".join(seen)
    return blocks(loose)


def blocks(loose: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Loose subtitles that follow each other closely become one Z item (id, start, end, text, kind 'sub')."""
    out: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []

    def flush() -> None:
        if cur:
            out.append({"id": f"Z{len(out) + 1:03d}", "start": round(cur[0]["start"], 2), "end": round(cur[-1]["end"], 2),
                        "text": " / ".join(dict.fromkeys(c["text"] for c in cur)), "important": True, "kind": "sub",
                        "screen": cur[0]["screen"]})
            cur.clear()

    for e in loose:
        if cur and (e["screen"] != cur[0]["screen"] or e["start"] - cur[-1]["end"] > BLOCK_GAP
                    or e["end"] - cur[0]["start"] > BLOCK_MAX):
            flush()
        cur.append(e)
    flush()
    return out


def speech_marks(segments: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The dialogue as the search for dialogue-free stretches should see it: the transcript lines plus every subtitle
    (a stretch Whisper did not hear but that has subtitles is not wordless). Text on the screen is not speech."""
    extra = [{"start": e["start"], "end": e["end"], "text": e["text"]} for e in events if not e["screen"]]
    return sorted([*segments, *extra], key=lambda s: s["start"])
