"""Sidecar tasks for Muse video generation.

    muse_clip           one or more clips from a description, reference images (人物 / 产品), or photos
                        that come to life (照片动起来, one clip per photo); placed at the playhead
                        (insert or on a new track above), at the end, or files only
    muse_story_plan     story / ad brief -> storyboard (characters with fixed looks, 10-second scenes,
                        dialogue) saved as story.json in a new folder
    muse_portraits      one Muse Image portrait per character (reused for every scene)
    muse_story_clips    the scene clips (all, or only the first N to test)
    muse_story_make     portraits + clips + a NEW project: clips in order, dialogue subtitles timed with
                        Whisper, optional voice unify, export MP4
    muse_login / muse_check

Every task has dry_run: reports how many generations would be sent (each one costs Muse quota)
without sending anything. A failed or timed-out run can simply be repeated: prompts already in the
Muse thread are recovered, never sent again.
"""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any

from ..config import Config
from ..tasks import TaskContext
from . import plan as P
from .run import (IMAGE_EXT, MuseError, ORIENTATIONS, aspect_ok, clip_info, describe_plan, fit_image, generate,
                  output_root, short_hash)

STORY_FILE = "story.json"


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _safe(name: str, n: int = 30) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:n] or "AI短剧"


def _images(items: list[str] | None) -> list[Path]:
    out = []
    for it in items or []:
        p = Path(str(it).strip().strip('"'))
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXT)
        elif p.is_file() and p.suffix.lower() in IMAGE_EXT:
            out.append(p)
        else:
            raise MuseError(f"找不到图片：{p}")
    return out


async def _orientation(sc, orientation: str) -> str:
    if orientation in ORIENTATIONS:
        return orientation
    if sc is None:
        return "landscape"
    info = await sc.call("project.info")
    prof = info.get("profile") or {}
    if prof.get("automatic") and not info.get("tracks"):
        return "landscape"
    return "portrait" if prof.get("height", 0) > prof.get("width", 1) else "landscape"


def _writer(cfg: Config):
    from ..commentary.writer import Writer

    return Writer(cfg)


async def _frame(cfg: Config, video: Path, at: float = 4.0) -> str | None:
    from ..ai.audio import run_ffmpeg

    dst = video.with_suffix(".jpg")
    try:
        await run_ffmpeg(cfg, "-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=480:-2",
                         "-q:v", "4", str(dst))
    except RuntimeError:
        return None
    return str(dst) if dst.exists() else None


def _plan_summary(res: dict[str, Any], what: str) -> dict[str, Any]:
    n, lines = describe_plan(res)
    return {"dry_run": True, "generations": n, "plan": lines,
            "summary": f"{what}：要发送 {n} 次生成（每次消耗一次 Muse 额度）。\n" + "\n".join(lines)}


# ---------------------------------------------------------------------------
# muse_clip

async def _photo_visual(writer, photo: Path, idea: str, dialogue: str, style: str) -> str:
    """Vision model: what in this photo moves, and how the camera moves (10 s)."""
    data_url = "data:image/png;base64," + base64.b64encode(photo.read_bytes()).decode()
    ask = (f"{P.GUIDE}\n\n这张照片会作为 Muse 视频的第一帧，要让照片里的画面自然地动起来（10 秒）。"
           + (f"用户的要求：{idea}\n" if idea else "")
           + (f"照片里的人要说这句话（原样保留）：{dialogue}\n" if dialogue else "照片里的人不说话。\n")
           + f"风格：{style}。不要改变照片内容（人物长相、衣服、场景都不变），只写：谁 / 什么在动、怎么动、"
             "光线和环境的细微变化、镜头怎么运动、声音（环境声）。80~180 字。输出 JSON：{\"prompt\": \"...\"}")
    data = await writer.ask_json(P.SYSTEM, [{"type": "text", "text": ask},
                                            {"type": "image_url", "image_url": {"url": data_url}}], vision=True)
    text = P.clean(data.get("prompt") if isinstance(data, dict) else "")
    if not text:
        raise RuntimeError("大模型没有写出照片的运动描述")
    return text


