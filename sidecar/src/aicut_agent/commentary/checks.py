"""Automatic checks from the commentary SOPs: flash-frame snapping at shot cuts,
speaker claims for the visual review, and quote verification (cut-off tails and a
Whisper re-listen of every quote clip)."""

from __future__ import annotations

from __future__ import annotations

import array
import re
import tempfile
import wave
from bisect import bisect_left
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from ..ai.asr import transcribe_local
from ..config import Config
from .media import extract_wav
from .scenes import tokenize

# --- flash frames -------------------------------------------------------------
FLASH = 0.25      # a cut this close to a clip edge shows a few frames of another shot
MAX_SHIFT = 0.6   # SOP: move the whole window at most this far


def _cuts_in(cuts: list[float], a: float, b: float) -> list[float]:
    k = bisect_left(cuts, a)
    out = []
    while k < len(cuts) and cuts[k] < b:
        out.append(cuts[k])
        k += 1
    return out


def has_flash(cuts: list[float], t0: float, t1: float) -> bool:
    return bool(_cuts_in(cuts, t0 + 0.02, t0 + FLASH) or _cuts_in(cuts, t1 - FLASH, t1 - 0.02))


def snap_window(cuts: list[float], t0: float, length: float, lo: float, hi: float) -> float:
    """New start for a window of `length` seconds so that no hard cut falls within FLASH
    seconds of either edge (start lands exactly on a cut, or the end does). Stays inside
    [lo, hi - length]; returns t0 unchanged when no shift up to MAX_SHIFT helps."""
    if not cuts or not has_flash(cuts, t0, t0 + length):
        return t0
    cands = []
    for c in _cuts_in(cuts, t0 - MAX_SHIFT, t0 + length + MAX_SHIFT):
        cands += [c - t0, c - (t0 + length)]  # start on the cut / end on the cut
    for d in sorted({round(x, 3) for x in cands if 0 < abs(x) <= MAX_SHIFT}, key=abs):
        s = t0 + d
        if s >= lo - 1e-6 and s + length <= hi and not has_flash(cuts, s, s + length):
            return s
    return t0


# --- speaker claims ----------------------------------------------------------------
_SPEECH_VERBS = ("说", "问", "答", "回答", "追问", "质问", "反问", "喊", "吼", "大喊", "叫道", "骂", "怒斥",
                 "坦白", "承认", "解释", "告诉", "提醒", "警告", "威胁", "哀求", "求", "劝", "安慰", "宣布",
                 "回应", "嘲讽", "冷笑道", "说道", "问道", "喊道", "怒道")


def speaker_claim(text: str, names: list[str]) -> str | None:
    """The character a narration line says is speaking ("妮基冷冷地说……"), if any."""
    verbs = "|".join(sorted(_SPEECH_VERBS, key=len, reverse=True))
    for name in sorted({n for n in names if n and len(n) >= 2}, key=len, reverse=True):
        if re.search(re.escape(name) + r"[^，。！？,.!?；;：:]{0,4}?(?:" + verbs + ")", text):
            return name
    return None


# --- quotes ---------------------------------------------------------------------
PAD_OUT = 0.3        # quote clips end this long after the last word (SOP)
SENTENCE_GAP = 0.45  # a pause this long ends the speaker's sentence (SOP)
MAX_EXTEND = 1.5     # how far a quote may be extended to let the speaker finish
MIN_SIMILARITY = 0.6


def _read_pcm(path: Path) -> tuple[array.array, int]:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        data = array.array("h", w.readframes(w.getnframes()))
    return data, rate


# Whisper ends Chinese clauses/segments with "﹔" or "；" as often as with "。"
_SENTENCE_END = tuple(".?!。？！…﹔；;")


def finish_end(words: list[tuple[float, float, str]], end: float, limit: float) -> float | None:
    """words: (start, end, text) of words re-heard in a quote clip; end: where the clip is cut
    (last word + PAD_OUT). If the speaker is still talking at the cut (a word straddles it, or
    starts within the pause that would end the sentence, and the quote's last word did not end
    the sentence), returns the extended cut after the sentence finishes; None if that is more
    than `limit` away. Only recognized speech counts, so music and ambience do not matter."""
    last = end - PAD_OUT
    cut = end
    words = _merge_punct(sorted(words))
    inside = [w for w in words if w[0] < last]
    if inside and inside[-1][2].strip().endswith(_SENTENCE_END):
        return cut
    extended = False
    for i, (s, e, t) in enumerate(words):
        if s < last or e <= last + 0.05:
            # part of the quote itself (Whisper often stretches a word's end time; the
            # original transcript's word end is trusted for those)
            continue
        if s >= last + SENTENCE_GAP:
            break  # the speaker paused long enough: sentence over
        last = max(last, e)
        cut = last + PAD_OUT
        extended = True
        if cut > limit:
            return None
        if t.strip().endswith(_SENTENCE_END):
            break
    if extended:
        # a fast talker starts the next sentence within the pad: stop just before it
        nxt = [w[0] for w in words if last < w[0] < cut]
        if nxt:
            cut = max(last + 0.05, min(nxt) - 0.03)
    return cut


