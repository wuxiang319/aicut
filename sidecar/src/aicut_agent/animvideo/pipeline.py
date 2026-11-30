"""Tasks anim_plan (the storyboard, for 先看分镜; no editor needed) and anim_video (the whole film -> an editable
AICut project + MP4).

    plan (LLM) -> narration per sentence (TTS) -> music + beats -> timing (cuts on beats, cues, transitions)
    -> AI shots (hybrid / ai) -> HyperFrames render (per shot or whole film) -> timeline: picture, narration,
    sound effects, music, subtitles -> save + export."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from ..config import Config
from ..subtitles import segments_to_cues, split_sentences, to_srt
from ..tasks import TaskContext
from . import aishot, compose, longplan, plan as plan_lib, shots as shot_lib, styles as style_lib

log = logging.getLogger("aicut.animvideo")

SIZES = {"landscape": (1920, 1080), "portrait": (1080, 1920), "square": (1080, 1080)}
SMALL = {"landscape": (1280, 720), "portrait": (720, 1280), "square": (720, 720)}
SUB_GEOMETRY = {"landscape": "6%/88%:88%x8%", "portrait": "8%/80.5%:84%x7%", "square": "8%/86%:84%x8%"}
ENERGY_NAMES = {"calm": "克制", "normal": "标准", "intense": "炸裂"}
SFX_OVER_VOICE = 1.0   # dB: a sound effect with gain_db 0 is about as loud as the narration (compose.sfx_events sets the offsets)


class AnimError(RuntimeError):
    pass


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _safe(name: str, n: int = 28) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:n] or "动画视频"


def output_root(cfg: Config) -> Path:
    try:
        v = str(cfg.get("anim", "output_dir") or "")
    except (KeyError, StopIteration):
        v = ""
    return Path(v) if v else Path.home() / "Videos" / "AICut动画视频"


def _unlimited(p: dict[str, Any]) -> bool:
    """时长 "不限制": the material decides the length (duration 0; a wish longer than one call can write counts too)."""
    d = p.get("duration")
    return d is not None and (float(d) <= 0 or float(d) > longplan.UNLIMITED_ABOVE)


async def _material(ctx: TaskContext, cfg: Config, files: list[str], work: Path, notes: list[str],
                    keep: bool = False) -> str:
    """keep: the text of the files as it is (an outline to follow), not squeezed to the few thousand characters of a reference."""
    if not files:
        return ""
    ctx.progress(1, f"读取 {len(files)} 个附件…")
    try:
        from ..pptmaker.pipeline import _read_sources
        from ..pptmaker.tools import skills

        text, n = await _read_sources(cfg, skills(cfg), files, work / "_sources", keep_chars=400_000 if keep else 0)
        notes.extend(n)
        return text
    except Exception as e:  # noqa: BLE001 - ppt-master missing: plain text files still work
        log.info("attachments through ppt-master failed (%s), reading plain text", e)
        from ..pptmaker.pipeline import PLAIN_EXT, PptMakeError, _expand_sources

        try:
            paths, found = _expand_sources(files)   # folders are searched, subfolders included
        except PptMakeError as err:
            raise AnimError(str(err)) from err
        notes.extend(found)
        parts, per = [], (200_000 if keep else max(3000, 40000 // max(1, len(paths))))
        for p in paths:
            if p.suffix.lower() in PLAIN_EXT:
                parts.append(f"# 附件：{p.name}\n\n" + p.read_text(encoding="utf-8", errors="replace")[:per])
            else:
                notes.append(f"附件 {p.name} 没能读取（Word / PDF 需要 AI 设置 > 创建 PPT 里配好 ppt-master）")
        return "\n\n".join(parts)


def _plan_args(p: dict[str, Any], style: dict[str, Any], material: str) -> dict[str, Any]:
    return {"kind": p.get("kind") or "explainer", "topic": p.get("topic") or "", "material": material,
            "script_mode": p.get("script_mode") or "ai", "duration": 60.0 if p.get("duration") is None else float(p["duration"]),
            "pace": p.get("pace") or "normal", "energy": p.get("energy") or "normal",
            "narration": bool(p.get("narration", True)), "style": style, "orientation": p.get("orientation") or "landscape",
            "product": {k: str(v) for k, v in (p.get("product") or {}).items() if v}, "prefs": list(p.get("focus") or []),
            "extra": p.get("extra") or ""}


def _check_params(p: dict[str, Any]) -> None:
    if not (p.get("topic") or "").strip() and not p.get("files"):
        raise AnimError("请写主题或文案（或者加附件）")
    if p.get("kind", "explainer") not in plan_lib.KINDS:
        raise AnimError("kind 只能是 explainer（知识科普）或 promo（产品宣传）")
    if p.get("orientation", "landscape") not in SIZES:
        raise AnimError("orientation 只能是 landscape / portrait / square")


async def _get_plan(ctx: TaskContext, cfg: Config, p: dict[str, Any], work: Path, style: dict[str, Any],
                    notes: list[str], lo: float, hi: float) -> dict[str, Any]:
    long_film = _unlimited(p)
    material = await _material(ctx, cfg, list(p.get("files") or []), work, notes, keep=long_film)
    if p.get("files") and not material.strip():
        why = "；".join(notes[-3:])
        if not (p.get("topic") or "").strip():
            raise AnimError("附件里没有读到可用的内容" + (f"：{why}" if why else "（文件夹里没有 Word / PDF / PPT / Excel / md / txt 文件？）"))
        notes.append("附件里没有读到可用的内容，只按主题来写")
    args = _plan_args(p, style, material)
    key = hashlib.sha1(json.dumps({k: (v if k != "style" else v["id"]) for k, v in args.items()}, ensure_ascii=False,
                                  sort_keys=True).encode()).hexdigest()[:16]
    cache = work / "plan.json"
    if cache.exists() and not p.get("rewrite"):
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("key") == key:
                return data
        except ValueError:
            pass
    t0 = time.time()
    try:
        if long_film:   # a part at a time (longplan.py): the material decides the length
            def progress(frac: float, msg: str) -> None:
                ctx.progress(lo + (hi - lo) * frac, msg)

            from ..commentary import tuning

            data = await longplan.make_plan_long(cfg, progress=progress, jobs=tuning.number(cfg, "plan_jobs", 3, 1, 8, "anim"),
                                                 **args)
        else:
            ctx.progress(lo, f"AI 写解说词和分镜（{cfg.get('llm', 'chat_model')}，约 30~90 秒）…")
            data = await plan_lib.make_plan(cfg, **args)
    except plan_lib.PlanError as e:
        raise AnimError(str(e)) from e
    data["key"] = key
    data["plan_seconds"] = round(time.time() - t0, 1)
    cache.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    ctx.progress(hi, f"分镜写好了：{len(data['shots'])} 个镜头")
    return data


def _work_folder(cfg: Config, p: dict[str, Any]) -> Path:
    if p.get("folder") and Path(p["folder"]).is_dir():
        return Path(p["folder"])
    topic = re.sub(r"\s+", "", (p.get("topic") or "")[:14]) or "动画视频"
    if _unlimited(p):
        # a long film takes hours: the same inputs give the same folder, so a run that stopped (or was cancelled) goes on
        # from the storyboard, the voices and the shots already done
        sig = json.dumps([p.get("topic"), sorted(p.get("files") or []), p.get("kind"), p.get("script_mode"), p.get("style"),
                          p.get("pace"), p.get("orientation"), p.get("extra"), p.get("product"), p.get("narration", True)],
                         ensure_ascii=False, sort_keys=True)
        w = output_root(cfg) / f"{_safe(topic, 14)}-长片-{hashlib.sha1(sig.encode()).hexdigest()[:8]}"
        w.mkdir(parents=True, exist_ok=True)
        return w
    w = output_root(cfg) / f"{_stamp()}-{_safe(topic, 14)}"
    w.mkdir(parents=True, exist_ok=True)
    return w


async def anim_plan(ctx: TaskContext, cfg: Config, sc=None, **p: Any) -> dict[str, Any]:
    """Step 1 (no editor needed): the storyboard as editable text."""
    _check_params(p)
    style = style_lib.with_accent(style_lib.get(p.get("style") or "tech"), p.get("accent") or "")
    work = _work_folder(cfg, p)
    notes: list[str] = []
    plan = await _get_plan(ctx, cfg, p, work, style, notes, 5, 98)
    chars = sum(len(s.get("narration") or "") for s in plan["shots"])
    kinds = {}
    for s in plan["shots"]:
        kinds[s["type"]] = kinds.get(s["type"], 0) + 1
    mix = "、".join(f"{shot_lib.TYPES[k]['name']}×{v}" for k, v in kinds.items())
    summary = (f"分镜写好了：《{plan['title']}》{len(plan['shots'])} 个镜头，解说约 {chars} 字（约 {chars / 4.3:.0f} 秒）。\n"
               f"镜头：{mix}。用时 {plan.get('plan_seconds', 0):.0f} 秒（{cfg.get('llm', 'chat_model')}）。"
               + "".join(f"\n注意：{x}" for x in notes + plan.get("notes", [])))
    return {"summary": summary, "text": plan_lib.to_text(plan), "folder": str(work), "shots": len(plan["shots"]),
            "chars": chars, "title": plan["title"]}


# ---------------------------------------------------------------------------------------------

async def _voice(ctx: TaskContext, cfg: Config, shots: list[dict[str, Any]], work: Path, *, engine: str | None,
                 voice: str, voice_name: str | None, rate: float | None, lo: float, hi: float,
                 vc: Any = None) -> dict[str, Any]:
    from ..ai import tts
    from ..ai.audio import wav_duration
    from ..pptvideo import VOICE_STYLES
    from ..shortvideo import VOICES, _voice as voice_names

    engine = engine or cfg.get("tts", "engine")
    rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
    names = await voice_names(cfg, engine, voice, voice_name)
    style = VOICE_STYLES.get(voice, "") if engine == "azure" and not voice_name else None
    used = ""
    tdir = work / "voice"
    tdir.mkdir(parents=True, exist_ok=True)
    jobs = [(s, x) for s in shots for x in split_sentences(s.get("narration") or "")]
    done = 0

    async def say(text: str) -> tuple[Path, float]:
        nonlocal used
        last: Exception | None = None
        for name in ([used] if used else names):
            key = hashlib.sha1(f"{engine}|{name}|{rate}|{style}|{text}".encode()).hexdigest()[:16]
            wav = tdir / f"{key}.wav"
            try:
                if not wav.exists():
                    await tts.synthesize_to_wav(cfg, engine, text, name, rate, wav, style or None)
                used = name
                return wav, wav_duration(wav)
            except Exception as e:  # noqa: BLE001 - the next voice of the preset
                last = e
        raise AnimError(f"配音失败：{str(last)[:200]}")

    from ..commentary import tuning

    sem = asyncio.Semaphore(tuning.number(cfg, "tts_jobs", 4, 1, 8, "anim"))   # a long film has thousands of lines
    got: dict[tuple[int, int], dict[str, Any]] = {}

    async def speak(si: int, k: int, text: str) -> None:
        nonlocal done
        async with sem:
            wav, dur = await say(text)
        done += 1
        ctx.progress(lo + (hi - lo) * done / max(1, len(jobs)), f"配音 {done}/{len(jobs)}…")
        got[(si, k)] = {"path": str(wav), "dur": round(dur, 3), "text": text}
        if vc is not None:   # AI 设置 > 配音 > 本地声纹换声: every line goes to the background converter at once
            vc.submit(wav)

    lines = [[(si, k, t) for k, t in enumerate(split_sentences(s.get("narration") or ""))] for si, s in enumerate(shots)]
    await asyncio.gather(*(speak(si, k, t) for row in lines for si, k, t in row))
    for si, s in enumerate(shots):
        s["voice"] = [got[(si, k)] for k, _t in enumerate(lines[si])]
    swapped = 0
    if vc is not None:
        ctx.progress(hi, "换声：等后台把配音换成你的声音（第一句要先加载模型，约半分钟）…")
        await vc.drain(lambda d, n: ctx.progress(hi, f"换声：{d}/{n} 句配音已换成你的声音…"))
        for s in shots:   # the converted lines are as long as the originals: the timing does not change
            for v in s["voice"]:
                out = vc.converted(Path(v["path"]))
                if out is not None:
                    v["original"], v["path"] = v["path"], str(out)
                    swapped += 1
        stats = vc.stats()
        await vc.close()
        errs = stats.get("errors") or []
        if swapped < sum(len(s["voice"]) for s in shots):
            vinfo_note = f"换声：{swapped}/{sum(len(s['voice']) for s in shots)} 句成功，其余用原配音" + (f"（{errs[0][:100]}）" if errs else "")
        else:
            vinfo_note = ""
    else:
        vinfo_note = ""
    label = VOICES.get(voice, (voice,))[0] if not voice_name else voice_name
    return {"voice": used, "label": label, "engine": engine, "converted": swapped, "note": vinfo_note}


def _pick_ai(shots: list[dict[str, Any]], gen: str, ai_max: int) -> list[int]:
    if gen == "template":
        return []
    if gen == "ai":
        return list(range(len(shots)))
    order = [0] + [i for i, s in enumerate(shots) if s.get("hero")] + [len(shots) - 1] + \
            [i for i, s in enumerate(shots) if s["type"] in ("question", "quote", "kinetic", "hub")]
    out: list[int] = []
    for i in order:
        if i not in out and len(out) < max(0, ai_max):
            out.append(i)
    return sorted(out)


async def anim_video(ctx: TaskContext, cfg: Config, sc, **p: Any) -> dict[str, Any]:
    try:
        return await _anim_video(ctx, cfg, sc, **p)
    except Exception as e:   # noqa: BLE001 - a long film that stopped can go on (the folder is the same for the same inputs)
        if _unlimited(p) and not isinstance(e, asyncio.CancelledError):
            raise AnimError(f"{e}\n（已做好的分镜、配音和镜头留在 {_work_folder(cfg, p)}，用同样的设置再点一次“开始”会接着做）") from e
        raise


def _snap_frame(t: float) -> float:
    return round(round(t * compose.FPS) / compose.FPS, 4)


async def _sync_to_picture(sc, track: int, shots: list[dict[str, Any]], total: float, notes: list[str]) -> float:
    """Reads back where every shot's picture sits on the timeline and moves the shot's planned times onto it
    (start, voice_at); returns the real length of the picture. The narration starts LEAD after its picture
    starts, exactly as planned, so the cues of a shot (which are relative to the shot) stay on the words.
    When the timeline cannot be read back or the clip count differs, the plan is kept and a note says so."""
    try:
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        placed = [c for c in st["tracks"][track]["clips"] if not c.get("transition") and not c.get("blank")]
    except Exception as e:  # noqa: BLE001 - the plan is still a good guess
        notes.append(f"没能读回画面的真实位置（{str(e)[:80]}），解说按计划时间摆放")
        return total
    if len(placed) == 1 and len(shots) > 1:   # whole-film render: one file whose own timeline is the plan
        return min(total, float(placed[0]["end"]["frames"]) / float(compose.FPS))
    if len(placed) != len(shots):
        notes.append(f"画面轨有 {len(placed)} 段而分镜有 {len(shots)} 个镜头，解说按计划时间摆放")
        return total
    fps = float(compose.FPS)
    worst = 0.0
    for s, c in zip(shots, placed):
        start = float(c["start"]["frames"]) / fps
        shift = start - float(s["start"])
        s["start"] = _snap_frame(start)
        s["voice_at"] = [_snap_frame(float(a) + shift) for a in s.get("voice_at") or []]
        worst = max(worst, abs(shift))
    real = float(placed[-1]["end"]["frames"]) / fps
    if abs(real - total) > 1.5 / fps:
        notes.append(f"画面实际 {real:.2f} 秒（计划 {total:.2f} 秒），解说、音效、字幕已按画面真实位置对齐")
    # a narration that runs into the next shot is worth a note (it is heard over the next picture)
    over = 0
    for s, c in zip(shots, placed):
        if s.get("voice_at") and s.get("voice"):
            end = s["voice_at"][-1] + float(s["voice"][-1]["dur"])
            if end > float(c["end"]["frames"]) / fps + 0.05:
                over += 1
    if over:
        notes.append(f"{over} 个镜头的解说比画面长，会压到下一个镜头；可以把节奏调慢一档（语速或镜头节奏）")
    log.info("anim: picture %.3fs (planned %.3fs), largest move of a shot %.3fs", real, total, worst)
    return real


async def _anim_video(ctx: TaskContext, cfg: Config, sc, **p: Any) -> dict[str, Any]:
    from ..commentary import mix as mix_lib
    from ..commentary.media import loudness, probe
    from ..hfmotion import npx, render_project, write_project
    from ..pipelines import export_result, subtitle_style
    from ..pptvideo import _place_v1
    from ..shortvideo import _music, _subtitle_style

    t_start = time.time()
    _check_params(p)
    if not npx():
        raise AnimError("没有找到 Node.js（npx）：动画用 HyperFrames 渲染，需要先安装 Node.js 18 以上")
    orientation = p.get("orientation") or "landscape"
    W, H = (SIZES if int(p.get("resolution") or 1080) >= 1080 else SMALL)[orientation]
    style = style_lib.with_accent(style_lib.get(p.get("style") or "tech"), p.get("accent") or "")
    energy = p.get("energy") or "normal"
    pace = p.get("pace") or "normal"
    render_mode = p.get("render") or "shots"
    narration = bool(p.get("narration", True))
    subs = bool(p.get("subtitles", True)) and narration
    fx = {"camera": True, "depth": True, "particles": True, "light": True, "glitch": False, **(p.get("fx") or {})}
    work = _work_folder(cfg, p)
    notes: list[str] = []
    credits = ["音效：Pixabay（Pixabay Content License），见 HyperFrames 音效库 CREDITS"]

    # 1. storyboard ------------------------------------------------------------------------------
    plan = await _get_plan(ctx, cfg, p, work, style, notes, 0, 10)
    if p.get("plan_text"):
        try:
            plan = plan_lib.from_text(p["plan_text"], plan)
        except plan_lib.PlanError as e:
            raise AnimError(str(e)) from e
    notes += plan.get("notes", [])
    shots = plan["shots"]
    gen = p.get("gen") or "hybrid"
    ai_max = int(p.get("ai_max") or 4)
    if len(shots) > 40 and gen == "ai":   # 400 shots designed one by one would take a day
        gen, ai_max = "hybrid", max(ai_max, 12)
        notes.append(f"{len(shots)} 个镜头太多，AI 只设计开场、章节、重点和结尾的 {ai_max} 个镜头，其余用动效模板")
    if len(shots) > 60 and render_mode == "film":   # one document with hundreds of shots is too heavy to render
        render_mode = "shots"
        notes.append("镜头太多，改成逐个镜头渲染（整片渲染只适合 60 个镜头以内）")
    (work / "分镜.txt").write_text(plan_lib.to_text(plan), encoding="utf-8")

    # 2. narration --------------------------------------------------------------------------------
    vinfo = {"voice": "", "label": "无", "engine": "", "converted": 0, "note": ""}
    if narration and any(s.get("narration") for s in shots):
        # 换声 (local Seed-VC) like 一键解说: "settings" follows AI 设置 > 配音 > 配音后用本地声纹换声, "on" forces it, "off" skips it
        vc_mode = p.get("voice_convert") or "settings"
        vc = None
        if vc_mode != "off":
            from ..ai.voiceconv import Forced, VoiceConverter

            vc, vc_note = VoiceConverter.create(Forced(cfg) if vc_mode == "on" else cfg, work)
            if vc_note:
                notes.append(vc_note)
        vinfo = await _voice(ctx, cfg, shots, work, engine=p.get("tts_engine"), voice=p.get("voice") or "news_male",
                             voice_name=p.get("voice_name"), rate=p.get("rate"), lo=10, hi=22, vc=vc)
        if vinfo["note"]:
            notes.append(vinfo["note"])
    else:
        for s in shots:
            s["voice"] = []

    # 3. music and its beats ------------------------------------------------------------------------
    bgm = p.get("bgm") or {"mode": "auto"}
    est = sum(max(shot_lib.TYPES[s["type"]]["min"], 0.3 + sum(v["dur"] for v in s["voice"]) + 0.6) for s in shots)
    music, music_note = await _music(ctx, cfg, bgm, bgm.get("mood") or plan.get("mood") or style.get("mood") or "科技",
                                     bgm.get("query") or "", est, notes, credits)
    beats: list[float] = []
    strength: list[float] = []
    mdur = 0.0
    if music:
        mdur = float((await probe(cfg, music)).get("duration") or 0)
        if p.get("beat_sync", True):
            ctx.progress(23, "分析配乐节拍（切点卡在拍子上）…")
            try:
                from .. import beats as beats_lib

                bt = await beats_lib.analyze(cfg, Path(music))
                b0, s0 = list(bt.get("beats") or []), list(bt.get("strength") or [])
                reps = max(1, int(est * 1.5 / max(1.0, mdur)) + 1)
                for k in range(reps):  # the music loops under a long film
                    beats += [b + k * mdur for b in b0]
                    strength += s0 if len(s0) == len(b0) else [1.0] * len(b0)
            except Exception as e:  # noqa: BLE001 - cuts stay on the narration
                notes.append(f"节拍分析失败，切点没有卡拍：{str(e)[:120]}")

    # 4. timing ----------------------------------------------------------------------------------
    total = compose.plan_timing(shots, beats=beats, strength=strength, beat_sync=bool(beats), energy=energy, pace=pace,
                                transition=p.get("transition") or "auto", style=style["id"], film=render_mode == "film")
    cuts = [s["start"] for s in shots]
    doc_kw = dict(style=style, W=W, H=H, film_total=total, energy=energy, fx=fx, subs=subs, orientation=orientation,
                  hud_left=plan["title"][:16], cuts=cuts)
    film_info = {"title": plan["title"], "kind_name": plan_lib.KINDS.get(p.get("kind") or "explainer"),
                 "shots": shots, "energy_name": ENERGY_NAMES.get(energy, "标准"), "beats": beats}

    # 5. AI-designed shots ------------------------------------------------------------------------------
    pick = _pick_ai(shots, gen, ai_max)
    customs: dict[str, tuple[str, str]] = {}
    ai_report: list[str] = []
    if pick:
        sem = asyncio.Semaphore(3)
        B = _safe_box(W, H, subs, orientation)

        async def one(j: int, i: int) -> None:
            s = shots[i]
            async with sem:
                lo_ = 25 + 35 * j / len(pick)
                hi_ = 25 + 35 * (j + 1) / len(pick)
                t0 = time.time()
                try:
                    got = await aishot.create(ctx, cfg, s, work / "ai" / s["id"], film=film_info, style=style, W=W, H=H,
                                              B=B, doc_kw=doc_kw, prev_type=shots[i - 1]["type"] if i else "",
                                              next_type=shots[i + 1]["type"] if i + 1 < len(shots) else "",
                                              vision=bool(p.get("vision_review", True)),
                                              label=f"镜头 {i + 1}（{shot_lib.TYPES[s['type']]['name']}）", lo=lo_, hi=hi_)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - the template shot is used
                    log.warning("ai shot %s failed: %s", s["id"], e)
                    got = None
                    ai_report.append(f"镜头 {i + 1}：出错，用了模板（{str(e)[:100]}）")
                rec = _ai_record(work / "ai" / s["id"])
                if got:
                    customs[s["id"]] = got
                    ai_report.append(f"镜头 {i + 1}（{shot_lib.TYPES[s['type']]['name']}）：AI 设计成功，"
                                     f"{rec.get('rounds', 1)} 轮，{time.time() - t0:.0f} 秒")
                elif rec:
                    ai_report.append(f"镜头 {i + 1}（{shot_lib.TYPES[s['type']]['name']}）：AI 三轮都没通过检查，用了模板。"
                                     + "；".join(rec.get("history") or [])[:300])

        await asyncio.gather(*(one(j, i) for j, i in enumerate(pick)))
        (work / "AI镜头报告.txt").write_text("\n".join(sorted(ai_report, key=lambda x: int(re.findall(r"\d+", x)[0])))
                                            + "\n", encoding="utf-8")

    # 6. render --------------------------------------------------------------------------------------
    hf = work / "hyperframes"
    clips: list[dict[str, Any]] = []
    if render_mode == "film":
        async def film_render(use: dict[str, tuple[str, str]]) -> Path:
            html = compose.build_html(shots, mode="film", customs=use, **doc_kw)
            folder = hf / "film"
            write_project(folder, html)
            key = hashlib.sha1(html.encode()).hexdigest()[:16]
            return await render_project(ctx, folder, work / "动画.mp4", key, "整片", 60, 88)
        try:
            out = await film_render(customs)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if not customs:
                raise AnimError(str(e)) from e
            notes.append(f"整片渲染失败（{str(e)[:120]}），AI 镜头改用模板后重新渲染")
            customs = {}
            out = await film_render({})
        real = float((await probe(cfg, out)).get("duration") or total)
        clips.append({"path": str(out), "in": 0.0, "out": round(min(total, real), 3), "max": real, "trans": None})
    else:
        from ..commentary import tuning

        sem = asyncio.Semaphore(tuning.number(cfg, "render_jobs", 2, 1, 6, "anim"))
        outs: dict[str, Path] = {}
        done = [0]

        async def render_one(s: dict[str, Any]) -> None:
            async with sem:
                lo_ = 60 + 28 * done[0] / len(shots)
                label = f"镜头 {s['idx'] + 1}/{len(shots)}"
                for use in ([customs] if s["id"] in customs else []) + [{}]:
                    html = compose.build_html([s], mode="shot", customs={k: v for k, v in use.items() if k == s["id"]},
                                              **doc_kw)
                    folder = hf / s["id"]
                    write_project(folder, html)
                    key = hashlib.sha1(html.encode()).hexdigest()[:16]
                    try:
                        outs[s["id"]] = await render_project(ctx, folder, hf / f"{s['id']}.mp4", key, label, lo_,
                                                             lo_ + 28 / len(shots))
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        if not use:
                            raise AnimError(f"{label} 渲染失败：{str(e)[:300]}") from e
                        notes.append(f"{label} 的 AI 设计渲染失败，改用模板")
                        customs.pop(s["id"], None)
                done[0] += 1

        await asyncio.gather(*(render_one(s) for s in shots))
        for s in shots:
            real = float((await probe(cfg, outs[s["id"]])).get("duration") or s["T"])
            clips.append({"path": str(outs[s["id"]]), "in": 0.0, "out": round(min(s["T"], real), 3), "max": real,
                          "trans": None})

    # 7. timeline ------------------------------------------------------------------------------------
    ctx.progress(89, "在 AICut 里搭建工程（画面、解说、音效、配乐、字幕）…")
    await sc.call("project.new", force=bool(p.get("force")), profile={"width": W, "height": H, "fps": compose.FPS})
    # every rendered shot is used whole: _place_v1's default keeps 2 frames back from the end of a file (made for
    # sections of a long video), which shortened each of 296 shots by 2 frames
    v_track, _uuids = await _place_v1(sc, clips, margin_frames=0)
    await sc.call("timeline.track", track=v_track, name="动画画面")
    # the narration, sound effects, subtitles and music are placed against where the picture really is, not
    # against the planned times: whatever shortens or lengthens a clip can no longer pull the sound away from it
    total = await _sync_to_picture(sc, v_track, shots, total, notes)
    segs: list[dict[str, Any]] = []
    voice_files: list[tuple[float, dict[str, Any]]] = []
    voice_lufs = -16.0   # no narration: the sound effects sit under the (loud) music
    if any(s["voice"] for s in shots):
        a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        aclips = []
        for s in shots:
            for v, at in zip(s["voice"], s["voice_at"]):
                # the level of 一键解说: every line at the TTS voice's own level (gain 0); the music is measured against it
                aclips.append({"path": v["path"], "in_sec": 0, "out_sec": v["dur"], "position_sec": at, "gain_db": 0.0})
                segs.append({"start": at, "end": at + v["dur"], "text": v["text"]})
                voice_files.append((at, v))
        lvls = [lv for lv in await asyncio.gather(*(loudness(cfg, Path(v["path"])) for _a, v in voice_files[:5]))
                if lv is not None]
        voice_lufs = sum(lvls) / len(lvls) if lvls else -26.0
        for k in range(0, len(aclips), 200):
            await sc.call("timeline.place_clips", track=a_track, clips=aclips[k:k + 200], label="动画视频：解说")
        await sc.call("timeline.track", track=a_track, name="解说")
    n_sfx = 0
    mix_note = ""
    if p.get("sfx", True):
        manifest = json.loads((compose.SFX_DIR / "manifest.json").read_text(encoding="utf-8"))
        sclips = []
        events = compose.sfx_events(shots, energy, total)
        # every effect is measured and set against the narration (a hit sits about at the voice's level, small ones under it)
        sfx_lufs: dict[str, float] = {}
        for name in sorted({e["name"] for e in events}):
            lv = await loudness(cfg, compose.SFX_DIR / f"{name}.mp3")
            sfx_lufs[name] = lv if lv is not None else -24.0
        for e in events:
            f = compose.SFX_DIR / f"{e['name']}.mp3"
            dur = float((manifest.get(e["name"]) or {}).get("duration") or 1.0)
            a = float(e.get("in_sec") or 0)
            ln = min(dur - a, total - e["at"] - 0.05)
            if not f.exists() or ln < 0.15:
                continue
            gain = max(-30.0, min(12.0, voice_lufs + SFX_OVER_VOICE - sfx_lufs[e["name"]] + e["gain_db"]))
            sclips.append({"path": str(f), "in_sec": round(a, 3), "out_sec": round(a + ln, 3),
                           "position_sec": e["at"], "gain_db": round(gain, 1)})
        if sclips:
            s_track = (await sc.call("timeline.add_track", type="audio"))["track"]
            for k in range(0, len(sclips), 200):
                await sc.call("timeline.place_clips", track=s_track, clips=sclips[k:k + 200], label="动画视频：音效")
            await sc.call("timeline.track", track=s_track, name="音效")
            n_sfx = len(sclips)
    if music:
        ctx.progress(91, "配乐整平电平、压在解说下面…")
        if segs:
            # the mix of 一键解说: the music is levelled, then its gain is measured so that the median gap "voice - music"
            # over the 2-second windows with speech is AI 设置 > 一键解说 > BGM 低于人声 (17 dB by default)
            levelled = await mix_lib.level_bgm(cfg, music, work)
            ld = float((await probe(cfg, levelled)).get("duration") or mdur or total)
            gap = float(cfg.get("commentary", "bgm_gap_db") or mix_lib.TARGET_GAP)
            vtl = mix_lib.Timeline(total)
            sem_env = asyncio.Semaphore(4)

            async def voice_env(at: float, v: dict[str, Any]) -> None:
                async with sem_env:
                    vtl.add_voice(at, await mix_lib.envelope(cfg, Path(v["path"]), 0.0, v["dur"]), 0.0)

            await asyncio.gather(*(voice_env(at, v) for at, v in voice_files))
            file_env = await mix_lib.envelope(cfg, levelled, 0.0, min(ld, total + 1.0))
            slots = [file_env[i % len(file_env)] if file_env else -120.0 for i in range(len(vtl.voice))]
            windows = mix_lib.gap_windows(vtl, slots, 0, len(slots))
            lv = await loudness(cfg, levelled, 0, min(90.0, ld))
            fallback = max(-40.0, min(6.0, voice_lufs - gap - (lv if lv is not None else -23.0)))
            mix_plan = mix_lib.plan_gain(windows, fallback, target=gap)
            mgain = mix_plan["gain"]
            mix_note = (f"配乐比人声低 {mix_plan.get('median_gap', gap)} dB（实测，目标 {gap:g}）" if mix_plan.get("measured")
                        else f"配乐比人声低约 {gap:g} dB")
        else:
            levelled, mgain = await mix_lib.level_bgm(cfg, music, work, lufs=-14.5, true_peak=-1.5), 0.0
            ld = float((await probe(cfg, levelled)).get("duration") or mdur or total)
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        mclips, pos = [], 0.0
        while pos < total - 0.05:
            seg = min(ld, total - pos)
            mclips.append({"path": str(levelled), "in_sec": 0, "out_sec": round(seg, 3), "position_sec": round(pos, 3),
                           "gain_db": round(mgain, 1)})
            pos += seg
        await sc.call("timeline.place_clips", track=m_track, clips=mclips, label="动画视频：配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        placed = st["tracks"][m_track]["clips"]
        if placed:
            await sc.call("timeline.fade", uuid=placed[0]["uuid"], in_sec=0.5)
            await sc.call("timeline.fade", uuid=placed[-1]["uuid"], out_sec=min(2.5, total / 5))
    if subs and segs:
        cues = segments_to_cues(segs, float(cfg.get("asr", "max_line_chars") or 18) + (0 if orientation == "portrait" else 4))
        srt = work / "解说字幕.srt"
        srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
        imp = await sc.call("subtitles.import", path=str(srt), name="解说字幕", language="chi")
        tpl = p.get("subtitle_template") or ""
        sty = await _subtitle_style(cfg, tpl, orientation, notes) if tpl else subtitle_style(cfg)
        sty["geometry"] = SUB_GEOMETRY[orientation]
        await sc.call("subtitles.burn_in", name=imp["name"], **sty)

    # 8. save + export ------------------------------------------------------------------------------------
    name = _safe(plan["title"])
    project = work / f"{name}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    (work / "素材署名.txt").write_text("\n".join(credits), encoding="utf-8")
    video, export_line = None, "满意后 AI > 快速导出 MP4。"
    if p.get("export", True):
        video, export_line = await export_result(ctx, sc, work / f"{name}.mp4", 92, 99.5)
    kinds: dict[str, int] = {}
    for s in shots:
        kinds[s["type"]] = kinds.get(s["type"], 0) + 1
    mix = "、".join(f"{shot_lib.TYPES[k]['name']}×{v}" for k, v in kinds.items())
    n_ai = len(customs)
    summary = (f"动画视频完成：《{plan['title']}》{len(shots)} 个镜头，{total:.0f} 秒（{style['name']}，"
               f"{ {'landscape': '横屏', 'portrait': '竖屏', 'square': '方形'}[orientation] } {W}×{H}，"
               f"{'整片渲染' if render_mode == 'film' else '逐镜头渲染'}）"
               + (f"，资料分 {plan['parts']} 段" if plan.get("parts") else "") + "。\n"
               f"镜头：{mix}。\n"
               + (f"AI 设计的镜头：{n_ai}/{len(pick)} 个成功（{cfg.get('llm', 'chat_model')}）"
                  f"{'，没成功的用了模板' if n_ai < len(pick) else ''}；详情见 AI镜头报告.txt。\n" if pick else "")
               + f"解说：{vinfo['label']}{'（' + vinfo['voice'] + '）' if vinfo['voice'] else ''}；配乐：{music_note}"
               f"{'（切点卡拍）' if beats else ''}；音效 {n_sfx} 个；字幕：{'有' if subs and segs else '无'}。\n"
               + (f"声量：解说 {voice_lufs:.0f} LUFS（和一键解说一样，用配音自己的音量），{mix_note}。\n" if segs and music else "")
               + (f"换声：{vinfo['converted']} 句已换成你的声音。\n" if vinfo.get("converted") else "")
               + "".join(f"注意：{x}\n" for x in notes)
               + f"工程已保存：{project}\n文件夹：{work}\n用时 {time.time() - t_start:.0f} 秒。\n{export_line}")
    return {"summary": summary, "project": str(project), "video": video, "folder": str(work),
            "duration_sec": round(total, 2), "shots": len(shots), "ai_shots": n_ai, "ai_tried": len(pick),
            "ai_report": ai_report, "notes": notes, "title": plan["title"]}


def _ai_record(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / "ai.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _safe_box(W: int, H: int, subs: bool, orientation: str) -> dict[str, float]:
    tall = H / W > 1.2
    sub = compose.subtitle_top(orientation) * H - 0.03 * H if subs else H - 0.08 * H
    mx, mt = W * (0.08 if tall else 0.07), H * (0.1 if tall else 0.09)
    return {"x": mx, "y": mt, "w": W - 2 * mx, "h": sub - mt, "cx": W / 2, "cy": (mt + sub) / 2, "bottom": sub}