async def _clip_scenes(ctx: TaskContext, cfg: Config, work: Path, *, mode: str, prompt: str, images: list[Path],
                       ref_kind: str, dialogue: str, polish: bool, style: str, orientation: str) -> list[dict]:
    cache = work / "prompts.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))["scenes"]
    writer = _writer(cfg) if polish else None
    scenes: list[dict[str, Any]] = []
    refs_dir = work / "refs"
    if mode == "animate":
        for k, img in enumerate(images):
            ref = await fit_image(cfg, img, refs_dir / f"photo_{k + 1:02d}.png", orientation, "cover")
            ctx.progress(2 + 6 * k / len(images), f"AI 看照片写运动描述 {k + 1}/{len(images)}…")
            if writer:
                visual = await _photo_visual(writer, ref, prompt, dialogue, style)
            else:
                visual = f"{prompt or '让照片里的画面自然地动起来，镜头缓慢推进'}（照片 {k + 1}：{img.stem}）"
            scenes.append({"prompt": P.compose(visual, orientation=orientation, refs="photo", style=style,
                                               dialogue=dialogue and f"画面里的人说：“{dialogue.strip('“”')}”"),
                           "refs": [str(ref)], "name": f"clip_{k + 1:02d}", "source": str(img)})
    else:
        refs = []
        if mode == "refs":
            for k, img in enumerate(images):
                refs.append(str(await fit_image(cfg, img, refs_dir / f"ref_{k + 1:02d}.png", orientation, "pad")))
        ctx.progress(4, "AI 按五要素写提示词…" if writer else "准备提示词…")
        kind = ref_kind if mode == "refs" else ""
        visual = await P.polish(writer, prompt, orientation=orientation, refs=kind, dialogue=dialogue,
                                style=style) if writer else prompt
        line = f"画面里的人说：“{dialogue.strip('“”')}”" if dialogue else ""
        scenes.append({"prompt": P.compose(visual, orientation=orientation, refs=kind, style=style, dialogue=line),
                       "refs": refs, "name": "clip_01"})
    work.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"mode": mode, "orientation": orientation, "scenes": scenes}, ensure_ascii=False,
                                indent=1), encoding="utf-8")
    return scenes


async def _free_video_track(sc, start: float, end: float) -> int:
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    for t in state["tracks"]:  # index 0 = top
        if t["type"] == "video" and not t.get("locked") and \
                all(c["end"]["sec"] <= start or c["start"]["sec"] >= end for c in t["clips"]):
            return t["index"]
    return (await sc.call("timeline.add_track", type="video"))["track"]


async def _place(sc, clips: list[Path], durations: list[float], place: str, keep_audio: bool,
                 track: int | None) -> dict[str, Any]:
    info = await sc.call("project.info")
    pos = float(info["position"]["sec"])
    if place == "end":
        first = None
        for c in clips:
            r = await sc.call("timeline.insert", path=str(c), mode="append",
                              **({"track": track} if track is not None else {}))
            first = first or r
        return {"track": first.get("track") if first else None, "start_sec": None}
    if place == "insert":
        t = pos
        out = None
        for c, d in zip(clips, durations):
            r = await sc.call("timeline.insert", path=str(c), mode="insert", position_sec=round(t, 3),
                              **({"track": track} if track is not None else {}))
            out = out or r
            t += d
        return {"track": out.get("track") if out else None, "start_sec": round(pos, 2)}
    # overlay: on a free video track above, nothing moves
    total = sum(durations)
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    if not state["tracks"]:
        return await _place(sc, clips, durations, "end", keep_audio, None)
    tr = track if track is not None else await _free_video_track(sc, pos, pos + total)
    items, t = [], pos
    for c, d in zip(clips, durations):
        items.append({"path": str(c), "in_sec": 0, "out_sec": round(d, 3), "position_sec": round(t, 3),
                      **({} if keep_audio else {"gain_db": -70})})
        t += d
    await sc.call("timeline.place_clips", track=tr, clips=items, label="Muse 生成的片段")
    return {"track": tr, "start_sec": round(pos, 2)}


