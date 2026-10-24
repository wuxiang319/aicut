"""One-click commentary: source video -> narrated, subtitled, scored AICut timeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..ai import tts
from ..ai.asr import transcribe_local
from ..ai.audio import wav_duration
from ..client import ShotcutClient
from ..config import Config
from ..subtitles import segments_to_cues, to_srt
from ..tasks import TaskContext
from . import bgm as bgm_lib
from . import hardsub as hardsub_lib
from .checks import snap_window, speaker_claim, verify_quotes
from .media import loudness, probe, shot_cuts, strip_jpeg
from .resolve import find_anchor, find_anchor_between, sentence_end
from .scenes import build_scenes, build_tokens, hms, scene_text

GAP = 0.12          # pause after each narration sentence (seconds)
OUTRO_RATE_DELTA = -6
FADE_OUT = 1.5


@dataclass
class Unit:
    id: str
    kind: str                    # narr | quote
    act: int
    text: str                    # narration text, or quote subtitle
    anchor: str
    scene: str | None = None
    chapter: str = ""
    role: str = ""               # hook | outro | ""
    priority: str = "normal"
    match_start: float = 0.0
    match_end: float = 0.0
    quote_end: float = 0.0
    src_in: float = 0.0
    src_out: float = 0.0
    audio: str = ""
    audio_dur: float = 0.0
    shift: float = 0.0
    review: dict[str, Any] = field(default_factory=dict)


def _settings(p: dict[str, Any], cfg: Config) -> dict[str, Any]:
    kind = p.get("kind", "film")
    if kind not in ("film", "recap"):
        raise ValueError("kind 必须是 film（电影解说）或 recap（剧集解说）")
    target = float(p.get("target_minutes") or (15 if kind == "film" else 8))
    return {
        "source": p.get("source", ""),
        "kind": kind,
        "mode": p.get("mode", "story"),
        "target_sec": max(60.0, target * 60),
        "title": p.get("title", ""),
        "start_sec": float(p.get("start_sec") or 0),
        "cutoff_sec": float(p.get("cutoff_sec") or 0),
        "language": p.get("language") or "auto",
        "engine": p.get("engine") or cfg.get("tts", "engine"),
        "voice": p.get("voice") or "",
        "style": p.get("style") or "",
        "rate": float(p.get("rate") if p.get("rate") is not None else (cfg.get("commentary", "rate") or 22)),
        "bgm_mode": (p.get("bgm") or {}).get("mode", "auto"),
        "bgm_files": (p.get("bgm") or {}).get("files", []),
        "hook_style": p.get("hook_style") or "auto",
        "hook_note": p.get("hook_note", ""),
        "ending_style": p.get("ending_style") or "auto",
        "ending_note": p.get("ending_note", ""),
        "extra": p.get("extra", ""),
        "finale": bool(p.get("finale", kind == "film")),
        "visual_review": bool(p.get("visual_review", cfg.get("commentary", "visual_review"))),
        "hardsub": p.get("hardsub") or cfg.get("commentary", "hardsub") or "auto",
        "hardsub_band": p.get("hardsub_band"),  # optional manual [y0, y1] as fractions of the height
        "force": bool(p.get("force", False)),
    }


def _source_key(src: Path) -> dict[str, Any]:
    st = src.stat()
    return {"path": str(src), "size": st.st_size, "mtime": int(st.st_mtime)}


async def _cached(path: Path, key: dict[str, Any], make) -> Any:
    """JSON cache next to the work files, invalidated when the source file changes."""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("_key") == key:
                return data["value"]
        except (ValueError, KeyError):
            pass
    value = await make()
    if value is not None:  # failures are not cached
        path.write_text(json.dumps({"_key": key, "value": value}, ensure_ascii=False), encoding="utf-8")
    return value


def _cps(rate: float) -> float:
    """Chinese characters per second for Azure neural voices (SOP: +22% ~ 5.2)."""
    return 4.3 * (1 + rate / 100.0)


def _hash(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


async def _transcript(ctx: TaskContext, cfg: Config, src: Path, work: Path, language: str,
                      lo: float, hi: float) -> dict[str, Any]:
    model = cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model")
    st = src.stat()
    cache = work / f"transcript-{model}-{language}.json"
    key = {"path": str(src), "size": st.st_size, "mtime": int(st.st_mtime)}
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("_key") == key and data.get("segments"):
            ctx.progress(hi, f"使用已缓存的转写（{len(data['segments'])} 句台词）")
            return data

    def on_progress(p: float, msg: str) -> None:
        ctx.progress(-1 if p < 0 else lo + (hi - lo) * p / 100.0, "全片转写：" + msg)

    lang = None if language == "auto" else language
    data = await transcribe_local(cfg, src, lang, on_progress, word_timestamps=True, model=model)
    data["_key"] = key
    cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _plan_acts(outline: dict[str, Any], scene_ids: list[str], total_lines: int) -> list[dict[str, Any]]:
    acts = [a for a in outline.get("acts", []) if a.get("first_scene") in scene_ids and a.get("last_scene") in scene_ids]
    acts.sort(key=lambda a: scene_ids.index(a["first_scene"]))
    if len(acts) < 2:  # fallback: equal split
        n = len(scene_ids)
        bounds = [0, n // 5, n // 2, (4 * n) // 5, n]
        shares = [0.2, 0.3, 0.3, 0.2]
        acts = [{"act": i + 1, "title": ["建置", "对抗", "高潮", "收束"][i], "first_scene": scene_ids[bounds[i]],
                 "last_scene": scene_ids[max(bounds[i], bounds[i + 1] - 1)],
                 "lines": int(total_lines * shares[i]), "bgm_mood": ["悬疑", "紧张", "激昂", "忧伤"][i]}
                for i in range(4)]
    # make ranges contiguous and scale line counts to the target
    for i, a in enumerate(acts):
        a["act"] = i + 1
        if i + 1 < len(acts):
            nxt = scene_ids.index(acts[i + 1]["first_scene"])
            a["last_scene"] = scene_ids[max(scene_ids.index(a["first_scene"]), nxt - 1)]
    acts[-1]["last_scene"] = scene_ids[-1]
    acts[0]["first_scene"] = scene_ids[0]
    planned = sum(int(a.get("lines") or 0) for a in acts) or 1
    for a in acts:
        a["lines"] = max(8, round(int(a.get("lines") or total_lines / len(acts)) * total_lines / planned))
    return acts


def _dialogue_at(segments: list[dict[str, Any]], a: float, b: float) -> str:
    return " / ".join(s["text"].strip() for s in segments if s["end"] > a and s["start"] < b)[:200]


def _assign_windows(units: list[Unit], start: float, cutoff: float, cuts: list[float] | None = None) -> int:
    """Source windows: narration plays over the anchor's moment; time only moves forward.
    Narration windows are nudged (<= 0.6 s) off hard cuts so no clip starts or ends with a
    few frames of another shot; quotes are never moved. Returns how many were nudged."""
    cursor = start
    snapped = 0
    for u in units:
        u.shift = 0.0
        if u.kind == "narr":
            length = u.audio_dur + GAP
            t0 = max(start, u.match_start - 0.25)
            if u.role != "hook" and t0 < cursor - 0.05:
                u.shift = cursor - t0
                t0 = cursor
            if t0 + length > cutoff - 0.5:
                t0 = max(start, cutoff - 0.5 - length)
            if cuts:
                lo = start if u.role == "hook" else max(start, cursor - 0.05)
                s = snap_window(cuts, t0, length, lo, cutoff - 0.5)
                if s != t0:
                    snapped += 1
                    t0 = s
            u.src_in, u.src_out = t0, t0 + length
            if u.role != "hook":
                cursor = max(cursor, u.src_out)
        else:
            u.src_in = max(start, u.match_start - 0.1)
            u.src_out = min(cutoff - 0.5, u.quote_end + 0.3)
            cursor = max(cursor, u.src_out)
    return snapped


def _gate_quotes(units: list[Unit], segments: list[dict[str, Any]], max_quotes: int) -> tuple[list[Unit], list[str]]:
    """SOP quote gate: length, clarity, spacing, budget by priority. Returns kept units + notes."""
    notes: list[str] = []
    cands = [u for u in units if u.kind == "quote"]
    order = {"high": 0, "normal": 1, "low": 2}
    accepted: list[Unit] = []
    for u in sorted(cands, key=lambda u: order.get(u.priority, 1)):
        length = u.quote_end + 0.3 - (u.match_start - 0.1)
        seg = next((s for s in segments if s["start"] <= u.match_start + 0.05 <= s["end"] + 0.05), None)
        if not 1.2 <= length <= 8.0:
            notes.append(f"{u.id} 原声时长 {length:.1f}s 不在 1.2~8 秒")
            continue
        if seg and (seg.get("avg_logprob", 0) < -1.0 or seg.get("no_speech_prob", 0) > 0.6):
            notes.append(f"{u.id} 原声识别置信度低")
            continue
        gap = 12.0 if u.priority == "high" else 30.0
        if any(abs(u.match_start - a.match_start) < gap for a in accepted):
            notes.append(f"{u.id} 与其他原声在原片里相距太近")
            continue
        if len(accepted) >= max_quotes:
            notes.append(f"{u.id} 超出原声名额")
            continue
        accepted.append(u)
    keep_ids = {u.id for u in accepted}
    kept: list[Unit] = []
    narr_since = 99
    for u in units:
        if u.kind == "quote":
            if u.id not in keep_ids or narr_since < 2 or u.role == "outro":
                if u.id in keep_ids:
                    notes.append(f"{u.id} 与上一条原声之间解说太少")
                continue
            narr_since = 0
        else:
            narr_since += 1
        kept.append(u)
    return kept, notes


async def make_commentary(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .writer import Writer  # needs LLM config only when actually used

    t_start = time.time()
    s = _settings(params, cfg)
    src = Path(s["source"])
    if not src.is_file():
        raise RuntimeError(f"找不到原片：{src}")
    info = await sc.call("project.info")
    if info.get("modified") and not s["force"]:
        raise RuntimeError("当前工程有未保存的修改。请先保存（或关闭）当前工程再生成解说，生成时会新建工程。")

    meta = await probe(cfg, src)
    if not meta["has_audio"]:
        raise RuntimeError("原片没有音轨，无法转写台词")
    work = src.parent / f"{src.stem}.aicut解说"
    (work / "tts").mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"settings": s, "source": meta}

    # 1. Transcript + shot cuts (in parallel; both cached) ---------------------
    key = _source_key(src)

    async def detect_cuts() -> list[float] | None:
        try:
            return await shot_cuts(cfg, src)
        except RuntimeError as e:
            report["shot_cuts_error"] = str(e)[:200]
            return None

    tr, cuts = await asyncio.gather(_transcript(ctx, cfg, src, work, s["language"], 1, 30),
                                    _cached(work / "shots.json", key, detect_cuts))
    cuts = sorted(cuts or [])
    segments = [x for x in tr["segments"] if x["end"] > s["start_sec"]]
    if not segments:
        raise RuntimeError("没有识别到台词")
    cutoff = s["cutoff_sec"] or min(meta["duration"], segments[-1]["end"] + 2.0)
    segments = [x for x in segments if x["start"] < cutoff]
    tokens = build_tokens(segments)
    scenes = build_scenes(segments, tokens, cutoff=cutoff, cuts=cuts or None)
    report["shot_cuts"] = len(cuts)

    # hard subtitles burned into the picture
    band = None
    if s["hardsub"] != "off":
        if s["hardsub_band"]:
            band = [float(x) for x in s["hardsub_band"]][:2]
            report["hardsub"] = {"band": band, "manual": True}
        else:
            async def detect_band() -> dict[str, Any]:
                return await hardsub_lib.detect(cfg, src, segments, meta["width"], meta["height"],
                                                s["start_sec"], cutoff)
            ctx.progress(30, "检查原片画面里有没有自带字幕…")
            report["hardsub"] = await _cached(work / "hardsub.json", {**key, "v": 1}, detect_band)
            band = report["hardsub"].get("band")
    if len(scenes) < 4:
        raise RuntimeError(f"台词太少（{len(scenes)} 个场景），不适合做解说")
    scene_ids = [x.id for x in scenes]
    (work / "scenes.txt").write_text(scene_text(scenes, segments), encoding="utf-8")

    # 2. Dossier + outline -----------------------------------------------------
    writer = Writer(cfg)
    total_lines = max(20, round(s["target_sec"] * _cps(s["rate"]) * 0.85 / 19))
    ctx.progress(31, f"大模型通读全片 {len(scenes)} 个场景，整理人物、情节和四幕结构…")
    outline = await writer.outline(scene_text(scenes, segments), s, total_lines, scene_ids)
    if s["title"]:
        outline["title"] = s["title"]
    acts = _plan_acts(outline, scene_ids, total_lines)
    outline["acts"] = acts
    (work / "dossier.json").write_text(json.dumps(outline, ensure_ascii=False, indent=1), encoding="utf-8")

    # 3. Scene-First lines per act ------------------------------------------
    raw: list[dict[str, Any]] = []
    prev_tail: list[str] = []
    for i, act in enumerate(acts):
        ctx.progress(34 + 14 * i / len(acts), f"撰写第 {act['act']} 幕《{act.get('title', '')}》约 {act['lines']} 句…")
        ids = set(scene_ids[scene_ids.index(act["first_scene"]):scene_ids.index(act["last_scene"]) + 1])
        if i == 0 and (outline.get("hook") or {}).get("scene") in scene_ids:
            ids.add(outline["hook"]["scene"])
        lines = await writer.act_lines(act, scene_text(scenes, segments, ids), outline, s,
                                       i == 0, i == len(acts) - 1, prev_tail)
        for ln in lines:
            ln["act"] = act["act"]
        raw.extend(lines)
        prev_tail = [ln.get("text", "") for ln in lines if ln.get("type") != "quote"][-3:]

    # 4. Resolve anchors (+ one repair round) --------------------------------
    ctx.progress(49, f"把 {len(raw)} 句解说对齐到原片台词…")

    def resolve(ln: dict[str, Any]):
        m = find_anchor(ln.get("anchor", ""), tokens, segments, scenes, ln.get("scene"))
        return m

    matches = [resolve(ln) for ln in raw]
    bad = [dict(ln, _i=k) for k, (ln, m) in enumerate(zip(raw, matches)) if m is None]
    if bad:
        bad_scenes = {b.get("scene") for b in bad}
        near = set()
        for sid in bad_scenes:
            if sid in scene_ids:
                k = scene_ids.index(sid)
                near.update(scene_ids[max(0, k - 1):k + 2])
        try:
            fixes = await writer.repair_anchors(bad, scene_text(scenes, segments, near or None))
        except Exception:
            fixes = {}
        for k, f in fixes.items():
            if 0 <= k < len(raw) and matches[k] is None:
                raw[k].update({kk: v for kk, v in f.items() if kk in ("scene", "anchor", "text") and v})
                matches[k] = resolve(raw[k])
    unmatched = [ln.get("text") or ln.get("subtitle") for ln, m in zip(raw, matches) if m is None]

    units: list[Unit] = []
    hook_left = 2
    for ln, m in zip(raw, matches):
        if m is None:
            continue
        is_quote = ln.get("type") == "quote"
        text = (ln.get("subtitle") if is_quote else ln.get("text")) or ""
        if not text.strip():
            continue
        role = ln.get("role", "")
        if not is_quote and ln.get("act") == 1 and ln.get("chapter") == "钩子" and hook_left > 0:
            role, hook_left = "hook", hook_left - 1
        u = Unit(id=f"{'q' if is_quote else 'u'}_{len(units) + 1:03d}", kind="quote" if is_quote else "narr",
                 act=int(ln.get("act", 1)), text=text.strip(), anchor=ln.get("anchor", ""),
                 scene=ln.get("scene"), chapter=ln.get("chapter", ""), role=role,
                 priority=ln.get("priority", "normal"), match_start=m.start, match_end=m.end)
        if is_quote:
            u.quote_end = sentence_end(tokens, segments, m)
        units.append(u)

    # 4b. Quote check: re-listen to every candidate clip, fix cut-off endings ---------
    quotes = [u for u in units if u.kind == "quote"]
    quote_notes: list[str] = []
    if quotes:
        ctx.progress(49.5, f"复核 {len(quotes)} 条原声候选（结尾是否被切断、重新识别是否一致）…")

        def original_text(a: float, b: float) -> str:
            return "".join(t.text for t in tokens if a <= (t.start + t.end) / 2 <= b)

        drop, quote_notes, report["quote_check"] = await verify_quotes(
            cfg, src, quotes, original_text, tr.get("language"), cutoff,
            cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model"))
        units = [u for u in units if u.id not in drop]
    target_min = s["target_sec"] / 60
    max_quotes = 4 if target_min <= 6 else 6 if target_min <= 12 else 8 if target_min <= 20 else 10
    units, gate_notes = _gate_quotes(units, segments, max_quotes)
    quote_notes += gate_notes

    # 4c. Lines whose anchor lies > 3 s behind the picture: re-anchor or drop -----------
    cps = _cps(s["rate"])
    repaired = dropped = 0
    for _round in range(2):
        for u in units:
            if u.kind == "narr" and not u.audio:
                u.audio_dur = len(u.text) / cps + 0.15  # estimate until TTS has run
        _assign_windows(units, s["start_sec"], cutoff, cuts)
        late = [u for u in units if u.kind == "narr" and u.role != "hook" and u.shift > 3]
        if not late:
            break
        ctx.progress(49.8, f"{len(late)} 句解说落后画面 3 秒以上，重新对齐…")
        prev_text = {}
        last = ""
        for u in units:
            prev_text[u.id] = last
            if u.kind == "narr":
                last = u.text
        items = []
        for u in late:
            pic = u.src_in
            lines = [f"  {hms(sg['start'])} {sg['text'].strip()}" for sg in segments
                     if pic - 1.0 <= sg["start"] <= pic + 40.0]
            items.append({"id": u.id, "text": u.text, "anchor": u.anchor, "anchor_time": hms(u.match_start),
                          "picture_time": hms(pic), "prev": prev_text.get(u.id, ""),
                          "dialogue": "\n".join(lines[:25]) or "  （这段没有台词）"})
        try:
            fixes = await writer.repair_shifts(items)
        except Exception:
            break
        by_id = {u.id: u for u in late}
        gone: set[str] = set()
        for uid, f in fixes.items():
            u = by_id.get(uid)
            if not u:
                continue
            if f.get("drop"):
                gone.add(uid)
                dropped += 1
                continue
            m = find_anchor_between(f.get("anchor", ""), tokens, segments, u.src_in - 1.0, u.src_in + 45.0)
            if m:
                u.anchor, u.match_start, u.match_end = f["anchor"], m.start, m.end
                if f.get("text"):
                    u.text = str(f["text"]).strip()
                repaired += 1
        units = [u for u in units if u.id not in gone]
    report["shift_repair"] = {"repaired": repaired, "dropped": dropped}
    for u in units:
        if u.kind == "narr":
            u.audio_dur = 0.0
    if sum(1 for u in units if u.kind == "narr") < 8:
        raise RuntimeError(f"能对齐到原片台词的解说太少（{len(unmatched)} 句没对上）。可以换一个更大的转写模型再试。")

    # 5. Narration TTS -------------------------------------------------------
    engine = s["engine"]
    voice = s["voice"] or (cfg.get("commentary", "voice") if engine == "azure" else tts.default_voice(cfg, engine))
    narr = [u for u in units if u.kind == "narr"]
    sem = asyncio.Semaphore(2 if engine == "azure" else 4)
    done = 0

    async def synth(u: Unit) -> None:
        nonlocal done
        rate = s["rate"] + (OUTRO_RATE_DELTA if u.role == "outro" else 0)
        path = work / "tts" / f"{_hash(engine, voice, rate, s['style'], u.text)}.wav"
        if not path.exists():
            async with sem:
                tmp = path.with_suffix(".part.wav")
                await tts.synthesize_to_wav(cfg, engine, u.text, voice, rate, tmp, s["style"] or None)
                tmp.replace(path)
        u.audio, u.audio_dur = str(path), wav_duration(path)
        done += 1
        ctx.progress(50 + 20 * done / len(narr), f"合成解说配音 {done}/{len(narr)}（{engine} / {voice}）…")

    await asyncio.gather(*(synth(u) for u in narr))
    report["flash_fixed"] = _assign_windows(units, s["start_sec"], cutoff, cuts)

    # 6. AI visual review: first/middle/last frame + speaker, up to 3 rounds -------------
    review_stats: dict[str, Any] = {"checked": 0, "mismatch": 0, "rewritten": 0, "rounds": 0,
                                    "speaker_checks": 0, "unresolved": []}
    if s["visual_review"]:
        names = [c.get("name", "") for c in outline.get("characters", []) if isinstance(c, dict)]
        cast = "；".join(f"{c.get('name')}：{c.get('note', '')}" for c in outline.get("characters", [])[:16]
                        if isinstance(c, dict) and c.get("name"))
        batch_size = 6

        async def review(todo: list[Unit], lo: float, hi: float) -> None:
            for b0 in range(0, len(todo), batch_size):
                batch = todo[b0:b0 + batch_size]
                ctx.progress(lo + (hi - lo) * b0 / len(todo),
                             f"AI 看图审查（第 {review_stats['rounds']} 轮）{b0 + 1}~{b0 + len(batch)}/{len(todo)}…")
                strips = await asyncio.gather(*(strip_jpeg(cfg, src, [u.src_in + 0.12, (u.src_in + u.src_out) / 2,
                                                                      u.src_out - GAP - 0.12]) for u in batch))
                items = []
                for u, img in zip(batch, strips):
                    if not img:
                        continue
                    claim = speaker_claim(u.text, names)
                    items.append({"id": u.id, "text": u.text, "image": img, "speaker": claim,
                                  "dialogue": _dialogue_at(segments, u.src_in, u.src_out)})
                    review_stats["speaker_checks"] += bool(claim)
                if not items:
                    continue
                results = await writer.review_frames(items, cast)
                by_id = {r.get("id"): r for r in results if isinstance(r, dict)}
                for it in items:
                    u = next(x for x in batch if x.id == it["id"])
                    r = by_id.get(u.id)
                    if not r:
                        continue
                    verdict = r.get("verdict", "ok")
                    issue = r.get("issue") or ""
                    if it["speaker"] and str(r.get("speaker_ok", "")).lower() != "yes":
                        verdict, issue = "mismatch", "speaker"
                    u.review.update({"verdict": verdict, "issue": issue if verdict == "mismatch" else "",
                                     "seen": r.get("seen", ""), "round": review_stats["rounds"]})
                    if it["speaker"]:
                        u.review["speaker"] = f"{it['speaker']}={r.get('speaker_ok', '?')}"
                    review_stats["checked"] += 1

        # The outro plays over the film's last minutes / end card by design; reviewing
        # it would "fix" the closing lines into descriptions of the credits.
        todo = [u for u in units if u.kind == "narr" and u.role != "outro"]
        try:
            for rnd in range(3):
                review_stats["rounds"] = rnd + 1
                await review(todo, 70 + rnd * 5, 74 + rnd * 5)
                bad = [u for u in todo if u.review.get("verdict") == "mismatch"]
                if rnd == 0:
                    review_stats["mismatch"] = len(bad)
                if not bad or rnd == 2:
                    break
                ctx.progress(74 + rnd * 5, f"改写 {len(bad)} 句与画面对不上的解说…")
                rewrites = await writer.rewrite_mismatches(
                    [{"id": u.id, "text": u.text, "seen": u.review.get("seen", ""), "issue": u.review.get("issue"),
                      "dialogue": _dialogue_at(segments, u.src_in, u.src_out)} for u in bad])
                changed = [u for u in bad if rewrites.get(u.id) and rewrites[u.id].strip() != u.text]
                if not changed:
                    break
                for u in changed:
                    u.review.setdefault("before", u.text)
                    u.text = rewrites[u.id].strip()
                review_stats["rewritten"] += len(changed)
                done, narr = 0, changed
                await asyncio.gather(*(synth(u) for u in changed))
                before = {u.id: u.src_in for u in units}
                report["flash_fixed"] = _assign_windows(units, s["start_sec"], cutoff, cuts)
                moved = {u.id for u in units if abs(u.src_in - before[u.id]) > 0.3} | {u.id for u in changed}
                todo = [u for u in units if u.kind == "narr" and u.role != "outro" and u.id in moved]
        except Exception as e:  # noqa: BLE001 - review is best effort; the timeline still gets built
            review_stats["error"] = str(e)[:200]
        review_stats["unresolved"] = [{"id": u.id, "text": u.text, "issue": u.review.get("issue"),
                                       "seen": u.review.get("seen")}
                                      for u in units if u.review.get("verdict") == "mismatch"]

    # 7. Build the timeline ------------------------------------------------
    ctx.progress(85, "在 AICut 里搭建时间线…")
    await sc.call("project.new", force=True)
    first = units[0]
    first_clip = await sc.call("timeline.insert", path=str(src), in_sec=first.src_in, out_sec=first.src_out)
    pinfo = await sc.call("project.info")
    fps = float(pinfo["profile"]["fps"])

    def fr(sec: float) -> int:
        return int(round(sec * fps))

    # timeline positions in frames (visual track is the master clock)
    pos = 0
    layout = []
    for u in units:
        length = max(1, fr(u.src_out) - fr(u.src_in))
        layout.append((u, pos, length))
        pos += length
    total_frames = pos
    v_track = first_clip["track"]
    visuals = [{"path": str(src), "in": fr(u.src_in), "out": fr(u.src_in) + length, "position": p}
               for (u, p, length) in layout[1:]]
    (work / "timeline-visuals.json").write_text(
        json.dumps({"first": [first.src_in, first.src_out], "visuals": visuals}, ensure_ascii=False),
        encoding="utf-8")
    if visuals:
        await sc.call("timeline.place_clips", track=v_track, clips=visuals, label="AI 解说：画面")

    # audio tracks: narration / original audio / BGM
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    audio_tracks = [t["index"] for t in state["tracks"] if t["type"] == "audio"]
    while len(audio_tracks) < 3:
        await sc.call("timeline.add_track", type="audio")
        state = await sc.call("timeline.state", blanks=False, verbose=False)
        audio_tracks = [t["index"] for t in state["tracks"] if t["type"] == "audio"]
    v_track = next(t["index"] for t in state["tracks"] if t["type"] == "video" and t["clips"])
    a_narr, a_quote, a_bgm = audio_tracks[:3]
    for idx, name in ((v_track, "画面"), (a_narr, "解说"), (a_quote, "原声"), (a_bgm, "配乐")):
        await sc.call("timeline.track", track=idx, name=name)
    await sc.call("timeline.track", track=v_track, mute=True)

    # cover the source's own subtitles; our subtitles go into that strip instead
    sub_geometry = None
    if band:
        pw, ph = int(pinfo["profile"]["width"]), int(pinfo["profile"]["height"])
        y0 = max(0.5, min(0.97, float(band[0])))
        keep_h = int(round(y0 * ph))
        await sc.call("timeline.add_filter", track=v_track, service="qtcrop", name="cropRectangle",
                      properties={"rect": f"0 0 {pw} {keep_h} 1", "color": "#ff000000", "radius": 0, "circle": 0})
        strip = 1.0 - y0
        sub_geometry = f"4%/{y0 * 100:.1f}%:92%x{strip * 100:.1f}%"
        report["hardsub_cover"] = {"from": round(y0, 3), "rect": f"0 0 {pw} {keep_h}"}

    # loudness matching (SOP: BGM 14~20 dB under the voice, quotes matched to narration)
    sample = [u for u in units if u.kind == "narr"][:5]
    lvls = [lv for lv in await asyncio.gather(*(loudness(cfg, Path(u.audio)) for u in sample)) if lv is not None]
    voice_lufs = sum(lvls) / len(lvls) if lvls else -18.0
    narr_clips = [{"path": u.audio, "in": 0, "out": max(1, fr(u.audio_dur)), "position": p}
                  for (u, p, _) in layout if u.kind == "narr"]
    await sc.call("timeline.place_clips", track=a_narr, clips=narr_clips, label="AI 解说：配音")
    quote_clips = []
    for (u, p, length) in layout:
        if u.kind == "quote":
            q = await loudness(cfg, src, u.src_in, u.src_out - u.src_in)
            gain = 0.0 if q is None else max(-6.0, min(12.0, voice_lufs - q))
            quote_clips.append({"path": str(src), "in": fr(u.src_in), "out": fr(u.src_in) + length,
                                "position": p, "gain_db": round(gain, 1)})
    if quote_clips:
        await sc.call("timeline.place_clips", track=a_quote, clips=quote_clips, label="AI 解说：原声")

    # BGM per act
    bgm_used: list[str] = []
    if s["bgm_mode"] != "none":
        act_ids = sorted({u.act for u in units})
        if s["bgm_mode"] == "files" and s["bgm_files"]:
            files = [f for f in s["bgm_files"] if Path(f).is_file()]
            picks = [{"path": files[i % len(files)], "title": Path(files[i % len(files)]).stem} for i in range(len(act_ids))] if files else []
        else:
            lib = Path(cfg.get("commentary", "bgm_library") or "")
            tracks_lib = bgm_lib.scan_library(lib) if lib.is_dir() else []
            moods = [next((a.get("bgm_mood", "") for a in acts if a["act"] == i), "") for i in act_ids]
            picks = bgm_lib.pick_for_acts(tracks_lib, moods, outline.get("genre", [])) if tracks_lib else []
        gap = float(cfg.get("commentary", "bgm_gap_db") or 17)
        quote_spans = [(p, p + length) for (u, p, length) in layout if u.kind == "quote"]
        bgm_clips = []
        for act_no, pick in zip(act_ids, picks):
            if not pick:
                continue
            path = Path(pick["path"])
            meta_b = await probe(cfg, path)
            blen = fr(meta_b["duration"])
            if blen < fr(5):
                continue
            lv = await loudness(cfg, path, 0, min(90.0, meta_b["duration"]))
            gain = max(-40.0, min(6.0, voice_lufs - gap - (lv if lv is not None else -16.0)))
            span = [(p, length) for (u, p, length) in layout if u.act == act_no]
            a0, a1 = span[0][0], span[-1][0] + span[-1][1]
            # cut points: act boundaries, quote boundaries (ducking), and file loop points
            cuts = {a0, a1}
            for qa, qb in quote_spans:
                if a0 < qa < a1:
                    cuts.add(qa)
                if a0 < qb < a1:
                    cuts.add(qb)
            k = a0 + blen
            while k < a1:
                cuts.add(k)
                k += blen
            pts = sorted(cuts)
            for x, y in zip(pts, pts[1:]):
                off = (x - a0) % blen
                ducked = any(qa <= x < qb for qa, qb in quote_spans)
                bgm_clips.append({"path": str(path), "in": off, "out": off + (y - x), "position": x,
                                  "gain_db": round(gain - (10.0 if ducked else 0.0), 1)})
            bgm_used.append(f"第{act_no}幕：{pick['title']}")
        if bgm_clips:
            await sc.call("timeline.place_clips", track=a_bgm, clips=bgm_clips, label="AI 解说：配乐")

    # fades: video + narration + BGM out at the end, BGM in quickly at the start
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    by_track = {t["index"]: t["clips"] for t in state["tracks"]}
    for idx in (v_track, a_narr, a_bgm):
        clips = by_track.get(idx) or []
        if clips:
            await sc.call("timeline.fade", uuid=clips[-1]["uuid"], out_sec=min(FADE_OUT, clips[-1]["duration"]["sec"] / 2))
    if by_track.get(a_bgm):
        await sc.call("timeline.fade", uuid=by_track[a_bgm][0]["uuid"], in_sec=0.2)

    # subtitles
    cues = []
    max_chars = float(cfg.get("asr", "max_line_chars") or 18)
    for (u, p, length) in layout:
        t0 = p / fps
        if u.kind == "narr":
            cues += segments_to_cues([{"start": t0, "end": t0 + u.audio_dur, "text": u.text}], max_chars)
        else:
            cues.append({"start": t0, "end": t0 + length / fps, "text": u.text})
    srt = work / "commentary.srt"
    srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
    imported = await sc.call("subtitles.import", path=str(srt), name="解说字幕", language="chi")
    from ..pipelines import subtitle_style
    style = subtitle_style(cfg)
    if sub_geometry:
        style.update(geometry=sub_geometry, valign="middle")
        strip_px = (1.0 - max(0.5, min(0.97, float(band[0])))) * float(pinfo["profile"]["height"])
        if strip_px < float(pinfo["profile"]["height"]) / 18 * 1.3:
            style["size"] = max(16, int(strip_px * 0.7))
    await sc.call("subtitles.burn_in", name=imported["name"], **style)

    title = (outline.get("title") or "").strip()
    if title in ("", "本片", "未知", "片名"):  # the outline prompt says "本片" when it cannot tell
        title = src.stem
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60] or src.stem
    project = work / f"{safe}-解说.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)

    # report
    narr_units = [u for u in units if u.kind == "narr"]
    report.update({
        "title": title, "duration_sec": round(total_frames / fps, 1), "narration_lines": len(narr_units),
        "quotes": len(units) - len(narr_units), "quote_notes": quote_notes, "unmatched": unmatched,
        "shifted_over_3s": sum(1 for u in narr_units if u.shift > 3 and u.role != "hook"), "review": review_stats,
        "bgm": bgm_used, "llm_calls": writer.calls, "tts_chars": sum(len(u.text) for u in narr_units),
        "elapsed_sec": round(time.time() - t_start), "units": [asdict(u) for u in units],
    })
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    mins = report["duration_sec"] / 60
    hs = report.get("hardsub") or {}
    if report.get("hardsub_cover"):
        hs_line = (f"原片自带字幕：在画面 {report['hardsub_cover']['from'] * 100:.0f}% 以下检测到，已用黑条遮住，"
                   f"解说字幕放在黑条里（“画面”轨的“裁剪：矩形”滤镜，可调整或删除）。\n")
    elif s["hardsub"] == "off":
        hs_line = "原片自带字幕：未处理（已关闭）。\n"
    else:
        hs_line = "原片自带字幕：未检测到。\n" if not hs.get("band") else ""
    unresolved = review_stats.get("unresolved") or []
    qc = report.get("quote_check") or []
    summary = (f"《{title}》解说已生成：{mins:.1f} 分钟，{len(narr_units)} 句解说、{report['quotes']} 条原声插句。\n"
               f"配乐：{'；'.join(bgm_used) if bgm_used else '无'}\n"
               + hs_line +
               f"AI 看图审查（首/中/尾三帧）：{review_stats.get('rounds', 0)} 轮，首轮 {review_stats['mismatch']} 句对不上，"
               f"共改写 {review_stats['rewritten']} 次；核对说话人 {review_stats.get('speaker_checks', 0)} 次；"
               f"最终仍对不上 {len(unresolved)} 句"
               + (f"（{'、'.join(u['id'] for u in unresolved[:8])}）" if unresolved else "") + "。\n"
               f"原声复核：{len(qc)} 条候选，{sum(1 for d in qc if d.get('verdict') == 'ok')} 条通过，"
               f"{sum(1 for d in qc if d.get('extended'))} 条延长到说完。\n"
               f"镜头切点 {report.get('shot_cuts', 0)} 个，为防闪帧微调了 {report.get('flash_fixed', 0)} 段画面。\n"
               f"落后画面 3 秒以上的句子：重新对齐 {report['shift_repair']['repaired']} 句、删掉 "
               f"{report['shift_repair']['dropped']} 句，剩余 {report['shifted_over_3s']} 句。\n"
               f"未能对齐原片台词而删掉的句子：{len(unmatched)}。\n"
               f"工程已保存：{project}\n"
               f"中间文件（转写、场景、大纲、报告）：{work}\n"
               f"用时 {report['elapsed_sec'] // 60} 分 {report['elapsed_sec'] % 60} 秒，大模型调用 {writer.calls} 次，配音 {report['tts_chars']} 字。\n"
               f"时间线上可以直接修改；满意后用 AI > 快速导出 MP4。")
    return {"summary": summary, "project": str(project), "work_dir": str(work),
            "duration_sec": report["duration_sec"], "narration_lines": len(narr_units), "quotes": report["quotes"]}
