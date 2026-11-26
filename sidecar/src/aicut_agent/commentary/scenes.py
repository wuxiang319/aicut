"""Transcript -> tokens with times -> scenes (dialogue blocks split at long silences)."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Any

from .names import strip_marks

# One token per character for the scripts that are not written with spaces between words, and for Korean syllables:
# Chinese, Japanese kana, Korean Hangul (syllables and jamo). Without the last two a Korean or Japanese line has no tokens,
# so no anchor can ever be found in it and no clip can be compared with what was said.
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\u31f0-\u31ff\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_LATIN = re.compile(r"[a-z0-9']+")


def tokenize(text: str) -> list[str]:
    """Lowercase latin words and single CJK / kana / Hangul characters; punctuation dropped."""
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    out: list[str] = []
    for chunk in re.findall(_CJK.pattern + "|[a-z0-9']+", text):
        out.append(chunk.strip("'") if not _CJK.match(chunk) else chunk)
    return [t for t in out if t]


@dataclass
class Token:
    text: str
    start: float
    end: float
    seg: int


@dataclass
class Scene:
    id: str
    start: float
    end: float
    segs: list[int] = field(default_factory=list)
    tok_from: int = 0
    tok_to: int = 0  # exclusive


def build_tokens(segments: list[dict[str, Any]]) -> list[Token]:
    tokens: list[Token] = []
    for si, seg in enumerate(segments):
        words = seg.get("words") or []
        if words:
            for w in words:
                parts = tokenize(w["w"])
                if not parts:
                    continue
                span = (w["e"] - w["s"]) / len(parts)
                for k, p in enumerate(parts):
                    tokens.append(Token(p, w["s"] + k * span, w["s"] + (k + 1) * span, si))
        else:  # no word timings: spread the segment evenly
            parts = tokenize(seg["text"])
            if parts:
                span = (seg["end"] - seg["start"]) / len(parts)
                for k, p in enumerate(parts):
                    tokens.append(Token(p, seg["start"] + k * span, seg["start"] + (k + 1) * span, si))
    return tokens


def build_scenes(segments: list[dict[str, Any]], tokens: list[Token], gap: float = 12.0,
                 max_len: float = 120.0, cutoff: float | None = None, cuts: list[float] | None = None,
                 soft_len: float = 45.0, soft_gap: float = 1.5) -> list[Scene]:
    """Dialogue blocks. Hard split at silences > gap or blocks longer than max_len. Once a
    block is soft_len long, also split where the dialogue pauses (>= soft_gap) across a
    picture cut, or (no cut list) pauses for 3 s; keeps scenes small enough to anchor well."""
    scenes: list[Scene] = []
    cur: Scene | None = None

    def cut_between(a: float, b: float) -> bool:
        if cuts is None:
            return b - a >= 3.0
        k = bisect_left(cuts, a)
        return k < len(cuts) and cuts[k] <= b + 0.2

    for si, seg in enumerate(segments):
        if cutoff is not None and seg["start"] >= cutoff:
            break
        soft = (cur is not None and seg["start"] - cur.start >= soft_len and seg["start"] - cur.end >= soft_gap
                and cut_between(cur.end, seg["start"]))
        if cur is None or seg["start"] - cur.end > gap or seg["end"] - cur.start > max_len or soft:
            cur = Scene(id=f"S{len(scenes) + 1:03d}", start=seg["start"], end=seg["end"])
            scenes.append(cur)
        cur.segs.append(si)
        cur.end = max(cur.end, seg["end"])
    # token ranges
    ti = 0
    for sc in scenes:
        while ti < len(tokens) and tokens[ti].seg < sc.segs[0]:
            ti += 1
        sc.tok_from = ti
        while ti < len(tokens) and tokens[ti].seg <= sc.segs[-1]:
            ti += 1
        sc.tok_to = ti
    return scenes


# What the writers are told when the scene text carries subtitles (subocr.py); empty when it does not, so a run without
# the option sends exactly the prompts it always did.
SUB_NOTE = ("说明：台词行后面的“｜字幕：……”是屏幕上自带的中文字幕（字幕组翻好的）；台词本身是语音识别出来的，人名和词句常有识别错误。"
            "人名和含义以字幕为准，日语只用来核对；字幕里有“□”、前后不通顺或和日语意思明显不符时，以日语加上下文为准。"
            "“[字幕 Z012 · 12 秒]”是语音识别没听到、但屏幕上有字幕的对白，当作台词看待；“[画面文字 Z012 · 3 秒]”是画面里的文字"
            "（标题、屏幕、招牌），不是对白。")


def has_subtitles(text: str) -> bool:
    return "｜字幕：" in text or "[字幕 " in text or "[画面文字 " in text


def sub_note(text: str) -> str:
    return SUB_NOTE if has_subtitles(text) else ""


def hms(sec: float) -> str:
    sec = max(0.0, sec)
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def scene_text(scenes: list[Scene], segments: list[dict[str, Any]],
               only: set[str] | None = None, visuals: dict[str, list[dict[str, Any]]] | None = None) -> str:
    """One block per scene: header line, then '  mm:ss text' per dialogue line, with the descriptions
    of dialogue-free stretches ('  mm:ss [画面 V003 · 18 秒] …', ★ = moves the story) in time order."""
    out = []
    for sc in scenes:
        if only is not None and sc.id not in only:
            continue
        out.append(f"{sc.id} [{hms(sc.start)}-{hms(sc.end)}]")
        rows = [(segments[si]["start"], f"  {hms(segments[si]['start'])} "
                 + (f"[{segments[si]['speaker']}] " if segments[si].get("speaker") else "") + segments[si]["text"].strip()
                 + (f" ｜字幕：{segments[si]['zh']}" if segments[si].get("zh") else ""))
                for si in sc.segs]
        for v in (visuals or {}).get(sc.id, []):
            if v.get("kind") == "sub":  # a subtitle no transcript line covers (see subocr.py)
                label = "画面文字" if v.get("screen") else "字幕"
                rows.append((v["start"], f"  {hms(v['start'])} [{label} {v['id']} · {v['end'] - v['start']:.0f} 秒] {v['text']}"))
                continue
            star = "★" if v.get("important") else ""
            # a face code not resolved yet ("〔F07:黑衣男子〕", faces.py) reads as its label
            rows.append((v["start"], f"  {hms(v['start'])} [画面 {v['id']} · {v['end'] - v['start']:.0f} 秒]{star} "
                                     f"{strip_marks(v['text'])}"))
        out += [r for _t, r in sorted(rows, key=lambda x: x[0])]
    return "\n".join(out)


def scene_ids_between(scenes: list[Scene], first: str, last: str) -> list[str]:
    ids = [s.id for s in scenes]
    try:
        a, b = ids.index(first), ids.index(last)
    except ValueError:
        return []
    if a > b:
        a, b = b, a
    return ids[a:b + 1]