async def muse_clip(ctx: TaskContext, cfg: Config, sc, *, prompt: str = "", mode: str = "text",
                    images: list[str] | None = None, ref_kind: str = "character", dialogue: str = "",
                    polish: bool = True, style: str = "写实电影", orientation: str = "auto",
                    place: str = "overlay", keep_audio: bool = True, track: int | None = None,
                    dry_run: bool = False, force_resend: list[int] | None = None) -> dict[str, Any]:
    if mode not in ("text", "refs", "animate"):
        raise MuseError("mode 只能是 text / refs / animate")
    if place not in ("overlay", "insert", "end", "none"):
        raise MuseError("place 只能是 overlay / insert / end / none")
    if ref_kind not in ("character", "product"):
        raise MuseError("ref_kind 只能是 character / product")
    imgs = _images(images)
    prompt, dialogue = P.clean(prompt), P.clean(dialogue).strip("“”\"")
    if mode in ("refs", "animate") and not imgs:
        raise MuseError("请选择图片")
    if mode != "animate" and not prompt:
        raise MuseError("请写上想要的画面")
    if mode == "refs" and len(imgs) > 3:
        raise MuseError("参考图最多 3 张")
    orient = await _orientation(sc, orientation)
    key = short_hash(mode, prompt, [str(p.resolve()) for p in imgs], [p.stat().st_mtime for p in imgs], ref_kind,
                     dialogue, polish, style, orient)
    work = output_root(cfg) / "片段" / key
    scenes = await _clip_scenes(ctx, cfg, work, mode=mode, prompt=prompt, images=imgs, ref_kind=ref_kind,
                                dialogue=dialogue, polish=polish, style=style, orientation=orient)
    what = {"text": "生成视频片段", "refs": "参考图生成片段", "animate": "照片动起来"}[mode]
    if dry_run:
        res = await generate(ctx, cfg, scenes, work, dry_run=True, force_resend=force_resend, lo=10, hi=95,
                             label=what)
        out = _plan_summary(res, what)
        out.update(work_dir=str(work), prompts=[s["prompt"] for s in scenes], orientation=orient)
        return out
    res = await generate(ctx, cfg, scenes, work, force_resend=force_resend, lo=10, hi=92, label=what)
    clips = [Path(c) for c in res["clips"]]
    infos = [await clip_info(cfg, c) for c in clips]
    notes = []
    for k, (c, i) in enumerate(zip(clips, infos)):
        if not aspect_ok(i, orient):
            notes.append(f"第 {k + 1} 段是 {i['width']}×{i['height']}，和要的{'横屏' if orient == 'landscape' else '竖屏'}不一致")
    placed: dict[str, Any] = {}
    if place != "none" and sc is not None:
        ctx.progress(95, "放到时间线上…")
        placed = await _place(sc, clips, [i["duration"] or 10.0 for i in infos], place, keep_audio, track)
    where = {"overlay": f"放在视频轨 {placed.get('track')}（从 {placed.get('start_sec')} 秒开始，盖在原画面上面）",
             "insert": f"插入在 {placed.get('start_sec')} 秒（后面的内容往后移）",
             "end": "接在时间线末尾", "none": "没有放上时间线"}[place if sc is not None else "none"]
    total = sum(i["duration"] for i in infos)
    summary = (f"Muse {what}完成：{len(clips)} 段，共 {total:.1f} 秒，{where}。\n"
               + "".join(f"  {c}\n" for c in clips)
               + "".join(f"注意：{n}\n" for n in notes)
               + f"提示词保存在 {work / 'prompts.json'}")
    return {"summary": summary, "clips": [str(c) for c in clips], "durations": [i["duration"] for i in infos],
            "work_dir": str(work), "orientation": orient, "notes": notes, **placed}


