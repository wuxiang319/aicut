"""一键图片成片: a set of photos -> an editable slideshow project.

photos -> upright, frame-sized copies (blurred background / crop / fit) -> optional AI pass
(vision: what each photo shows + a caption; text: title, mood, look, order, narration) ->
music from the BGM library (or given / none) with beat analysis -> shot lengths so every
transition is centred on a beat -> timeline: photos with motion presets and wipes, a look on
the whole track, title, captions or narration (TTS) with subtitles, levelled music with fades.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import beats as beats_lib
from . import effects, photos
from .client import ShotcutClient
from .config import Config
from .subtitles import to_srt
from .tasks import TaskContext

FPS = 30
VISION_BATCH = 8
LOOKS_FOR_AI = ["none", "cinematic", "warm", "cool", "vibrant", "dreamy", "vintage", "black_white"]
MOTION_CYCLE = ["ken_burns_in", "pan_left", "ken_burns_out", "pan_right", "pan_up", "ken_burns_in",
                "pan_down", "ken_burns_out"]
MOODS = ["温情", "轻快", "激昂", "感动", "忧伤", "史诗", "悬疑", "古风", "科技"]
NARRATION_LUFS = -15.0   # narration level (web delivery, music underneath)
BGM_UNDER_VOICE = 16.0   # dB the music sits under the narration


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def snap_cuts(ideal: list[float], beat_times: list[float], min_gap: float) -> list[float]:
    """Moves each ideal cut to the nearest beat (keeping cuts increasing and min_gap apart)."""
    out: list[float] = []
    prev = 0.0
    for x in ideal:
        cands = [b for b in beat_times if b >= prev + min_gap and abs(b - x) <= 1.0]
        t = min(cands, key=lambda b: abs(b - x)) if cands else max(x, prev + min_gap)
        out.append(round(t, 3))
        prev = t
    return out


def motion_for(i: int, motion: str) -> str | None:
    if motion == "none":
        return None
    if motion in effects.PRESETS and effects.PRESETS[motion].kind == "motion":
        return motion
    return MOTION_CYCLE[i % len(MOTION_CYCLE)]


def caption_spans(cuts: list[float], end: float, overlap: float) -> list[tuple[float, float]]:
    """When each photo is on screen on its own (between the transitions around it)."""
    points = [0.0] + cuts + [end]
    spans = []
    for i in range(len(points) - 1):
        a = points[i] + (overlap / 2 if i > 0 else 0.0) + 0.15
        b = points[i + 1] - (overlap / 2 if i < len(points) - 2 else 0.0) - 0.15
        spans.append((round(a, 3), round(max(a + 0.5, b), 3)))
    return spans


async def _ai_describe(writer, cfg: Config, files: list[Path], ctx: TaskContext, lo: float, hi: float,
                       extra: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"i": i, "desc": "", "caption": ""} for i in range(len(files))]
    for b0 in range(0, len(files), VISION_BATCH):
        batch = list(range(b0, min(len(files), b0 + VISION_BATCH)))
        ctx.progress(lo + (hi - lo) * b0 / len(files), f"AI 看图 {b0 + 1}~{batch[-1] + 1}/{len(files)}…")
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "下面是要做成短视频的几张照片。逐张看图，输出 JSON："
            '{"photos": [{"i": 编号, "desc": "画面内容，30 字内：人物、场景、动作、情绪", '
            '"caption": "这张照片的一句短字幕，12 字内，自然口语，不要写“照片里”"}]}'
            "\n只写画面里看得到的，不要编造事件；证件、票据等照片里的个人信息（姓名、号码）不要写进字幕。"
            + (f"\n用户要求：{extra}" if extra else ""))}]
        for i in batch:
            content.append({"type": "text", "text": f"照片 {i}"})
            content.append({"type": "image_url", "image_url": {"url": await photos.thumbnail(cfg, files[i])}})
        data = await writer.ask_json("你是短视频剪辑师，擅长看图写字幕。只输出 JSON。", content, vision=True)
        for item in (data.get("photos") or []):
            try:
                i = int(item.get("i"))
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(files):
                out[i].update(desc=str(item.get("desc") or "")[:80], caption=str(item.get("caption") or "")[:20])
    return out


async def _ai_plan(writer, described: list[dict[str, Any]], want: dict[str, bool], seconds: float,
                   extra: str, orientation: str) -> dict[str, Any]:
    lines = "\n".join(f"照片 {d['i']}：{d['desc']}" for d in described)
    asks = ['"title": "视频标题，10 字内，有画面感"',
            f'"mood": "配乐情绪，只能是 {"、".join(MOODS)} 之一"',
            f'"look": "整体调色风格，只能是 {", ".join(LOOKS_FOR_AI)} 之一（none = 保持原色）"']
    if want["order"]:
        asks.append('"order": [按讲故事的顺序排列的照片编号，每张恰好出现一次]')
    if want["narration"]:
        chars = max(6, round(seconds * 4))
        asks.append(f'"lines": [{{"i": 照片编号, "text": "这张照片配的旁白，约 {chars} 字，第一人称或旁观叙述，前后连贯"}}]')
    rules = ("规则：只根据画面里看得到的内容和用户要求写，不要编造照片里没有的事件和人物关系；"
             "看不确定的就写得含蓄；证件、票据上的姓名和号码不要写进文字。")
    user = (f"要用这些照片做一个{photos.PROFILES[orientation]['name']}短视频，每张约 {seconds:g} 秒。\n{lines}\n"
            + (f"用户要求：{extra}\n" if extra else "") + rules + "\n"
            + "输出 JSON：{" + ", ".join(asks) + "}")
    return await writer.ask_json("你是短视频编导。只输出 JSON。", user)


async def make_photo_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *,
                           images: list[str], orientation: str = "landscape", seconds: float = 3.0,
                           order: str = "given", fit: str = "blur", look: str = "auto",
                           motion: str = "auto", transition: str = "random", transition_sec: float = 0.8,
                           bgm: dict[str, Any] | None = None, beat_sync: bool = True,
                           title: str = "", title_mode: str = "auto", captions: bool = False,
                           narration: bool = False, engine: str | None = None, voice: str | None = None,
                           rate: float | None = None, extra: str = "", output_dir: str | None = None,
                           force: bool = False, export: bool = True) -> dict[str, Any]:
    t0 = time.time()
    if orientation not in photos.PROFILES:
        raise ValueError(f"orientation 只能是 {', '.join(photos.PROFILES)}")
    files = photos.collect(images)
    if not files:
        raise RuntimeError("没有找到图片（支持 jpg / png / webp / bmp / tif）")
    seconds = max(0.8, float(seconds))
    transition = transition or "none"
    d = 0.0 if transition == "none" or len(files) < 2 else min(float(transition_sec), seconds * 0.45)
    bgm = bgm or {"mode": "auto"}
    notes: list[str] = []
    if order == "time":
        files = photos.sort_by_time(files)

    out = Path(output_dir) if output_dir else files[0].parent / f"aicut成片-{_stamp()}"
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    # 1. AI pass ----------------------------------------------------------------------
    want = {"order": order == "ai", "narration": bool(narration)}
    need_ai = (want["order"] or narration or captions or look == "auto"
               or (title_mode == "auto" and not title) or bgm.get("mode") == "auto")
    described = [{"i": i, "desc": "", "caption": ""} for i in range(len(files))]
    plan: dict[str, Any] = {}
    writer = None
    if need_ai:
        try:
            from .commentary.writer import Writer

            writer = Writer(cfg)
            described = await _ai_describe(writer, cfg, files, ctx, 2, 30, extra)
            ctx.progress(31, "AI 规划标题、配乐情绪和调色" + ("、顺序" if want["order"] else "")
                         + ("、旁白" if narration else "") + "…")
            plan = await _ai_plan(writer, described, want, seconds, extra, orientation)
        except Exception as e:  # noqa: BLE001 - the video can still be made without the AI pass
            notes.append(f"AI 看图/规划没有完成（{str(e)[:120]}），已按默认设置制作")
            plan = {}
    if want["order"] and plan.get("order"):
        seq = [int(i) for i in plan["order"] if str(i).isdigit() and 0 <= int(i) < len(files)]
        seen: set[int] = set()
        seq = [i for i in seq if not (i in seen or seen.add(i))]
        seq += [i for i in range(len(files)) if i not in seen]
        files = [files[i] for i in seq]
        described = [{**described[i], "i": k} for k, i in enumerate(seq)]
        if plan.get("lines"):
            remap = {old: new for new, old in enumerate(seq)}
            plan["lines"] = [{**ln, "i": remap.get(int(ln.get("i", -1)), -1)} for ln in plan["lines"]
                             if str(ln.get("i", "")).lstrip("-").isdigit()]
    n = len(files)
    if title_mode == "auto" and not title:
        title = str(plan.get("title") or "").strip()[:20]
    if title_mode == "none":
        title = ""
    mood = plan.get("mood") if plan.get("mood") in MOODS else "温情"
    if look == "auto":
        look = plan.get("look") if plan.get("look") in LOOKS_FOR_AI else "none"
    if look not in ("none", "") and (look not in effects.PRESETS or effects.PRESETS[look].kind != "look"):
        raise ValueError(f"未知的风格 {look}")

    # 2. frame-sized photos --------------------------------------------------------------
    prof = photos.PROFILES[orientation]
    W, H = prof["width"], prof["height"]
    prepared: list[Path] = []
    for i, f in enumerate(files):
        ctx.progress(33 + 12 * i / n, f"处理照片 {i + 1}/{n}（{ {'blur': '模糊背景', 'crop': '裁剪铺满', 'fit': '完整显示'}.get(fit, fit)}）…")
        prepared.append(await photos.prepare(cfg, f, frames_dir / f"{i:03d}.jpg", W, H, fit))

    # 3. narration --------------------------------------------------------------------
    narr: list[dict[str, Any] | None] = [None] * n
    if narration:
        from .ai import tts
        from .ai.audio import wav_duration

        lines = {int(ln["i"]): str(ln.get("text") or "").strip() for ln in (plan.get("lines") or [])
                 if isinstance(ln.get("i"), int) or str(ln.get("i", "")).isdigit()}
        if not lines:
            notes.append("没有拿到旁白文案，已改为不配旁白")
        engine = engine or cfg.get("tts", "engine")
        voice = voice or tts.default_voice(cfg, engine)
        rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
        for k, (i, text) in enumerate(sorted(lines.items())):
            if not text or not 0 <= i < n:
                continue
            ctx.progress(46 + 10 * k / max(1, len(lines)), f"合成旁白 {k + 1}/{len(lines)}（{engine}）…")
            wav = await tts.synthesize_to_wav(cfg, engine, text, voice, rate, out / f"narr-{i:03d}.wav")
            narr[i] = {"text": text, "path": str(wav), "dur": wav_duration(wav)}

    # 4. music + shot lengths -----------------------------------------------------------
    music: Path | None = None
    if bgm.get("mode") == "files" and bgm.get("files"):
        music = Path(bgm["files"][0])
        if not music.exists():
            raise FileNotFoundError(f"找不到配乐：{music}")
    elif bgm.get("mode") == "auto":
        from .commentary import bgm as bgm_lib

        tracks = bgm_lib.library_tracks(cfg, str(bgm.get("library") or ""))
        pick = bgm_lib.pick_for_acts(tracks, [mood], [])[0] if tracks else None
        if pick:
            music = Path(pick["path"])
        else:
            notes.append("没有找到曲库（AI 设置 > 一键解说 > BGM 曲库目录），视频没有配乐")
    need = [max(seconds, (x["dur"] + 0.9) if x else 0.0) for x in narr]
    ideal, acc = [], 0.0
    for L in need[:-1]:
        acc += L
        ideal.append(acc)
    total = acc + need[-1]
    beat_info: dict[str, Any] | None = None
    cuts = ideal
    if music and beat_sync and n > 1:
        ctx.progress(57, "分析配乐节拍（卡点）…")
        try:
            beat_info = await beats_lib.analyze(cfg, music)
            if narration:
                cuts = snap_cuts(ideal, beat_info["beats"], max(d + 0.4, 1.0))
            else:
                cuts = beats_lib.plan_cuts(beat_info["beats"], beat_info["strength"], 0.0, n, seconds)
            last = cuts[-1] if cuts else 0.0
            total = beats_lib.end_on_beat(beat_info["beats"], last + need[-1] * 0.8, last + need[-1] * 1.3)
            if total <= last + d + 0.5:
                total = last + need[-1]
        except Exception as e:  # noqa: BLE001
            notes.append(f"没有做卡点（{str(e)[:120]}）")
            cuts, beat_info = ideal, None
    lengths = beats_lib.shot_lengths(cuts, 0.0, total, d)
    if min(lengths) <= d + 0.2:
        d = 0.0
        lengths = beats_lib.shot_lengths(cuts, 0.0, total, 0.0)
        notes.append("照片时长太短，没有加转场")

    # 5. timeline ---------------------------------------------------------------------
    ctx.progress(60, "在 AICut 里搭建时间线…")
    await sc.call("project.new", force=force, profile={"width": W, "height": H, "fps": FPS})
    first = await sc.call("timeline.insert", path=str(prepared[0]), duration_sec=lengths[0])
    track = first["track"]
    uuids = [first["uuid"]]
    if n > 1:
        res = await sc.call("edit.batch", label="AI 成片：照片", calls=[
            {"method": "timeline.insert", "params": {"path": str(p), "track": track, "duration_sec": L}}
            for p, L in zip(prepared[1:], lengths[1:])])
        uuids += [r["uuid"] for r in res["results"]]
    await sc.call("timeline.track", track=track, name="照片")
    wipes: list[str] = []
    if d > 0:
        ctx.progress(66, f"添加 {n - 1} 个转场…")
        import random

        rng = random.Random()
        calls = []
        for u in uuids[1:]:
            res_ = effects.transition_resource(transition, rng)
            params: dict[str, Any] = {"uuid": u, "duration_sec": d, "ripple": True, "resource": res_}
            if res_:
                params["softness"] = 0.2
            calls.append({"method": "timeline.add_transition", "params": params})
            wipes.append(res_ or "dissolve")
        await sc.call("edit.batch", label="AI 成片：转场", calls=calls)
    ctx.progress(70, "添加运动和调色…")
    calls = []
    motions = []
    for i, u in enumerate(uuids):
        m = motion_for(i, motion)
        motions.append(m or "")
        if m:
            calls += [{"method": "filter.add", "params": {"uuid": u, **spec}} for spec in effects.build(m, 0.5)]
    if look and look != "none":
        calls += [{"method": "filter.add", "params": {"track": track, **spec}} for spec in effects.build(look, 0.5)]
    if calls:
        await sc.call("edit.batch", label="AI 成片：运动和调色", calls=calls)
    await sc.call("timeline.fade", uuid=uuids[0], in_sec=0.5)
    await sc.call("timeline.fade", uuid=uuids[-1], out_sec=min(1.0, lengths[-1] / 3))

    if title:
        ctx.progress(74, f"添加标题“{title}”…")
        tdur = min(3.0, max(1.5, (cuts[0] if cuts else total) - 0.2))
        # without a font size the text is scaled to fill the box, so the box sets the size
        box = "10%/15%:80%x9%" if orientation != "landscape" else "15%/40%:70%x14%"
        txt = await sc.call("timeline.add_text", text=title, position_sec=0.2, duration_sec=tdur,
                            font="Microsoft YaHei", color="#ffffffff", outline_color="#cc000000", outline=4,
                            halign="center", valign="middle", geometry=box)
        for spec in effects.build("pop_in", 0.6, 0.5):
            await sc.call("filter.add", uuid=txt["uuid"], **spec)
        await sc.call("timeline.fade", uuid=txt["uuid"], out_sec=0.4)

    spans = caption_spans(cuts, total, d)
    cues = []
    a_track = None
    if any(narr):
        ctx.progress(77, "放置旁白…")
        from .commentary.media import loudness

        a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        clips = []
        for i, x in enumerate(narr):
            if x:
                pos = spans[i][0] + 0.15
                # each line to about -15 LUFS (web delivery with music underneath)
                lufs = await loudness(cfg, Path(x["path"]))
                gain = max(-12.0, min(12.0, NARRATION_LUFS - lufs)) if lufs is not None else 0.0
                clips.append({"path": x["path"], "in_sec": 0, "out_sec": x["dur"], "position_sec": round(pos, 3),
                              "gain_db": round(gain, 1)})
                cues.append({"start": pos, "end": pos + x["dur"], "text": x["text"]})
        await sc.call("timeline.place_clips", track=a_track, clips=clips, label="AI 成片：旁白")
        await sc.call("timeline.track", track=a_track, name="旁白")
    elif captions:
        for i, dsc in enumerate(described):
            if dsc.get("caption"):
                cues.append({"start": spans[i][0], "end": spans[i][1], "text": dsc["caption"]})
    if cues:
        from .pipelines import subtitle_style
        from .subtitles import segments_to_cues

        srt = out / "subtitles.srt"
        srt.write_text(to_srt(segments_to_cues(cues, float(cfg.get("asr", "max_line_chars") or 18))),
                       encoding="utf-8", newline="\n")
        imported = await sc.call("subtitles.import", path=str(srt), name="旁白字幕" if any(narr) else "照片字幕",
                                 language="chi")
        style = subtitle_style(cfg)
        if orientation == "portrait":
            style["geometry"] = "6%/70%:88%x12%"
        await sc.call("subtitles.burn_in", name=imported["name"], **style)

    music_note = "无"
    if music:
        ctx.progress(82, "整平配乐电平并放到音频轨…")
        from .commentary import mix as mix_lib
        from .commentary.media import probe

        # music only: straight to the web delivery level (-14 LUFS, peaks <= -1.5 dBTP);
        # under narration: well below the voice
        if any(narr):
            # levelled to -23 LUFS; sit BGM_UNDER_VOICE dB under the narration
            levelled = await mix_lib.level_bgm(cfg, music, out)
            gain = NARRATION_LUFS - BGM_UNDER_VOICE - (-23.0)
        else:
            levelled, gain = await mix_lib.level_bgm(cfg, music, out, lufs=-14.5, true_peak=-1.5), 0.0
        mdur = (await probe(cfg, levelled))["duration"] or total
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        clips, pos = [], 0.0
        while pos < total - 0.05:
            seg = min(mdur, total - pos)
            clips.append({"path": str(levelled), "in_sec": 0, "out_sec": round(seg, 3),
                          "position_sec": round(pos, 3), "gain_db": gain})
            pos += seg
        await sc.call("timeline.place_clips", track=m_track, clips=clips, label="AI 成片：配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        mclips = st["tracks"][m_track]["clips"]
        if mclips:
            await sc.call("timeline.fade", uuid=mclips[0]["uuid"], in_sec=0.3)
            await sc.call("timeline.fade", uuid=mclips[-1]["uuid"], out_sec=min(2.0, total / 4))
        music_note = music.stem + (f"，{beat_info['tempo']:.0f} BPM，转场卡在节拍上" if beat_info else "")

    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title or "照片成片").strip("_")[:40] or "照片成片"
    project = out / f"{safe}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    video: str | None = None
    export_line = "时间线上可以直接修改；满意后用 AI > 快速导出 MP4。"
    if export:
        from .pipelines import export_result

        video, export_line = await export_result(ctx, sc, out / f"{safe}.mp4", 90, 99.5, cfg)
        if video:
            export_line += "\n时间线上还可以修改，改完要重新导出（AI > 快速导出 MP4）。"
    summary = (f"图片成片完成：{n} 张照片，{total:.1f} 秒，{prof['name']}。\n"
               f"标题：{title or '无'}；调色：{effects.PRESETS[look].label if look in effects.PRESETS else '原色'}；"
               f"配乐：{music_note}。\n"
               f"转场：{'无' if d == 0 else f'{len(wipes)} 个，每个 {d:g} 秒'}；"
               f"运动：{'无' if motion == 'none' else '推近/拉远/平移交替'}；"
               f"{'旁白 %d 句' % sum(1 for x in narr if x) if any(narr) else ('字幕 %d 条' % len(cues) if cues else '无字幕')}。\n"
               + ("".join(f"注意：{x}\n" for x in notes))
               + f"工程已保存：{project}\n用时 {time.time() - t0:.0f} 秒。\n" + export_line)
    return {"summary": summary, "project": str(project), "video": video, "photos": n, "duration_sec": round(total, 2),
            "title": title, "look": look, "music": str(music) if music else None,
            "tempo": beat_info["tempo"] if beat_info else None, "cuts": cuts, "lengths": lengths,
            "transition_sec": d, "motions": motions, "notes": notes,
            "captions": [c["text"] for c in cues][:50], "llm_calls": writer.calls if writer else 0}
