"""一键生成小视频 (文案短视频): background footage + one line of text at a time as subtitles,
optional voice-over, music that fits the words, a look, a title.

    footage (your files, or found on Pexels / Pixabay) -> the AI writes the lines for the
    theme (人生感悟 / 职场 / 励志 / ...) looking at a frame of the footage, or uses your text ->
    voice-over per line (TTS) -> timeline: footage covering the whole length (cropped to fill
    the frame, original sound muted / lowered / kept), a look, a title, one subtitle per line,
    narration levelled to -15 LUFS, music from the library / online / your file under it.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import effects
from .client import ShotcutClient
from .config import Config
from .subtitles import split_sentences, to_srt
from .tasks import TaskContext

FPS = 30
PROFILES = {"landscape": (1920, 1080, "横屏 16:9"), "portrait": (1080, 1920, "竖屏 9:16"),
            "square": (1080, 1080, "方形 1:1")}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
THEMES = ["人生感悟", "职场", "励志", "爱国", "爱情", "亲情", "友情", "治愈", "读书", "旅行", "自然", "哲理"]
MOODS = ["温情", "轻快", "激昂", "感动", "忧伤", "史诗", "治愈", "古风", "科技"]
LOOKS = ["none", "cinematic", "warm", "cool", "vibrant", "dreamy", "vintage", "black_white"]
# voice presets: (label, voice names to try in order; all exist in Azure, the last also in Edge)
VOICES = {
    "deep_male": ("浑厚男声", ["zh-CN-YunzeNeural", "zh-CN-YunjianNeural"]),
    "calm_male": ("沉稳男声（旁白）", ["zh-CN-YunyeNeural", "zh-CN-YunyangNeural"]),
    "sunny_male": ("阳光男声", ["zh-CN-YunxiNeural"]),
    "news_male": ("新闻男声", ["zh-CN-YunyangNeural"]),
    "warm_female": ("温柔女声", ["zh-CN-XiaoxiaoNeural"]),
    "intellectual_female": ("知性女声", ["zh-CN-XiaoruiNeural", "zh-CN-XiaoyiNeural"]),
    "lively_female": ("活泼女声", ["zh-CN-XiaoyiNeural"]),
}
NARRATION_LUFS = -15.0
BGM_UNDER_VOICE = 16.0
INTRO, OUTRO, GAP = 0.6, 1.2, 0.7   # s: before the first line, after the last, between lines


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def collect_videos(items: list[str]) -> list[Path]:
    out: list[Path] = []
    for it in items or []:
        p = Path(str(it).strip().strip('"'))
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in VIDEO_EXT)
        elif p.is_file() and p.suffix.lower() in VIDEO_EXT:
            out.append(p)
    return out


def user_lines(text: str) -> list[str]:
    """The user's own text: one subtitle per line, long lines split at sentence ends."""
    out: list[str] = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        if raw:
            out += [s.strip() for s in split_sentences(raw) if s.strip()] or [raw]
    return out


def cover_rect(src_w: int, src_h: int, W: int, H: int) -> str | None:
    """Size, Position & Rotate rect (in % of the frame) that fills the frame with the source,
    cropping the overflow; None when the aspect already matches."""
    if not src_w or not src_h or abs(src_w / src_h - W / H) < 0.02:
        return None
    s = max(W / src_w, H / src_h)
    wp, hp = src_w * s / W * 100, src_h * s / H * 100
    return f"{(100 - wp) / 2:.4g}%/{(100 - hp) / 2:.4g}%:{wp:.4g}%x{hp:.4g}%"


def timings(durations: list[float]) -> tuple[list[tuple[float, float]], float]:
    """(start, end) of every line and the total length: INTRO, line, GAP, line, ..., OUTRO."""
    spans, t = [], INTRO
    for d in durations:
        spans.append((round(t, 3), round(t + d, 3)))
        t += d + GAP
    return spans, round(t - GAP + OUTRO, 3)


def read_seconds(text: str, base: float = 1.2, per_char: float = 0.28) -> float:
    """How long a line stays on screen without a voice-over."""
    n = len(re.sub(r"\W", "", text))
    return round(max(2.5, base + per_char * n), 2)