# ---------------------------------------------------------------------------
# story / ad

def _load(folder: str | Path) -> tuple[Path, dict[str, Any]]:
    d = Path(folder)
    f = d / STORY_FILE
    if not f.exists():
        raise MuseError(f"不是短剧文件夹（没有 {STORY_FILE}）：{d}")
    return d, json.loads(f.read_text(encoding="utf-8"))


def _save(d: Path, story: dict[str, Any]) -> None:
    (d / STORY_FILE).write_text(json.dumps(story, ensure_ascii=False, indent=1), encoding="utf-8")


def _merge_edit(story: dict[str, Any], edited: dict[str, Any] | None) -> dict[str, Any]:
    """The dialog sends back {title, characters, scenes} after the user edited them."""
    if not edited:
        return story
    keep = {c["id"]: c.get("portrait", "") for c in story.get("characters", [])}
    norm = P.normalize_plan(edited)
    for c in norm["characters"]:
        c["portrait"] = c.get("portrait") or keep.get(c["id"], "")
    story.update(title=norm["title"] or story.get("title"), characters=norm["characters"], scenes=norm["scenes"])
    for k in ("style", "orientation"):
        if edited.get(k):
            story[k] = edited[k]
    return story


async def muse_story_plan(ctx: TaskContext, cfg: Config, sc=None, *, brief: str, genre: str = "story",
                          scenes: int = 6, orientation: str = "landscape", style: str = "写实电影", title: str = "",
                          product_images: list[str] | None = None, folder: str | None = None) -> dict[str, Any]:
    from . import voice

    brief = P.clean(brief)
    if not brief:
        raise MuseError("请写上故事或广告内容")
    if genre not in ("story", "ad"):
        raise MuseError("genre 只能是 story（短剧）或 ad（广告）")
    if orientation not in ORIENTATIONS:
        orientation = "landscape"
    from .run import max_clips

    scenes = max(1, min(int(scenes or 6), max_clips(cfg)))
    products = [str(p) for p in _images(product_images)][:3]
    ctx.progress(5, "AI 写分镜、角色造型和台词…")
    plan = await P.storyboard(_writer(cfg), brief, genre=genre, scenes=scenes, orientation=orientation, style=style,
                              title=title, has_product_images=bool(products))
    if title:
        plan["title"] = title
    d = Path(folder) if folder else output_root(cfg) / f"{_stamp()}-{_safe(plan['title'])}"
    d.mkdir(parents=True, exist_ok=True)
    story = {"version": 1, "genre": genre, "brief": brief, "style": style, "orientation": orientation,
             "product_images": products, **plan}
    _save(d, story)
    ok, why = voice.available(cfg)
    lines = [f"{k + 1}. {s['title']}" for k, s in enumerate(plan["scenes"])]
    n_portraits = len(plan["characters"])
    return {"summary": (f"分镜写好了：《{plan['title']}》{len(plan['scenes'])} 段 × 10 秒，"
                        f"{n_portraits} 个角色。\n" + "\n".join(lines)
                        + f"\n\n生成要用 {n_portraits} 次（定妆照）+ {len(plan['scenes'])} 次（视频）Muse 额度。"
                        + f"\n保存在 {d / STORY_FILE}"),
            "folder": str(d), "story": story, "voice_unify_available": ok, "voice_unify_note": why}


