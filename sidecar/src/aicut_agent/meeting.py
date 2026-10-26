"""录音 / 录屏 -> 转写 (local GPU Whisper) -> 总结 / 会议纪要 (LLM).

A recording made by AICut has one 16 kHz WAV per source (``mic_16k.wav`` = me, ``system_16k.wav`` = the
other people, whatever the speakers played) on the same timeline as the deliverable. They are
transcribed separately, so every line knows who spoke ("我" / "对方") without any diarization, and the
echo (my microphone picking up the speakers) is removed afterwards. Any other audio / video file is
transcribed as one source.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import re
import time
from pathlib import Path
from typing import Any

from .ai import asr
from .ai.audio import find_ffmpeg
from .ai.llm import OpenAICompat
from .commentary.media import _run, loudness
from .config import Config
from .tasks import TaskContext

SPEAKERS = {"mic": "我", "system": "对方", "file": "发言"}
LANGUAGES = {  # id -> (whisper language, prompt kind)
    "zh_en": ("zh", "meeting"),  # Chinese with some English (the default)
    "zh": ("zh", "zh"),
    "en": ("en", ""),
    "auto": (None, ""),
}
JUNK = ("谢谢观看", "感谢观看", "请不吝点赞", "字幕由", "字幕志愿者", "Amara.org", "Thanks for watching", "订阅我的频道")


class MeetingError(RuntimeError):
    pass


# --- pure helpers (unit tested) ----------------------------------------------------------------

def clock(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


_SMALL_FORMS = str.maketrans({"\ufe50": "\uff0c", "\ufe51": "\u3001", "\ufe52": ".", "\ufe54": "\uff1b",
                              "\ufe55": "\uff1a", "\ufe56": "\uff1f", "\ufe57": "\uff01", "\ufe59": "\uff08",
                              "\ufe5a": "\uff09"})


def tidy(text: str) -> str:
    """Whisper sometimes answers with the 'small form' punctuation variants - use the normal ones."""
    return text.translate(_SMALL_FORMS).strip()


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


def strip_prompt_echo(text: str, prompt: str, min_run: int = 5) -> str:
    """Whisper repeats its initial prompt when it hears nothing: cut every run of at least ``min_run``
    characters that is copied from the prompt (repeatedly, the echo may come several times); whatever
    is left is the real speech (maybe nothing)."""
    if not prompt or not text:
        return text
    for _ in range(6):
        cut = [False] * len(text)
        for blk in difflib.SequenceMatcher(None, prompt, text, autojunk=False).get_matching_blocks():
            if blk.size >= min_run:
                for k in range(blk.b, blk.b + blk.size):
                    cut[k] = True
        if not any(cut):
            break
        text = "".join(ch for ch, c in zip(text, cut) if not c)
    text = re.sub(r"^[\s,.;:!?\uff0c\u3002\uff1b\uff1a\uff01\uff1f\u3001]+", "", text).strip()
    return text if len(_norm(text)) >= 2 else ""


def is_junk(text: str) -> bool:
    t = text.strip()
    return not _norm(t) or any(j in t for j in JUNK) and len(_norm(t)) < 30


def dedupe_echo(segments: list[dict[str, Any]], window: float = 1.5, ratio: float = 0.5) -> list[dict[str, Any]]:
    """Drops the microphone lines that are just the speakers' sound picked up again."""
    system = [s for s in segments if s["source"] == "system"]
    out = []
    for m in segments:
        if m["source"] != "mic":
            out.append(m)
            continue
        mt = _norm(m["text"])
        echo = False
        for s in system:
            if s["end"] < m["start"] - window or s["start"] > m["end"] + window:
                continue
            st = _norm(s["text"])
            if mt and (mt in st or difflib.SequenceMatcher(None, mt, st).ratio() >= ratio):
                echo = True
                break
        if not echo:
            out.append(m)
    return out


def merge_lines(segments: list[dict[str, Any]], gap: float = 1.2, max_chars: int = 220) -> list[dict[str, Any]]:
    """Chronological lines; neighbouring segments of the same speaker are joined."""
    lines: list[dict[str, Any]] = []
    for s in sorted(segments, key=lambda x: (x["start"], x["end"])):
        text = s["text"].strip()
        if is_junk(text):
            continue
        last = lines[-1] if lines else None
        if last and last["speaker"] == s["speaker"] and s["start"] - last["end"] <= gap \
                and len(last["text"]) + len(text) <= max_chars:
            sep = " " if (last["text"][-1:].isascii() and text[:1].isascii()) else ""
            last["text"] += sep + text
            last["end"] = max(last["end"], s["end"])
        else:
            lines.append({"start": s["start"], "end": s["end"], "speaker": s["speaker"], "text": text})
    return lines