def plan_cover(sources: list[tuple[str, float]], total: float) -> list[dict[str, Any]]:
    """Clips (path, in, out, position) one after another until 'total' is covered; sources are
    used in turn and repeated when they run out."""
    clips, pos, i = [], 0.0, 0
    usable = [(p, d) for p, d in sources if d and d > 0.5]
    if not usable:
        raise ValueError("素材视频没有可用的长度")
    while pos < total - 0.04:
        path, dur = usable[i % len(usable)]
        seg = min(dur, total - pos)
        clips.append({"path": path, "in_sec": 0.0, "out_sec": round(seg, 3), "position_sec": round(pos, 3)})
        pos += seg
        i += 1
    return clips


async def _frame(cfg: Config, video: Path, dst: Path, at: float) -> Path | None:
    from .ai.audio import run_ffmpeg

    try:
        await run_ffmpeg(cfg, "-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=640:-2",
                         "-q:v", "4", str(dst))
        return dst if dst.exists() else None
    except RuntimeError:
        return None


async def _plan(writer, cfg: Config, frame: Path | None, *, theme: str, topic: str, lines: int,
                own: list[str], want_title: bool) -> dict[str, Any]:
    import base64

    asks = [f'"mood": "配乐情绪，只能是 {"、".join(MOODS)} 之一"',
            f'"look": "画面调色，只能是 {", ".join(LOOKS)} 之一（none = 原色）"',
            '"music_query": "在免费配乐网站搜索这首配乐用的英文关键词，2-4 个词，例如 calm piano emotional"']
    if want_title:
        asks.append('"title": "视频标题，4-10 字"')
    if not own:
        asks.append(f'"lines": [正好 {lines} 句文案，每句 8-20 字，一句一个意思，前后连贯、层层递进，'
                    f'最后一句收束点题；口语自然，不要编号、不要引号、不要表情]')
    brief = (f"主题：{theme or '人生感悟'}。" + (f"具体内容 / 要求：{topic}。" if topic else "")
             + (f"\n文案已经定好：\n" + "\n".join(own) if own else ""))
    text = (f"要做一条文案类短视频：背景是一段视频画面，字幕一次显示一句文案，配乐和配音要贴合文案的情绪。\n{brief}\n"
            "文案要和画面意境相符；不要编造具体人名、数字、新闻事实。\n输出 JSON：{" + ", ".join(asks) + "}")
    content: Any = text
    if frame:
        content = [{"type": "text", "text": text + "\n下面是背景画面的一帧："},
                   {"type": "image_url", "image_url": {
                       "url": "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()}}]
    return await writer.ask_json("你是短视频文案和编导，文字有感染力但不浮夸。只输出 JSON。", content,
                                 vision=bool(frame))


async def _voice(cfg: Config, engine: str, preset: str, explicit: str | None) -> list[str]:
    from .ai import tts

    if explicit:
        return [explicit]
    if engine == "openai" or preset not in VOICES:
        return [tts.default_voice(cfg, engine)]
    names = VOICES[preset][1]
    return names[-1:] if engine == "edge" else names


async def make_short_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *,
                           videos: list[str] | None = None, stock_query: str = "", theme: str = "人生感悟",
                           topic: str = "", text: str = "", lines: int = 6, orientation: str = "portrait",
                           original_audio: str = "mute", voice: str = "deep_male", voice_name: str | None = None,
                           engine: str | None = None, rate: float | None = None, bgm: dict[str, Any] | None = None,
                           subtitle_template: str = "", look: str = "auto", title: str = "",
                           title_mode: str = "auto", output_dir: str | None = None,
                           force: bool = False, export: bool = True, visual: str = "footage",
                           muse_style: str = "写实电影") -> dict[str, Any]:
    from .ai.audio import wav_duration
    from .commentary.media import probe

    t0 = time.time()
    if orientation not in PROFILES:
        raise ValueError(f"orientation 只能是 {', '.join(PROFILES)}")
    if original_audio not in ("mute", "low", "keep"):
        raise ValueError("original_audio 只能是 mute / low / keep")
    W, H, oname = PROFILES[orientation]
    bgm = bgm or {"mode": "auto"}
    notes: list[str] = []
    lines = max(2, min(20, int(lines or 6)))

    if visual not in ("footage", "muse"):
        raise ValueError("visual 只能是 footage（素材 / 在线素材）或 muse（Muse AI 生成画面）")
    use_muse = visual == "muse"

    # 1. footage ------------------------------------------------------------------------
    files = [] if use_muse else collect_videos(videos or [])
    credits: list[str] = []
    if use_muse:
        pass
    elif not files:
        if not stock_query.strip():
            raise ValueError("请给出背景视频（文件或文件夹），或者在线素材的搜索词（stock_query）")
        from . import stock

        ctx.progress(2, f"在线找背景视频“{stock_query}”…")
        res = await stock.search(cfg, stock_query, "video", orientation=orientation if orientation != "square" else None,
                                 min_sec=6, count=6)
        if not res["items"]:
            raise RuntimeError("在线没找到合适的背景视频：" + "；".join(res["notes"]))
        for k, it in enumerate(res["items"][:3]):
            ctx.progress(4 + 4 * k, f"下载背景视频 {k + 1}/3…")
            got = await stock.download(cfg, it["id"], "hd")
            files.append(Path(got["path"]))
            credits.append(got["credit"])
    from .stock import library_dir

    in_library = bool(files) and str(files[0].resolve()).lower().startswith(str(library_dir(cfg).resolve()).lower())
    out = Path(output_dir) if output_dir else (
        Path.home() / "Videos" / "AICut小视频" / f"{_stamp()}" if use_muse or credits or in_library
        else files[0].parent / f"aicut小视频-{_stamp()}")
    out.mkdir(parents=True, exist_ok=True)
    info = []
    for f in files:
        p = await probe(cfg, f)
        info.append((str(f), float(p.get("duration") or 0), int(p.get("width") or 0), int(p.get("height") or 0)))

    # 2. text, mood, look, title ------------------------------------------------------------
    own = user_lines(text)
    want_title = title_mode == "auto" and not title
    plan: dict[str, Any] = {}
    writer = None
    ctx.progress(12, "AI 写文案、选配乐情绪和调色…" if not own else "AI 选配乐情绪和调色…")
    try:
        from .commentary.writer import Writer

        writer = Writer(cfg)
        frame = await _frame(cfg, files[0], out / "frame.jpg", min(2.0, info[0][1] / 3)) if files else None
        plan = await _plan(writer, cfg, frame, theme=theme, topic=topic, lines=lines, own=own, want_title=want_title)
    except Exception as e:  # noqa: BLE001 - own text still works without the AI
        if not own:
            raise RuntimeError(f"AI 写文案失败：{str(e)[:200]}（检查 AI 设置 > 大模型，或者自己填文案）") from e
        notes.append(f"AI 规划没有完成（{str(e)[:100]}），用了默认的配乐情绪和调色")
    texts = own or [re.sub(r'^[\d\s.、:："“”]+', "", str(x)).strip().strip('"“”') for x in (plan.get("lines") or [])]
    texts = [t for t in texts if t][:30]
    if not texts:
        raise RuntimeError("没有拿到文案")
    mood = plan.get("mood") if plan.get("mood") in MOODS else "温情"
    if look == "auto":
        look = plan.get("look") if plan.get("look") in LOOKS else "cinematic"
    if look not in ("none", "") and (look not in effects.PRESETS or effects.PRESETS[look].kind != "look"):
        raise ValueError(f"未知的调色风格 {look}")
    if want_title:
        title = str(plan.get("title") or "").strip()[:16]
    if title_mode == "none":
        title = ""

    # 3. voice-over -----------------------------------------------------------------------
    narr: list[dict[str, Any] | None] = [None] * len(texts)
    voice_used = ""
    if voice != "none":
        from .ai import tts

        engine = engine or cfg.get("tts", "engine")
        rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
        candidates = await _voice(cfg, engine, voice, voice_name)
        for k, line in enumerate(texts):
            ctx.progress(20 + 25 * k / len(texts), f"配音 {k + 1}/{len(texts)}（{VOICES.get(voice, (voice,))[0]}）…")
            wav = out / f"voice-{k:02d}.wav"
            last_err: Exception | None = None
            for name in ([voice_used] if voice_used else candidates):
                try:
                    await tts.synthesize_to_wav(cfg, engine, line, name, rate, wav)
                    voice_used = name
                    last_err = None
                    break
                except Exception as e:  # noqa: BLE001 - try the next voice of the preset
                    last_err = e
            if last_err:
                raise RuntimeError(f"配音失败：{str(last_err)[:200]}")
            narr[k] = {"path": str(wav), "dur": wav_duration(wav)}
    durations = [max(1.2, x["dur"]) if x else read_seconds(t) for x, t in zip(narr, texts)]
    spans, total = timings(durations)

    if use_muse:  # one 10-second Muse clip per 10 seconds of the video, matching those lines
        files = await _muse_footage(ctx, cfg, writer, texts, spans, total, theme=theme, topic=topic,
                                    orientation=orientation, style=muse_style, notes=notes)
        for f in files:
            p = await probe(cfg, f)
            info.append((str(f), float(p.get("duration") or 0), int(p.get("width") or 0), int(p.get("height") or 0)))

    # 4. timeline: footage ------------------------------------------------------------------
    ctx.progress(48, "在 AICut 里搭建时间线…")
    await sc.call("project.new", force=force, profile={"width": W, "height": H, "fps": FPS})
    plan_clips = plan_cover([(p, d) for p, d, _w, _h in info], total)
    first = await sc.call("timeline.insert", path=plan_clips[0]["path"], in_sec=0, out_sec=plan_clips[0]["out_sec"])
    v_track = first["track"]
    if len(plan_clips) > 1:
        await sc.call("timeline.place_clips", track=v_track, clips=plan_clips[1:], label="AI 小视频：画面")
    await sc.call("timeline.track", track=v_track, name="画面")
    st = await sc.call("timeline.state", blanks=False, verbose=False)
    vclips = st["tracks"][v_track]["clips"]
    dims = {p: (w, h) for p, _d, w, h in info}
    calls = []
    for c in vclips:
        src = next((p for p in dims if Path(p).resolve() == Path(c["resource"]).resolve()), None)
        rect = cover_rect(*dims[src], W, H) if src else None
        if rect:
            calls.append({"method": "filter.add", "params": {"uuid": c["uuid"], "id": "affineSizePosition", "properties": {
                "transition.rect": rect, "transition.fill": 1, "transition.distort": 0,
                "transition.valign": "middle", "transition.halign": "center"}}})
        if original_audio == "low":
            calls.append({"method": "timeline.gain", "params": {"uuid": c["uuid"], "gain_db": -18}})
    if look and look != "none":
        specs = effects.build(look, 0.5)
        if orientation != "landscape":  # the vignette is a circle: a dark ring on tall frames
            specs = [s for s in specs if s.get("id") != "vignette"]
        calls += [{"method": "filter.add", "params": {"track": v_track, **s}} for s in specs]
    if calls:
        await sc.call("edit.batch", label="AI 小视频：铺满画面和调色", calls=calls)
    if original_audio == "mute":
        await sc.call("timeline.track", track=v_track, mute=True)
    await sc.call("timeline.fade", uuid=vclips[0]["uuid"], in_sec=0.6)
    await sc.call("timeline.fade", uuid=vclips[-1]["uuid"], out_sec=min(1.2, total / 4))

    # title
    if title:
        box = "10%/12%:80%x9%" if orientation == "portrait" else "15%/12%:70%x14%"
        txt = await sc.call("timeline.add_text", text=title, position_sec=0.2, duration_sec=min(3.0, total / 3),
                            font="Microsoft YaHei", color="#ffffffff", outline_color="#cc000000", outline=4,
                            halign="center", valign="middle", geometry=box)
        await sc.call("edit.batch", label="AI 小视频：标题", calls=[
            {"method": "filter.add", "params": {"uuid": txt["uuid"], **s}} for s in effects.build("pop_in", 0.6, 0.5)])
        await sc.call("timeline.fade", uuid=txt["uuid"], out_sec=0.4)

    # 5. narration + one subtitle per line ----------------------------------------------------
    ctx.progress(55, "放置配音和字幕…")
    if any(narr):
        from .commentary.media import loudness

        a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        clips = []
        for (a, _b), x in zip(spans, narr):
            if x:
                lufs = await loudness(cfg, Path(x["path"]))
                gain = max(-12.0, min(12.0, NARRATION_LUFS - lufs)) if lufs is not None else 0.0
                clips.append({"path": x["path"], "in_sec": 0, "out_sec": round(x["dur"], 3), "position_sec": a,
                              "gain_db": round(gain, 1)})
        await sc.call("timeline.place_clips", track=a_track, clips=clips, label="AI 小视频：配音")
        await sc.call("timeline.track", track=a_track, name="配音")
    cues = [{"start": a, "end": round(b + GAP * 0.6, 3), "text": t} for (a, b), t in zip(spans, texts)]
    srt = out / "文案.srt"
    srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
    imported = await sc.call("subtitles.import", path=str(srt), name="文案字幕", language="chi")
    style = await _subtitle_style(cfg, subtitle_template, orientation, notes)
    await sc.call("subtitles.burn_in", name=imported["name"], **style)

    # 6. music ------------------------------------------------------------------------------
    music, music_note = await _music(ctx, cfg, bgm, mood, str(plan.get("music_query") or ""), total, notes, credits)
    if music:
        ctx.progress(80, "整平配乐电平并放到音频轨…")
        from .commentary import mix as mix_lib

        if any(narr) or original_audio == "keep":
            levelled = await mix_lib.level_bgm(cfg, music, out)
            gain = NARRATION_LUFS - BGM_UNDER_VOICE - (-23.0)
        else:
            levelled, gain = await mix_lib.level_bgm(cfg, music, out, lufs=-14.5, true_peak=-1.5), 0.0
        mdur = (await probe(cfg, levelled))["duration"] or total
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        mclips, pos = [], 0.0
        while pos < total - 0.05:
            seg = min(mdur, total - pos)
            mclips.append({"path": str(levelled), "in_sec": 0, "out_sec": round(seg, 3), "position_sec": round(pos, 3),
                           "gain_db": gain})
            pos += seg
        await sc.call("timeline.place_clips", track=m_track, clips=mclips, label="AI 小视频：配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        placed = st["tracks"][m_track]["clips"]
        if placed:
            await sc.call("timeline.fade", uuid=placed[0]["uuid"], in_sec=0.5)
            await sc.call("timeline.fade", uuid=placed[-1]["uuid"], out_sec=min(2.5, total / 4))

    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title or texts[0][:12]).strip("_")[:40] or "小视频"
    project = out / f"{safe}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    (out / "文案.txt").write_text("\n".join(([title] if title else []) + texts), encoding="utf-8")
    if credits:
        (out / "素材署名.txt").write_text("\n".join(credits), encoding="utf-8")
    video: str | None = None
    export_line = "时间线上可以直接改字、换配乐；满意后 AI > 快速导出 MP4。"
    if export:
        from .pipelines import export_result

        video, export_line = await export_result(ctx, sc, out / f"{safe}.mp4", 88, 99.5, cfg)
        if video:
            export_line += "\n时间线上还可以改字、换配乐，改完要重新导出（AI > 快速导出 MP4）。"
    vlabel = "无" if voice == "none" else f"{VOICES.get(voice, (voice,))[0]}（{voice_used}）"
    summary = (f"小视频完成：{total:.1f} 秒，{oname}，{len(texts)} 句文案。\n"
               f"标题：{title or '无'}；调色：{effects.PRESETS[look].label if look in effects.PRESETS else '原色'}；"
               f"原声：{ {'mute': '已去掉', 'low': '压低 18 dB', 'keep': '保留'}[original_audio]}；配音：{vlabel}；"
               f"配乐：{music_note}（情绪：{mood}）。\n文案：\n" + "\n".join(f"  {t}" for t in texts) + "\n"
               + ("".join(f"注意：{x}\n" for x in notes))
               + (f"背景视频来自在线素材，署名见 {out / '素材署名.txt'}\n" if credits else "")
               + f"工程已保存：{project}\n用时 {time.time() - t0:.0f} 秒。\n" + export_line)
    return {"summary": summary, "project": str(project), "video": video, "duration_sec": total, "lines": texts,
            "title": title,
            "mood": mood, "look": look, "voice": voice_used, "music": str(music) if music else None,
            "videos": [str(f) for f in files], "notes": notes, "llm_calls": writer.calls if writer else 0}


def muse_chunks(texts: list[str], spans: list[tuple[float, float]], total: float, limit: int) -> list[str]:
    """The lines shown in each 10-second window (one Muse clip each, at most 'limit' clips; the
    clips repeat when the video is longer)."""
    import math

    n = max(1, min(limit, math.ceil(total / 10.0)))
    chunks = []
    for k in range(n):
        a, b = k * 10.0, (k + 1) * 10.0
        got = [t for t, (s, e) in zip(texts, spans) if s < b and e > a]
        chunks.append("".join(got) if got else (chunks[-1] if chunks else texts[0]))
    return chunks


async def _muse_footage(ctx: TaskContext, cfg: Config, writer, texts: list[str], spans, total: float, *,
                        theme: str, topic: str, orientation: str, style: str, notes: list[str]) -> list[Path]:
    import json

    from .muse import plan as mplan
    from .muse.run import generate, max_clips, short_hash

    orient = "landscape" if orientation == "landscape" else "portrait"  # Muse has no square: crop a portrait clip
    chunks = muse_chunks(texts, spans, total, max_clips(cfg))
    work = Path.home() / "Videos" / "AICut小视频" / "muse" / short_hash(texts, theme, topic, orient, style)
    cache = work / "prompts.json"
    if cache.exists():
        scenes = json.loads(cache.read_text(encoding="utf-8"))
    else:
        ctx.progress(46, f"AI 写 {len(chunks)} 段背景画面的提示词…")
        if writer is None:
            from .commentary.writer import Writer

            writer = Writer(cfg)
        visuals = await mplan.short_video_visuals(writer, chunks, theme=theme, topic=topic, orientation=orient)
        scenes = [{"prompt": mplan.compose(v, orientation=orient, style=style), "name": f"bg_{k + 1:02d}"}
                  for k, v in enumerate(visuals)]
        work.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(scenes, ensure_ascii=False, indent=1), encoding="utf-8")
    res = await generate(ctx, cfg, scenes, work, lo=47, hi=48, label="Muse 生成背景画面")
    if total > 10.0 * len(scenes) + 0.5:
        notes.append(f"视频 {total:.0f} 秒，Muse 背景只生成了 {len(scenes)} 段（上限），后面的画面是重复使用的")
    return [Path(c) for c in res["clips"]]


async def _subtitle_style(cfg: Config, template: str, orientation: str, notes: list[str]) -> dict[str, Any]:
    from . import templates
    from .pipelines import subtitle_style

    style = subtitle_style(cfg)
    if template:
        try:
            t = templates.get(template)
            if t["kind"] == "subtitle_style":
                style.update({k: v for k, v in t["data"].items() if v not in (None, "")})
            else:
                notes.append(f"“{template}”不是字幕样式模板，用了默认样式")
        except templates.TemplateError as e:
            notes.append(str(e))
    # one line at a time, in the middle-lower part (short-video apps cover the bottom of a
    # portrait frame with their own buttons and text), larger than dialogue subtitles
    style["geometry"] = {"portrait": "8%/64%:84%x11%", "square": "8%/70%:84%x13%"}.get(orientation, "10%/72%:80%x14%")
    return style


async def _music(ctx: TaskContext, cfg: Config, bgm: dict[str, Any], mood: str, query: str, total: float,
                 notes: list[str], credits: list[str]) -> tuple[Path | None, str]:
    mode = bgm.get("mode", "auto")
    mood = bgm.get("mood") or mood
    if mode == "none":
        return None, "无"
    if mode == "files":
        f = Path((bgm.get("files") or [""])[0])
        if not f.exists():
            raise FileNotFoundError(f"找不到配乐：{f}")
        return f, f.stem
    if mode in ("auto", "library"):
        from .commentary import bgm as bgm_lib

        folder = str(bgm.get("library") or "").strip().strip('"')
        if folder:  # a library folder chosen for this video (instead of AI 设置 > 解说 > 配乐曲库)
            if not Path(folder).is_dir():
                raise FileNotFoundError(f"找不到曲库目录：{folder}")
            tracks = bgm_lib.scan_library(Path(folder))
            if not tracks:
                notes.append(f"曲库目录里没有找到音乐文件：{folder}")
        else:
            tracks = bgm_lib.library_tracks(cfg)
        pick = bgm_lib.pick_for_acts(tracks, [mood], [], seed=int(time.time()))[0] if tracks else None
        if pick:
            return Path(pick["path"]), f"{pick['title']}（曲库）"
        if mode == "library":
            notes.append("曲库里没有配乐，视频没有配乐")
            return None, "无"
    # online
    from . import stock

    from .commentary.bgm import MOOD_WORDS

    q = bgm.get("query") or query or " ".join(w for w in MOOD_WORDS.get(mood, [mood]) if w.isascii())[:40] or "calm"
    ctx.progress(75, f"在线找配乐“{q}”…")
    try:
        res = await stock.search(cfg, q, "music", min_sec=min(60.0, total), count=6,
                                 commercial_ok=bool(bgm.get("commercial_ok")))
        if not res["items"]:
            notes.append("在线没找到配乐：" + "；".join(res["notes"]))
            return None, "无"
        got = await stock.download(cfg, res["items"][0]["id"])
        credits.append(got["credit"])
        return Path(got["path"]), f"{got['item']['title']}（在线：{got['item']['provider']}，{got['item']['license']}）"
    except stock.StockError as e:
        notes.append(f"在线找配乐失败：{e}")
        return None, "无"