async def _portraits(ctx: TaskContext, cfg: Config, d: Path, story: dict[str, Any], *, dry_run: bool,
                     regenerate: list[str], lo: float, hi: float) -> dict[str, Any]:
    chars = story.get("characters") or []
    cdir = d / "characters"
    need = [c for c in chars if c["id"] in regenerate or not (d / (c.get("portrait") or "_")).exists()]
    if not chars or not need:
        return {"generations": 0, "plan": [], "portraits": {c["id"]: str(d / c["portrait"]) for c in chars if c.get("portrait")}}
    style = story.get("style") or "写实电影"
    scenes = [{"prompt": P.portrait_prompt(c["card"], c["name"], style), "name": f"char_{c['id']}"} for c in chars]
    force = [k + 1 for k, c in enumerate(chars) if c["id"] in regenerate]
    res = await generate(ctx, cfg, scenes, cdir, kind="image", dry_run=dry_run, force_resend=force, lo=lo, hi=hi,
                         label="定妆照")
    if dry_run:
        return _plan_summary(res, "定妆照")
    out = {}
    for c, img in zip(chars, res["clips"]):
        png = await fit_image(cfg, Path(img), cdir / f"char_{c['id']}.png", story["orientation"], "keep") \
            if not img.lower().endswith(".png") else Path(img)
        c["portrait"] = str(png.relative_to(d))
        out[c["id"]] = str(png)
    _save(d, story)
    return {"generations": len(need), "portraits": out}


async def muse_portraits(ctx: TaskContext, cfg: Config, sc=None, *, folder: str, story: dict[str, Any] | None = None,
                         regenerate: list[str] | None = None, dry_run: bool = False) -> dict[str, Any]:
    d, data = _load(folder)
    data = _merge_edit(data, story)
    _save(d, data)
    res = await _portraits(ctx, cfg, d, data, dry_run=dry_run, regenerate=list(regenerate or []), lo=0, hi=100)
    if dry_run:
        return res
    names = {c["id"]: c["name"] for c in data.get("characters", [])}
    return {"summary": "定妆照：" + ("、".join(names.get(k, k) for k in res["portraits"]) or "没有角色"),
            "portraits": res["portraits"], "story": data, "folder": str(d)}