def format_transcript(lines: list[dict[str, Any]], with_speaker: bool = True) -> str:
    return "\n".join(f"[{clock(l['start'])}] " + (f"{l['speaker']}：" if with_speaker else "") + l["text"]
                     for l in lines) + "\n"


def to_srt(lines: list[dict[str, Any]]) -> str:
    def t(sec: float) -> str:
        ms = int(round(sec * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    return "".join(f"{i}\n{t(l['start'])} --> {t(max(l['end'], l['start'] + 0.5))}\n{l['speaker']}：{l['text']}\n\n"
                   for i, l in enumerate(lines, 1))


def chunk_lines(lines: list[dict[str, Any]], max_chars: int = 7000) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    size = 0
    for l in lines:
        n = len(l["text"]) + 14
        if cur and size + n > max_chars:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(l)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


def strip_fence(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*)\n```$", t, re.S)
    return (m.group(1) if m else t).strip()


# --- templates ---------------------------------------------------------------------------------

RULES = """通用规则：
- 只写转写里有的内容，不要编造；转写里没有的信息（负责人、时间、数字）写“未明确”。
- 转写是语音识别的结果，可能有错字、同音字和断句错误，请按上下文理解，人名、术语以“背景信息”为准。
- 英文单词和术语保持原文。使用简体中文。
- “我”是录音的人（麦克风），“对方”是电脑里播放出来的声音（线上会议里的其他人，可能不止一个人，无法区分是谁）；
  不要把“对方”当成一个人，除非背景信息或对话里说了名字。"""

TEMPLATES: dict[str, tuple[str, str]] = {
    "minutes": ("会议纪要", """请根据整理好的各段要点，写一份完整的会议纪要（Markdown）：
# {title}
## 基本信息
（录制时间、时长、参与方说明）
## 摘要
（不超过 200 字，说清楚会议讨论了什么、结论是什么）
## 议题与讨论要点
（按议题分小节，每个议题写：背景、主要观点、分歧；重要处在句末用 (HH:MM:SS) 标出处）
## 决议
（逐条列出已经确定的事情）
## 待办事项
| 事项 | 负责人 | 截止时间 | 备注 |
|---|---|---|---|
## 风险与未决问题
（没有结论的问题、需要跟进的风险）"""),
    "summary": ("摘要", """请写一页以内的摘要（Markdown）：
# {title}
## 一句话总结
## 要点（3-6 条）
## 结论与下一步"""),
    "todo": ("待办事项", """请只整理待办事项（Markdown）：
# {title} - 待办事项
| 事项 | 负责人 | 截止时间 | 来源时间点 | 备注 |
|---|---|---|---|---|
每条待办必须是谈话里明确说到的；没有就写“没有明确的待办事项”。"""),
    "interview": ("访谈整理", """请整理成访谈稿的要点（Markdown）：
# {title}
## 受访者的主要观点
## 按主题整理的问答
（问题 → 回答要点）
## 值得引用的原话
（只引用转写里确有的话，标时间点）"""),
    "lecture": ("课程笔记", """请整理成课程 / 分享的学习笔记（Markdown）：
# {title}
## 主题与目标
## 知识点（分层级的要点）
## 例子与案例
## 复习问题（5 个）"""),
}

MAP_PROMPT = """下面是一段录音转写的一部分（{start} 到 {end}）。请提取这一段的要点，用 Markdown 列表，按时间顺序：
- 讨论的议题
- 关键信息、数据、结论
- 做出的决定
- 待办（谁、做什么、什么时候）
- 提出但没解决的问题
每条尽量带时间点 (HH:MM:SS)。不要写转写里没有的内容。"""


# --- source resolution -------------------------------------------------------------------------

def resolve_source(source: str) -> dict[str, Any]:
    """A recording folder, a media file inside one, or any audio / video file."""
    p = Path(source.strip().strip('"'))
    if not p.exists():
        raise MeetingError(f"找不到：{source}")
    folder = p if p.is_dir() else p.parent
    meta_file = folder / "meta.json"
    if meta_file.exists() and (p.is_dir() or p.name in (json.loads(meta_file.read_text(encoding="utf-8")).get("media_name"),)
                               or p.name.endswith(("_16k.wav", ".mp4", ".m4a", ".mp3", ".wav"))):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        tracks = {k: folder / v for k, v in (meta.get("tracks") or {}).items() if (folder / v).exists()}
        if tracks:
            return {"kind": "session", "folder": folder, "media": meta.get("media") or str(p), "tracks": tracks,
                    "title": meta.get("title") or folder.name, "duration": meta.get("duration") or 0}
    if p.is_dir():
        raise MeetingError("这个文件夹里没有录制的音频（meta.json）；请直接选录音 / 视频文件")
    return {"kind": "file", "folder": p.parent / f"{p.stem}-转写", "media": str(p), "tracks": {}, "title": p.stem,
            "file": p, "duration": 0}


async def extract_audio(cfg: Config, media: Path, dst: Path) -> Path:
    exe, env = find_ffmpeg(cfg)
    rc, _, err = await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-i", str(media), "-vn", "-ac", "1",
                                  "-ar", "16000", "-c:a", "pcm_s16le", str(dst)], env)
    if rc != 0 or not dst.exists():
        raise MeetingError(f"提取音频失败：{err.strip()[-300:]}")
    return dst


# --- transcription -----------------------------------------------------------------------------

def whisper_prompt(cfg: Config, kind: str, context: str) -> str | None:
    if kind == "meeting":
        base = cfg.get("recorder", "meeting_prompt") or ""
    elif kind == "zh":
        base = "以下是普通话的录音，使用简体中文。"
    else:
        return None
    return (base + (" " + context.strip().replace("\n", " ")[:300] if context.strip() else "")).strip() or None


async def transcribe(ctx: TaskContext, cfg: Config, source: str, *, language: str = "zh_en", context: str = "",
                     lo: float = 0, hi: float = 100) -> dict[str, Any]:
    info = resolve_source(source)
    folder: Path = info["folder"]
    folder.mkdir(parents=True, exist_ok=True)
    lang, pkind = LANGUAGES.get(language, LANGUAGES["zh_en"])
    prompt = whisper_prompt(cfg, pkind, context)
    tracks: dict[str, Path] = dict(info["tracks"])
    if not tracks:
        ctx.progress(lo, "提取音频…")
        tracks = {"file": await extract_audio(cfg, info["file"], folder / "audio_16k.wav")}
    segs: list[dict[str, Any]] = []
    todo = []
    for kind, wav in tracks.items():
        level = await loudness(cfg, wav)
        if level is None or level < -55:
            continue  # nothing was said / played on this source
        todo.append((kind, wav))
    if not todo:
        raise MeetingError("录音里没有检测到声音（麦克风静音了？或者没有人说话）")
    for n, (kind, wav) in enumerate(todo):
        a = lo + (hi - lo) * n / len(todo)
        b = lo + (hi - lo) * (n + 1) / len(todo)
        label = SPEAKERS[kind]

        def progress(p: float, msg: str, a=a, b=b, label=label) -> None:
            ctx.progress(-1 if p < 0 else a + (b - a) * p / 100, f"转写“{label}”的声音：{msg}")

        data = await asr.transcribe(cfg, wav, None, lang, progress, prompt=prompt)
        for s in data.get("segments") or []:
            text = strip_prompt_echo(tidy(s.get("text") or ""), prompt or "")
            if text:
                segs.append({"start": float(s["start"]), "end": float(s["end"]), "text": text,
                             "source": kind, "speaker": label})
    segs = dedupe_echo(segs)
    lines = merge_lines(segs)
    if not lines:
        raise MeetingError("没有识别出文字（语言设置对吗？）")
    base = folder / "转写"
    (folder / "转写.txt").write_text(format_transcript(lines, with_speaker=len(todo) > 1 or todo[0][0] != "file"),
                                    encoding="utf-8")
    (folder / "转写.srt").write_text(to_srt(lines), encoding="utf-8", newline="\n")
    (folder / "转写.json").write_text(json.dumps({"title": info["title"], "language": language, "lines": lines},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    del base
    return {"folder": folder, "title": info["title"], "lines": lines, "media": info["media"],
            "txt": str(folder / "转写.txt"), "sources": [k for k, _ in todo]}


# --- summaries ---------------------------------------------------------------------------------

async def ask(cfg: Config, system: str, user: str, max_tokens: int = 3000) -> str:
    last: Exception | None = None
    async with OpenAICompat(cfg, "llm") as api:
        for attempt in range(3):
            try:
                text = await api.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                      cfg.get("llm", "chat_model"), temperature=0.3, max_tokens=max_tokens)
                if text and text.strip():
                    return strip_fence(text)
            except Exception as e:  # noqa: BLE001 - retry rate limits / timeouts
                last = e
            await asyncio_sleep(2 * (attempt + 1))
    raise MeetingError(f"大模型没有返回结果：{str(last)[:200] if last else '空回复'}")


async def asyncio_sleep(sec: float) -> None:
    import asyncio

    await asyncio.sleep(sec)


async def summarize(ctx: TaskContext, cfg: Config, lines: list[dict[str, Any]], *, title: str, templates: list[str],
                    context: str, folder: Path, duration: float, lo: float = 0, hi: float = 100) -> dict[str, str]:
    for t in templates:
        if t not in TEMPLATES:
            raise MeetingError(f"未知的总结模板 {t}（可用：{', '.join(TEMPLATES)}）")
    started = time.strftime("%Y-%m-%d %H:%M", time.localtime(folder.stat().st_mtime)) if folder.exists() else ""
    head = (f"录音标题：{title}\n录制时间：{started}\n时长：{clock(duration or lines[-1]['end'])}\n"
            f"背景信息：{context.strip() or '（没有提供）'}\n")
    chunks = chunk_lines(lines)
    notes_all = ""
    if len(chunks) == 1:
        notes_all = format_transcript(chunks[0])
    else:
        notes = []
        for i, ch in enumerate(chunks):
            ctx.progress(lo + (hi - lo) * 0.6 * i / len(chunks), f"整理第 {i + 1}/{len(chunks)} 段的要点…")
            user = (head + "\n" + MAP_PROMPT.format(start=clock(ch[0]["start"]), end=clock(ch[-1]["end"]))
                    + "\n\n转写：\n" + format_transcript(ch))
            notes.append(f"### {clock(ch[0]['start'])} - {clock(ch[-1]['end'])}\n"
                         + await ask(cfg, "你是专业的会议记录整理员。\n" + RULES, user, 2000))
        notes_all = "\n\n".join(notes)
    out: dict[str, str] = {}
    for n, key in enumerate(templates):
        label, prompt = TEMPLATES[key]
        ctx.progress(lo + (hi - lo) * (0.6 + 0.4 * n / len(templates)), f"写“{label}”…")
        body = ("以下是" + ("整理好的各段要点" if len(chunks) > 1 else "完整转写") + "：\n" + notes_all)
        text = await ask(cfg, "你是专业的会议记录整理员。\n" + RULES,
                         head + "\n" + prompt.replace("{title}", title) + "\n\n" + body, 4000)
        dst = folder / f"{label}.md"
        dst.write_text(text + "\n", encoding="utf-8")
        out[key] = str(dst)
    return out


async def run(ctx: TaskContext, cfg: Config, sc, *, source: str, language: str = "zh_en", summarize_it: bool = True,
              templates: list[str] | None = None, context: str = "", title: str = "") -> dict[str, Any]:
    """Pipeline ``meeting_notes``: transcribe (GPU) and optionally summarize (LLM)."""
    t0 = time.time()
    res = await transcribe(ctx, cfg, source, language=language, context=context, lo=0,
                           hi=70 if summarize_it else 100)
    folder: Path = res["folder"]
    lines = res["lines"]
    files = {"转写": res["txt"]}
    notes: list[str] = []
    made: dict[str, str] = {}
    if summarize_it:
        try:
            made = await summarize(ctx, cfg, lines, title=title or res["title"], templates=templates or ["minutes"],
                                   context=context, folder=folder, duration=lines[-1]["end"], lo=70, hi=100)
        except Exception as e:  # noqa: BLE001 - the transcript is already saved
            notes.append(f"总结失败：{str(e)[:200]}（转写已保存，可以稍后在“转写与总结”里重试）")
    files.update({TEMPLATES[k][0]: v for k, v in made.items()})
    open_path = next(iter(made.values()), res["txt"])
    words = sum(len(l["text"]) for l in lines)
    summary = (f"转写完成：{len(lines)} 段，约 {words} 字，{clock(lines[-1]['end'])}"
               f"（{'、'.join(SPEAKERS[k] for k in res['sources'])}）。\n"
               + "".join(f"{k}：{v}\n" for k, v in files.items()) + "".join(f"注意：{n}\n" for n in notes)
               + f"文件夹：{folder}\n用时 {(time.time() - t0) / 60:.1f} 分钟。")
    return {"summary": summary, "folder": str(folder), "files": files, "open_path": open_path, "lines": len(lines),
            "notes": notes}