def _merge_punct(words: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Whisper often emits punctuation ("﹔", "。") as its own word with a long, stretched
    duration. That is not speech: append it to the previous word and keep that word's times."""
    out: list[tuple[float, float, str]] = []
    for s, e, t in words:
        if out and t.strip() and all(c in _SENTENCE_END or c in "，,、：:" for c in t.strip()):
            ps, pe, pt = out[-1]
            out[-1] = (ps, pe, pt.rstrip() + t.strip())
        else:
            out.append((s, e, t))
    return out


async def transcribe_clips(cfg: Config, clips: list[tuple[array.array, int]], tmpd: Path,
                           language: str | None, model: str | None) -> list[list[tuple[float, float, str]]]:
    """Transcribes many short mono 16-bit clips in ONE Whisper run (clip, 1 s silence, clip, …;
    loading the model dominates the cost). Returns the words of each clip as (start, end, text),
    times relative to that clip."""
    if not clips:
        return []
    rate = clips[0][1]
    joined = tmpd / "joined.wav"
    spans = []
    with wave.open(str(joined), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        pos = 0.0
        silence = array.array("h", [0] * rate)
        for samples, r in clips:
            if r != rate:
                raise ValueError("all clips must share one sample rate")
            spans.append((pos, pos + len(samples) / r))
            w.writeframes(samples.tobytes())
            w.writeframes(silence.tobytes())
            pos += len(samples) / r + 1.0
    tr = await transcribe_local(cfg, joined, language, lambda *_: None, word_timestamps=True, model=model,
                                vad_filter=False)
    words: list[tuple[float, float, str]] = []
    for s in tr.get("segments") or []:
        ws = [(w["s"], w["e"], w["w"]) for w in (s.get("words") or [])] or [(s["start"], s["end"], s["text"])]
        # a Whisper segment boundary also ends the sentence
        last_s, last_e, last_t = ws[-1]
        if not last_t.strip().endswith(_SENTENCE_END):
            ws[-1] = (last_s, last_e, last_t.rstrip() + "﹔")
        words += ws
    return [[(s - o0, e - o0, t) for s, e, t in words if o0 - 0.05 <= (s + e) / 2 <= o1 + 0.05]
            for o0, o1 in spans]


# --- narration read-back (SOP asr_check) ------------------------------------------------
ASR_MIN_SIMILARITY = 0.8
_RISKY = re.compile(r"[0-9A-Za-z%]")


def keeps_names(old: str, new: str, names: list[str]) -> bool:
    """A rewrite of a line must not change a character's name: the name on the screen is the one of the storyline (taken from
    the subtitles of the film when they are read), and a homophone put in to make the voice say it right would be a wrong
    name in the subtitle."""
    return all(n in new for n in names if n and len(n) >= 2 and n in old)


async def narration_asr(cfg: Config, items: list[tuple[str, str, str]], names: list[str],
                        model: str | None, flag_names: bool = False) -> list[dict[str, Any]]:
    """items: (id, tts wav path, text). Re-transcribes every narration line (one Whisper run)
    and flags lines that were likely read wrong: low similarity, or digits / Latin letters in
    the text with any difference. Returns [{id, heard, similarity, flagged, why}]. Whisper's own
    errors (homophones, traditional characters) also get flagged; the caller lets the LLM decide
    which are real misreads.
    flag_names: also flag a line whose character name was not heard. Off: Whisper spells a name
    its own way (石焕 -> 石幻, 车英锡 -> 车英熙) in nearly every line, so that flag was most of all
    flags and no rewrite may change a name anyway (keeps_names)."""
    out: list[dict[str, Any]] = []
    if not items:
        return out
    with tempfile.TemporaryDirectory(prefix="aicut-asr-") as tmp:
        tmpd = Path(tmp)
        clips, kept = [], []
        for uid, wav, text in items:
            pcm = tmpd / f"{uid}.wav"
            if await extract_wav(cfg, Path(wav), 0.0, 60.0, pcm):
                clips.append(_read_pcm(pcm))
                kept.append((uid, text))
        heard = await transcribe_clips(cfg, clips, tmpd, "zh", model)
    for (uid, text), words in zip(kept, heard):
        h = "".join(t for _, _, t in words).strip()
        sim = _similarity(h, text)
        why = []
        if sim < ASR_MIN_SIMILARITY:
            why.append("low_similarity")
        missing = [n for n in names if n and len(n) >= 2 and n in text and n not in h] if flag_names else []
        if missing:
            why.append("name:" + "、".join(missing))
        if _RISKY.search(text) and sim < 0.95:
            why.append("digits_or_latin")
        out.append({"id": uid, "heard": h, "similarity": round(sim, 2), "flagged": bool(why), "why": why})
    return out


def _similarity(a: str, b: str) -> float:
    ta, tb = " ".join(tokenize(a)), " ".join(tokenize(b))
    if not ta or not tb:
        return 0.0
    return SequenceMatcher(None, ta, tb, autojunk=False).ratio()


async def verify_quotes(cfg: Config, src: Path, quotes: list[Any], transcript_text, language: str | None,
                        cutoff: float, model: str | None) -> tuple[set[str], list[str], list[dict[str, Any]]]:
    """Checks every quote unit (needs .id .anchor .match_start .quote_end) by re-transcribing
    all clips (plus MAX_EXTEND of what follows) in ONE Whisper run:
    - the clip must still be heard as the quoted line (similarity >= MIN_SIMILARITY);
    - if the speaker is still talking at the cut, the quote is extended to the end of the
      sentence (<= MAX_EXTEND), otherwise it is dropped (half a sentence is worse than none).
    Mutates q.quote_end for extended quotes. Returns (ids to drop, notes, per-quote details).
    transcript_text(a, b) -> original transcript text of that span."""
    drop: set[str] = set()
    notes: list[str] = []
    details: list[dict[str, Any]] = []
    if not quotes:
        return drop, notes, details
    with tempfile.TemporaryDirectory(prefix="aicut-quotes-") as tmp:
        tmpd = Path(tmp)
        clips: list[tuple[Any, float, float, float, array.array, int]] = []
        for q in quotes:
            a = max(0.0, q.match_start - 0.1)
            nominal = q.quote_end + PAD_OUT - a
            span = min(nominal + MAX_EXTEND + 0.2, max(0.5, cutoff - 0.5 - a))
            wav = tmpd / f"{q.id}.wav"
            if not await extract_wav(cfg, src, a, span, wav):
                drop.add(q.id)
                notes.append(f"{q.id} 无法读取原声")
                continue
            samples, rate = _read_pcm(wav)
            clips.append((q, a, nominal, min(span, nominal + MAX_EXTEND), samples, rate))
            details.append({"id": q.id, "start": round(a, 2), "nominal_end": round(a + nominal, 2)})
        if not clips:
            return drop, notes, details
        try:
            heard_all = await transcribe_clips(cfg, [(c[4], c[5]) for c in clips], tmpd, language, model)
        except Exception as e:  # noqa: BLE001 - the check is advisory when Whisper fails
            notes.append(f"原声复核未运行：{str(e)[:120]}")
            return drop, notes, details
        by_id = {d["id"]: d for d in details}
        for (q, a, nominal, limit, samples, r), mine in zip(clips, heard_all):
            info = by_id[q.id]
            end = finish_end(mine, nominal, limit)
            if end is None:
                drop.add(q.id)
                notes.append(f"{q.id} 原声后面这句话还没说完（超过 {MAX_EXTEND} 秒），不用这条")
                info.update({"verdict": "cut_off", "heard": "".join(t for _, _, t in mine).strip()})
                continue
            if end > nominal + 0.04:
                q.quote_end = a + end - PAD_OUT
                info["extended"] = round(end - nominal, 2)
            text = "".join(t for s, e, t in mine if (s + e) / 2 <= end).strip()
            sim = max(_similarity(text, q.anchor), _similarity(text, transcript_text(a, a + end)))
            info.update({"heard": text, "similarity": round(sim, 2)})
            if sim < MIN_SIMILARITY:
                drop.add(q.id)
                notes.append(f"{q.id} 原声复核没听清这句台词（相似度 {sim:.2f}）")
                info["verdict"] = "unclear"
            else:
                info["verdict"] = "ok"
    return drop, notes, details