async def _scene_list(cfg: Config, d: Path, story: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    orient = story.get("orientation") or "landscape"
    style = story.get("style") or "写实电影"
    chars = {c["id"]: c for c in story.get("characters") or []}
    products = []
    for k, p in enumerate(story.get("product_images") or []):
        if Path(p).exists():
            products.append(str(await fit_image(cfg, Path(p), d / "refs" / f"product_{k + 1:02d}.png", orient, "pad")))
    notes, scenes = [], []
    for k, s in enumerate(story.get("scenes") or []):
        present = [chars[c] for c in s.get("characters") or [] if c in chars]
        refs, ref_names = list(products), []
        for c in present:
            if c.get("portrait") and (d / c["portrait"]).exists():
                refs.append(str(await fit_image(cfg, d / c["portrait"], d / "characters" / f"char_{c['id']}_{orient}.png",
                                                orient, "pad")))
                ref_names.append(c["name"])
            elif c.get("portrait") is not None:
                notes.append(f"{c['name']}还没有定妆照，第 {k + 1} 段只用文字描述造型")
        kind = "product" if products else ("character" if ref_names else "")
        prompt = P.compose(s.get("visual") or "", orientation=orient, refs=kind, style=style,
                           present=[c["name"] for c in present], lines=s.get("lines") or [],
                           ref_names=ref_names, cards=[f"{c['name']}：{c['card']}" for c in present if c.get("card")])
        scenes.append({"prompt": prompt, "refs": refs[:4], "name": f"scene_{k + 1:02d}"})
    return scenes, sorted(set(notes))


async def _clips(ctx: TaskContext, cfg: Config, d: Path, story: dict[str, Any], *, count: int | None, dry_run: bool,
                 force_resend: list[int] | None, lo: float, hi: float) -> dict[str, Any]:
    scenes, notes = await _scene_list(cfg, d, story)
    if count:
        scenes = scenes[:count]
    (d / "prompts.json").write_text(json.dumps(scenes, ensure_ascii=False, indent=1), encoding="utf-8")
    res = await generate(ctx, cfg, scenes, d / "clips", dry_run=dry_run, force_resend=force_resend, lo=lo, hi=hi,
                         label="短剧片段")
    if dry_run:
        out = _plan_summary(res, "视频片段")
        out["notes"] = notes
        return out
    clips = [Path(c) for c in res["clips"]]
    infos = [await clip_info(cfg, c) for c in clips]
    orient = story.get("orientation") or "landscape"
    for k, i in enumerate(infos):
        if not aspect_ok(i, orient):
            notes.append(f"第 {k + 1} 段是 {i['width']}×{i['height']}，不是要的{'横屏' if orient == 'landscape' else '竖屏'}")
    frames = [await _frame(cfg, c, min(4.0, max(0.5, (i["duration"] or 10) / 2))) for c, i in zip(clips, infos)]
    return {"clips": [str(c) for c in clips], "infos": infos, "frames": frames, "notes": notes}


async def muse_story_clips(ctx: TaskContext, cfg: Config, sc=None, *, folder: str, story: dict[str, Any] | None = None,
                           count: int | None = None, dry_run: bool = False,
                           force_resend: list[int] | None = None) -> dict[str, Any]:
    d, data = _load(folder)
    data = _merge_edit(data, story)
    _save(d, data)
    res = await _clips(ctx, cfg, d, data, count=count, dry_run=dry_run, force_resend=force_resend, lo=0, hi=95)
    if dry_run:
        return res
    i0 = res["infos"][0] if res["infos"] else {}
    res["summary"] = (f"生成了 {len(res['clips'])} 段（第 1 段 {i0.get('width')}×{i0.get('height')}，"
                      f"{i0.get('duration', 0):.1f} 秒）。\n" + "".join(f"注意：{n}\n" for n in res["notes"]))
    res["folder"] = str(d)
    return res


async def muse_story_make(ctx: TaskContext, cfg: Config, sc, *, folder: str, story: dict[str, Any] | None = None,
                          voice_unify: bool = False, subtitles: bool = True, burn_in: bool = True,
                          discard_unsaved: bool = False, export: bool = True, dry_run: bool = False,
                          force_resend: list[int] | None = None) -> dict[str, Any]:
    from ..pipelines import export_result, subtitle_style
    from ..subtitles import to_srt

    t0 = time.time()
    d, data = _load(folder)
    data = _merge_edit(data, story)
    _save(d, data)
    if dry_run:
        a = await _portraits(ctx, cfg, d, data, dry_run=True, regenerate=[], lo=0, hi=40)
        b = await _clips(ctx, cfg, d, data, count=None, dry_run=True, force_resend=force_resend, lo=40, hi=95)
        n = int(a.get("generations", 0)) + int(b["generations"])
        lines = (a.get("plan") and ["定妆照："] + a["plan"] or []) + ["视频："] + b["plan"]
        return {"dry_run": True, "generations": n, "plan": lines, "notes": b.get("notes", []),
                "summary": f"要发送 {n} 次生成。\n" + "\n".join(lines)}
    notes: list[str] = []
    await _portraits(ctx, cfg, d, data, dry_run=False, regenerate=[], lo=0, hi=10)
    res = await _clips(ctx, cfg, d, data, count=None, dry_run=False, force_resend=force_resend, lo=10, hi=75)
    notes += res["notes"]
    clips = [Path(c) for c in res["clips"]]
    infos = res["infos"]
    offsets, t = [], 0.0
    for i in infos:
        offsets.append(round(t, 3))
        t += i["duration"] or 10.0
    total = t
    orient = data.get("orientation") or "landscape"

    cues: list[dict[str, Any]] = []
    segs: list[dict[str, Any]] = []
    has_lines = any(s.get("lines") for s in data["scenes"])
    if has_lines and (subtitles or voice_unify):
        from .subs import clip_cues

        def prog(k: int, n: int) -> None:
            ctx.progress(76 + 6 * k / max(n, 1), f"对齐台词字幕 {k + 1}/{n}（本地 Whisper）…")
        cues, segs, sub_notes = await clip_cues(
            cfg, [{"path": str(c), "offset": o, "duration": i["duration"] or 10.0, "lines": s.get("lines") or []}
                  for c, o, i, s in zip(clips, offsets, infos, data["scenes"])],
            d / "subs", 18 if orient == "landscape" else 12, prog)
        notes += sub_notes
    used = clips
    if voice_unify and has_lines:
        from . import voice

        used, note = await voice.unify(ctx, cfg, clips, segs, d / "clips_vc", 82, 90)
        notes.append(note)

    ctx.progress(90, "在 AICut 里搭建时间线…")
    i0 = infos[0]
    fps = i0.get("fps") or 24
    await sc.call("project.new", force=discard_unsaved,
                  profile={"width": i0["width"] or ORIENTATIONS[orient][3], "height": i0["height"] or ORIENTATIONS[orient][4],
                           "fps": round(fps, 3) if abs(fps - round(fps)) > 0.01 else int(round(fps))})
    first = await sc.call("timeline.insert", path=str(used[0]), in_sec=0, out_sec=round(infos[0]["duration"], 3))
    track = first["track"]
    if len(used) > 1:
        await sc.call("timeline.place_clips", track=track, label="Muse 短剧：画面", clips=[
            {"path": str(c), "in_sec": 0, "out_sec": round(i["duration"] or 10.0, 3), "position_sec": o}
            for c, i, o in list(zip(used, infos, offsets))[1:]])
    await sc.call("timeline.track", track=track, name="画面")
    sub_line = ""
    if cues and subtitles:
        srt = d / "台词.srt"
        srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
        imp = await sc.call("subtitles.import", path=str(srt), name="台词字幕", language="chi")
        if burn_in:
            style = subtitle_style(cfg)
            if orient == "portrait":
                style["geometry"] = "8%/70%:84%x12%"
            await sc.call("subtitles.burn_in", name=imp["name"], **style)
        sub_line = f"台词字幕 {len(cues)} 条（字幕轨“{imp['name']}”，可在字幕面板里改）。"
    title = data.get("title") or "AI短剧"
    project = d / f"{_safe(title)}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    video, export_line = None, "满意后 AI > 快速导出 MP4。"
    if export:
        video, export_line = await export_result(ctx, sc, d / f"{_safe(title)}.mp4", 92, 99.5)
    summary = (f"《{title}》完成：{len(clips)} 段，{total:.1f} 秒，{'横屏' if orient == 'landscape' else '竖屏'}"
               f" {i0['width']}×{i0['height']}。\n{sub_line}\n"
               + "".join(f"注意：{n}\n" for n in notes if n)
               + f"工程已保存：{project}\n用时 {time.time() - t0:.0f} 秒。\n{export_line}\n"
               "某一段不满意：在对话框里改这段的画面或台词再生成（只重做改过的段），或者勾“重新生成第 N 段”。")
    return {"summary": summary, "project": str(project), "video": video, "clips": [str(c) for c in used],
            "duration_sec": round(total, 2), "subtitles": len(cues), "notes": notes, "folder": str(d)}


async def muse_login(ctx: TaskContext, cfg: Config, sc=None) -> dict[str, Any]:
    from .run import login

    ok = await login(ctx, cfg)
    return {"logged_in": ok, "summary": "Muse 已登录，可以生成视频了。" if ok else
            "没有检测到登录（窗口被关掉或超时）。Muse 只对美国和加拿大开放，需要 Meta 账号。"}


async def muse_check(ctx: TaskContext, cfg: Config, sc=None) -> dict[str, Any]:
    from .run import check

    ctx.progress(-1, "检查 Muse 登录状态（后台浏览器）…")
    ok = await check(cfg)
    return {"logged_in": ok, "summary": "Muse 已登录。" if ok else "Muse 没有登录：请用 AI > Muse 视频生成 > 登录 Muse。"}
