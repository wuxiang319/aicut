"""主题解说: a film commentary that makes a point.

The story-retelling commentary (pipeline.py) follows the film from beginning to end and tells it event by event. This one
first decides what the commentary is about (a theme: one sentence, the event it turns on, the event it opens with, the
main line and what may go, where the closing words land), then builds the narration around it: a cold open, the story
told on the main line with the comment of a narrator who has a view, and closing words in the first person. The film's
time line is not kept: the cold open comes from the middle of the film.

Nothing of pipeline.py is changed or called except small helpers (cache, transcript, speed); the transcript, the shots,
the event chain and the description of the silent stretches are shared through the same cache files in
'<film>.aicut解说', so a film that was done in the other mode is not transcribed again. Everything this mode makes goes
to the sub-folder 'theme' and to '<film>-主题解说.mp4'.

Stages: source -> [themes] -> structure -> lines (-> script) -> voice -> picture windows -> picture review -> read-back
-> picture copies (HDR, bars, full screen) -> timeline -> music, subtitles -> export.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..ai import tts
from ..ai.audio import wav_duration
from ..ai.voiceconv import VoiceConverter
from ..client import ShotcutClient
from .. import usage as usage_lib
from ..config import Config
from ..subtitles import segments_to_cues, to_srt
from ..tasks import TaskContext
from . import bgm as bgm_lib
from . import hardsub as hardsub_lib
from . import mix as mix_lib
from . import origaudio as origaudio_lib
from . import sdrproxy
from . import story as story_lib
from . import themeplan as TP
from . import themequotes as TQ
from . import playscene as PS
from . import subocr as subocr_lib
from . import review_guard
from . import tuning
from .timing import Stages
from . import video as video_lib
from . import visuals as VL
from .checks import PAD_OUT as QUOTE_PAD_OUT, keeps_names, narration_asr, verify_quotes
from .media import frame_jpeg, loudness, peak_db, probe, shot_cuts, strip_jpeg
from .pipeline import FADE_OUT, GAP, OUTRO_RATE_DELTA, _cached, _cps, _dialogue_at, _hash, _source_key, _transcript
from . import posters as posters_lib
from . import proofread as proofread_lib
from . import castphotos as castphotos_lib
from . import faces as faces_lib
from . import names as names_lib
from . import softsubs as softsubs_lib
from .scenes import build_scenes, build_tokens, hms, scene_text
from .themewriter import ThemeWriter

DEFAULT_MINUTES = 20
LINE_SECONDS = 4.0        # footage per line, for the most lines a stretch of the film can carry
MAX_AXIOMS = 3            # "不是……而是……" sentences in a whole commentary
WORK_SUB = "theme"
MAX_LINE_CHARS = 40       # longer lines are written shorter
MIN_LINE_CHARS = 4
END_LINE = "本片完，感谢观赏。"   # the last line of every theme commentary


@dataclass
class Line:
    id: str
    text: str
    type: str = "fact"            # fact | view | quote | bridge | essay
    beat: str = ""
    act: int = 1
    kind: str = "narr"            # revoice.py reads this
    role: str = ""                # "" | hook (the cold open) | outro (the closing words)
    events: list[str] = field(default_factory=list)
    at: float = 0.0               # where in the film the picture starts
    src_in: float = 0.0           # first piece of the picture; src_out - src_in = the slot of the line
    src_out: float = 0.0
    pieces: list[list[float]] = field(default_factory=list)   # [[source start, seconds], ...]
    audio: str = ""
    audio_dur: float = 0.0
    review: dict[str, Any] = field(default_factory=dict)
    asr: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    shift: float = 0.0
    orig: dict[str, Any] = field(default_factory=dict)   # {start, end, conf, heard, gain_db}: plays the film's own sound


def _overview_on(cfg: Config, param: Any = None) -> bool:
    """A section that tells the whole film right after the cold open. The parameter of the run wins; None = the setting."""
    if param is not None:
        return bool(param)
    try:
        return bool(cfg.get("commentary", "theme_overview"))
    except (KeyError, StopIteration):
        return True


def _settings(p: dict[str, Any], cfg: Config) -> dict[str, Any]:
    humor = p.get("humor") or "light"
    return {
        "source": p.get("source", ""),
        "kind": "film",
        # the voice style: revoice_commentary reads it from report.json to voice a changed line the way the others were
        "style": p.get("tts_style") or "",
        "title": p.get("title", ""),
        "target_sec": max(180.0, float(p.get("target_minutes") or DEFAULT_MINUTES) * 60),
        "start_sec": float(p.get("start_sec") or 0),
        "cutoff_sec": float(p.get("cutoff_sec") or 0),
        "language": p.get("language") or "auto",
        "engine": p.get("engine") or cfg.get("tts", "engine"),
        "voice": p.get("voice") or "",
        "tts_style": p.get("tts_style") or "",
        "rate": float(p.get("rate") if p.get("rate") is not None else (cfg.get("commentary", "rate") or 22)),
        "bgm_mode": (p.get("bgm") or {}).get("mode", "auto"),
        "bgm_files": (p.get("bgm") or {}).get("files", []),
        "bgm_library": str((p.get("bgm") or {}).get("library") or "").strip().strip('"'),   # folder chosen for this film
        "humor": humor if humor in ("none", "light", "more") else "light",
        "quotes": bool(p.get("quotes", True)),
        "orig_quotes": bool(p.get("orig_quotes", True)),   # quote lines play the film's own sound where it is found
        "orig_max": int(p.get("orig_max") or 0),
        **PS.settings(p, cfg),   # play-through scenes (playscene.py): None = automatic, 0 = off, n = at most n
        "hook_note": p.get("hook_note", ""),
        "ending_note": p.get("ending_note", ""),
        "extra": p.get("extra", ""),
        "theme_hint": p.get("theme_hint", ""),
        "themes_only": bool(p.get("themes_only", False)),
        "theme_index": int(p.get("theme_index") or 0),
        "theme_text": str(p.get("theme_text") or ""),
        "script_only": bool(p.get("script_only", False)),
        "script_text": str(p.get("script_text") or ""),
        "story_text": str(p.get("story_text") or ""),
        "fill": bool(p.get("fill", True)),
        "fast_cut": bool(p.get("fast_cut", True)),
        "visual_review": bool(p.get("visual_review", cfg.get("commentary", "visual_review"))),
        "visual_gaps": bool(p.get("visual_gaps", True)),
        "video_model": video_lib.enabled(cfg, p.get("video_model")),   # commentary/video.py; off = stills only, as before
        "overview": _overview_on(cfg, p.get("overview")),   # the whole film told once before the angle is taken
        "subtitle_ocr": subocr_lib.enabled(cfg, p.get("subtitle_ocr")),   # commentary/subocr.py; off = the transcript alone
        "tts_concurrency": tuning.number(cfg, "tts_concurrency", 4),
        "check_concurrency": tuning.number(cfg, "check_concurrency", 4),
        "review_rounds": tuning.number(cfg, "review_rounds", 3, 1, 3),
        "hardsub": p.get("hardsub") or cfg.get("commentary", "hardsub") or "auto",
        "asr_check": bool(p.get("asr_check", cfg.get("commentary", "asr_check"))),
        "markers": bool(p.get("markers", True)),
        # the finished lines read once more against the whole film (commentary/proofread.py); wrong lines are rewritten
        "proofread": proofread_lib.enabled(cfg, p.get("proofread")),
        "soft_subs": softsubs_lib.enabled(cfg, p.get("soft_subs")),   # the film's own text subtitles as the transcript
        # 人脸识别认人 (faces.py) and the IMDb cast portraits (castphotos.py), as in the other mode (same cache files)
        "face_id": faces_lib.enabled(cfg, p.get("face_id")),
        "cast_photos": castphotos_lib.enabled(cfg, p.get("cast_photos")),
        "imdb_id": str(p.get("imdb_id") or "").strip(),
        "force": bool(p.get("force", False)),
        "export": bool(p.get("export", True)),
    }


def output_video(src: Path) -> Path:
    return src.parent / f"{src.stem}-主题解说.mp4"


# ======================================================================================================== source

@dataclass
class Prep:
    tr: dict[str, Any]
    segments: list[dict[str, Any]]
    speech: list[dict[str, Any]]     # the dialogue as the play-scene planner sees it (segments + OCR'd subtitles)
    scenes: list[Any]
    cuts: list[float]
    cutoff: float
    band: list[float] | None
    visuals: list[dict[str, Any]]
    vis_by: dict[str, list[dict[str, Any]]]
    ledger: list[dict[str, Any]]
    key: dict[str, Any]
    storyline: str = ""         # the whole-film storyline as text (storyline.py); "" = none (the user gave the story, or it is off)
    storyline_brief: str = ""   # the same without the long synopsis, for the prompts of every beat


async def _prepare(ctx: TaskContext, cfg: Config, s: dict[str, Any], src: Path, meta: dict[str, Any], work: Path,
                   writer: ThemeWriter, report: dict[str, Any]) -> Prep:
    """Transcript, shots, where the story ends, burned-in subtitles, the silent stretches and the event chain - the same
    work (and the same cache files) as the other mode."""
    key = _source_key(src)
    seer = video_lib.Seer(cfg, writer, src) if s.get("video_model") else None

    async def detect_cuts() -> list[float] | None:
        try:
            return await shot_cuts(cfg, src)
        except RuntimeError as e:
            report["shot_cuts_error"] = str(e)[:200]
            return None

    async def scan_faces() -> dict[str, Any] | None:
        try:
            return await faces_lib.scan(cfg, src, work)
        except Exception as e:  # noqa: BLE001 - no face tags, as before
            report["faces"] = {"error": str(e)[:200]}
            return None

    async def no_faces() -> None:
        return None

    want_faces = s.get("face_id") and s["visual_gaps"] and not s["story_text"].strip()
    tr, cuts_raw, face_data = await asyncio.gather(
        _transcript(ctx, cfg, src, work, s["language"], 1, 30, s["soft_subs"]),
        _cached(work / "shots.json", key, detect_cuts),
        # the same cache file and key as the story-retelling mode: a film read by one mode is not scanned again by the other
        _cached(work / "faces.json", {**key, "v": 1, "step": faces_lib.STEP}, scan_faces) if want_faces else no_faces())
    cuts = sorted(cuts_raw or [])
    faces = faces_lib.Faces(face_data) if face_data and face_data.get("clusters") else None
    if tr.get("soft_subs"):
        report["transcript"] = tr["soft_subs"]
    segments = [x for x in tr["segments"] if x["end"] > s["start_sec"]]
    if not segments:
        raise RuntimeError("没有识别到台词")
    last_speech = float(segments[-1]["end"])
    if s["cutoff_sec"]:
        cutoff = s["cutoff_sec"]
    else:
        from . import ending as ending_lib

        async def find_end() -> dict[str, Any]:
            return await ending_lib.story_end(cfg, writer, src, last_speech, meta["duration"], cuts)
        ctx.progress(30, "检查最后一句台词之后还有没有剧情，找出片尾字幕从哪里开始…")
        try:
            end_info = await _cached(work / "ending.json", {**key, "v": 4, "last": round(last_speech, 1)}, find_end)
        except Exception as e:  # noqa: BLE001 - the last spoken line
            end_info = {"cutoff": min(meta["duration"], last_speech + 2.0), "tail": 0.0, "error": str(e)[:200]}
        cutoff = float(end_info["cutoff"])
        report["story_end"] = end_info
    segments = [x for x in segments if x["start"] < cutoff]
    tokens = build_tokens(segments)
    scenes = build_scenes(segments, tokens, cutoff=cutoff, cuts=cuts or None)
    report["shot_cuts"] = len(cuts)
    if len(scenes) < 4:
        raise RuntimeError(f"台词太少（{len(scenes)} 个场景），不适合做解说")

    band = None
    if s["hardsub"] != "off":
        async def detect_band() -> dict[str, Any]:
            return await hardsub_lib.detect(cfg, src, segments, meta["width"], meta["height"], s["start_sec"], cutoff)
        ctx.progress(30, "检查原片画面里有没有自带字幕…")
        report["hardsub"] = await _cached(work / "hardsub.json", {**key, "v": 1}, detect_band)
        band = report["hardsub"].get("band")
    subs: list[dict[str, Any]] = []
    speech: list[dict[str, Any]] = segments
    if s.get("subtitle_ocr") and tr.get("soft_subs"):   # the dialogue is already the film's own subtitle track
        report["subtitle_ocr"] = {"skipped": "台词已取自原片自带的文字字幕轨"}
    elif s.get("subtitle_ocr"):  # the hard subtitles read as text (subocr.py); same cache file as the other mode
        if band:
            try:
                ocr = await subocr_lib.run(cfg, writer, src, band, s["start_sec"], cutoff, work, key,
                                           lambda m: ctx.progress(30.2, m), segments)
            except Exception as e:  # noqa: BLE001 - the transcript alone
                ocr = None
                report["subtitle_ocr"] = {"error": str(e)[:200]}
            if ocr:
                subs, speech = ocr["subs"], ocr["marks"]
                report["subtitle_ocr"] = ocr["stats"]
        else:
            report["subtitle_ocr"] = {"skipped": "没有检测到原片自带字幕"}

    visuals: list[dict[str, Any]] = []
    if s["visual_gaps"]:
        gaps = VL.find_gaps(speech, s["start_sec"], cutoff, [])
        if cuts:
            bursts = VL.find_action_bursts(cuts, speech, s["start_sec"], cutoff, existing_gaps=gaps)
            if bursts:
                gaps = sorted(gaps + bursts, key=lambda g: g[0])
        gaps = VL.add_climax_gaps(gaps, speech, s["start_sec"], cutoff, [])
        climax = VL.climax_from(s["start_sec"], cutoff)
        # the same key as the other mode (pipeline.py) for the same film and settings, so the descriptions are shared
        vkey = {**key, "v": 9, "gaps": [list(g) for g in gaps], **({"video": 1} if seer else {}),
                **({"ocr": 1} if subs else {}),
                **({"faces": _hash(len(faces.clusters), json.dumps(faces.named, sort_keys=True, ensure_ascii=False))}
                   if faces is not None else {})}
        partial_path = work / "visual_gaps_partial.json"
        vstats: dict[str, Any] = {}

        async def look() -> list[dict[str, Any]] | None:
            def prog(done: float, n: int) -> None:
                ctx.progress(30.5, f"看没有台词的 {n} 段画面（只靠画面交代的剧情）… {done * 100:.0f}%")
            known: list[dict[str, Any]] = []
            try:
                saved = json.loads(partial_path.read_text(encoding="utf-8"))
                if saved.get("_key") == vkey:
                    known = saved["value"]
            except (OSError, ValueError, KeyError):
                pass
            got = await VL.describe(cfg, ThemeWriter(cfg), src, gaps, "", prog, cuts=cuts, known=known, stats=vstats,
                                    segments=speech, seer=seer, climax_from=climax, faces=faces)
            if vstats.get("failed"):
                partial_path.write_text(json.dumps({"_key": vkey, "value": got}, ensure_ascii=False), encoding="utf-8")
                return None
            partial_path.unlink(missing_ok=True)
            return got or None
        if gaps:
            ctx.progress(30.5, f"看没有台词的 {len(gaps)} 段画面…")
            try:
                visuals = await _cached(work / "visual_gaps.json", vkey, look) or []
            except Exception as e:  # noqa: BLE001 - dialogue only
                report["visual_gaps_error"] = str(e)[:200]
            failed = int(vstats.get("failed") or 0)
            if failed:
                total = int(vstats.get("windows") or 0)
                visuals = vstats.get("items") or visuals
                if failed > max(3, 0.03 * total):
                    raise RuntimeError(f"没有台词的画面有 {failed}/{total} 段没能看完（多半是网络或大模型接口中断）。"
                                       "已保存进度，网络恢复后重新运行会从断点继续。")
                report["visual_gaps_warning"] = f"{failed}/{total} 段画面没有看成功"
    vis_by = VL.for_scenes([*visuals, *subs], scenes) if (visuals or subs) else {}
    (work / "scenes.txt").write_text(scene_text(scenes, segments, visuals=vis_by), encoding="utf-8")

    ledger: list[dict[str, Any]] = []
    story_full = story_brief = ""
    if s["story_text"].strip():
        ledger = story_lib.from_text(s["story_text"], scenes)
    else:
        scenes_blob = scene_text(scenes, segments, visuals=vis_by)
        # the same storyline and event chain as the story-retelling mode (same cache files, same keys)
        from . import storyline as storyline_lib
        storyline = (await storyline_lib.ensure(writer, work, key, scenes_blob, "", _cached, _hash, report,
                                                lambda msg: ctx.progress(30.8, msg))
                     if s.get("storyline", True) else {})
        storyline_text = storyline_lib.to_text(storyline)
        story_full, story_brief = storyline_text, storyline_lib.to_text(storyline, full=False)
        if visuals:
            # names for the people of the picture descriptions, now that the film's people and their looks are known (the
            # face clusters, the IMDb portraits, one text pass for the labels left: pipeline._name_people); the event chain
            # below reads the descriptions with the names
            from .pipeline import _name_people

            stages_note = await _name_people(
                ctx, cfg, s, src, writer, work, key, visuals, storyline, storyline_lib.cast_text(storyline),
                names_lib.cast_names(storyline.get("characters") or []), speech, faces, None, {}, None)
            report["names"] = stages_note
            vis_by = VL.for_scenes([*visuals, *subs], scenes) if (visuals or subs) else {}
            scenes_blob = scene_text(scenes, segments, visuals=vis_by)
            (work / "scenes.txt").write_text(scenes_blob, encoding="utf-8")

        async def make_ledger() -> list[dict[str, Any]] | None:
            def p1(done: float, n: int) -> None:
                ctx.progress(31 + 1.2 * done, f"整理剧情事件链：通读 {n} 段场景…")

            def p2(done: float, n: int) -> None:
                ctx.progress(32.2 + 0.6 * done, f"事件链里有 {n} 处衔接不上，回原片逐镜头看中间发生了什么…")
            evs = await story_lib.extract(writer, scenes, segments, vis_by, storyline_lib.cast_text(storyline), p1,
                                          until=cutoff, storyline=storyline_text)
            if evs and cuts is not None:
                report.setdefault("story", {})["bridged"] = await story_lib.bridge_gaps(cfg, writer, src, evs, cuts, p2,
                                                                                         seer=seer)
            if evs and storyline:
                report.setdefault("story", {})["storyline_points"] = storyline_lib.merge_key_points(evs, storyline)
            return (story_lib.finalize(evs, scenes, visuals, climax_from=VL.climax_from(s["start_sec"], cutoff))
                    if evs else None)
        ctx.progress(31, "整理剧情事件链…")
        ledger = await _cached(work / "story.json", {**key, "v": 4, "scenes": _hash(scenes_blob),
                                                     "storyline": _hash(storyline_text),
                                                     **({"video": 1} if seer else {})}, make_ledger) or []
    if not ledger:
        raise RuntimeError("没能整理出剧情事件链")
    for v in visuals:   # a face code left (the user's own story: no storyline, so the faces were not named) reads as its label
        v["text"] = names_lib.strip_marks(v.get("text", ""))
    (work / "story.txt").write_text(story_lib.to_text(ledger), encoding="utf-8")
    report["story"] = {**report.get("story", {}), "events": len(ledger),
                       "must_tell": sum(1 for e in ledger if e["importance"] >= 3)}
    if seer is not None:
        report["video_model"] = seer.report()
    return Prep(tr, segments, speech, scenes, cuts, cutoff, band, visuals, vis_by, ledger, key, story_full, story_brief)


def _event_rows(ledger: list[dict[str, Any]], cutoff: float) -> list[dict[str, Any]]:
    """The events as the writer reads them. `span` is the stretch of the film the event owns (up to the next event; the last
    one up to where the story ends): the picture of the lines that tell it comes from there, which limits how many lines it
    can have."""
    rows = []
    for k, e in enumerate(ledger):
        nxt = ledger[k + 1]["start"] if k + 1 < len(ledger) else cutoff
        rows.append({"id": e["id"], "time": hms(e["start"]), "end_time": hms(e["end"]), "start": e["start"],
                     "end": e["end"], "event": e["text"], "importance": e["importance"],
                     "span": max(2.0, round(nxt - e["start"], 1))})
    return rows


def _cast_text(characters: list[dict[str, Any]]) -> str:
    return "；".join(f"{c.get('name')}（{c.get('orig', '')}）{c.get('note', '')}" for c in characters[:30]
                   if isinstance(c, dict) and c.get("name"))


# ======================================================================================================== themes

def _ensure_refs(theme: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A theme always has a core-reveal event and a cold-open event: when the model named none (or a wrong one), the last
    must-tell event of the main line before the closing stretch is the reveal, and the first must-tell event of the
    second half the cold open."""
    if not rows:
        return theme
    n = len(rows)
    keep = [r for r in rows if r["id"] in set(theme.get("keep") or [])] or rows
    if not (theme.get("reveal") or {}).get("event"):
        pool = [r for k, r in enumerate(rows) if r in keep and r["importance"] >= 3 and k < 0.9 * n]
        pick = (pool or keep)[-1 if pool else len(keep) // 2]
        theme["reveal"] = {"event": pick["id"], "why": (theme.get("reveal") or {}).get("why", "")}
    if not (theme.get("cold_open") or {}).get("event"):
        pool = [r for k, r in enumerate(rows) if r["importance"] >= 3 and 0.35 * n <= k < 0.85 * n]
        pick = pool[0] if pool else rows[n // 2]
        theme["cold_open"] = {"event": pick["id"], "why": (theme.get("cold_open") or {}).get("why", "")}
    if theme["reveal"]["event"] not in theme.get("keep", []):
        theme["keep"] = sorted(set(theme.get("keep") or []) | {theme["reveal"]["event"]})
    return theme


def _set_eras(rows: list[dict[str, Any]], eras: dict[str, list[str]] | None) -> dict[str, str]:
    """Marks every event row with its time line (present / past / imagined)."""
    emap = TP.era_map(eras, [r["id"] for r in rows])
    for r in rows:
        r["era"] = emap[r["id"]]
    return emap


async def _eras(ctx: TaskContext, prep: Prep, rows: list[dict[str, Any]], writer: ThemeWriter, tdir: Path,
                report: dict[str, Any]) -> dict[str, list[str]]:
    """The events that are not the film's 'now': what is past (a flashback, a backstory) and what is only told (a story a
    character tells, a dream). A film that is (almost) all present has one time line and nothing is marked. The tags are a
    judgement of the model and are put into the theme text, where they can be corrected."""
    ids = {r["id"] for r in rows}

    async def make() -> dict[str, list[str]]:
        ctx.progress(32.9, "判断事件分属哪条时间线（现在 / 过去 / 想象）…")
        got = await writer.tag_eras(rows)
        return {k: [i for i in v if i in ids] for k, v in got.items()}
    try:
        got = await _cached(tdir / "eras.json", {**prep.key, "v": 1, "events": _hash(story_lib.to_text(prep.ledger))}, make)
    except Exception as e:  # noqa: BLE001 - one time line, as before
        report["eras_error"] = str(e)[:200]
        got = None
    eras = got or {TP.PAST: [], TP.IMAGINED: []}
    if not TP.mixed_eras(TP.era_map(eras, [r["id"] for r in rows])):
        eras = {TP.PAST: [], TP.IMAGINED: []}
    report["eras"] = {k: len(v) for k, v in eras.items()}
    return eras


async def _themes(ctx: TaskContext, s: dict[str, Any], prep: Prep, rows: list[dict[str, Any]], writer: ThemeWriter,
                  tdir: Path, file_name: str = "", eras: dict[str, list[str]] | None = None) -> dict[str, Any]:
    scenes_blob = scene_text(prep.scenes, prep.segments, visuals=prep.vis_by)
    eras = eras or {TP.PAST: [], TP.IMAGINED: []}
    has_eras = bool(eras.get(TP.PAST) or eras.get(TP.IMAGINED))

    async def make() -> dict[str, Any] | None:
        ctx.progress(33, "大模型通读全片，提出几个解说主题…")
        data = await writer.propose_themes(scenes_blob, rows, "", 3, s["theme_hint"], file_name, storyline=prep.storyline)
        ids = {r["id"] for r in rows}
        themes = [_ensure_refs(TP.clean_theme(t, ids), rows)
                  for t in data.get("themes") or [] if isinstance(t, dict) and t.get("thesis")]
        for t in themes:  # the time lines belong to the theme text, where the user can correct them
            t["eras"] = {k: list(v) for k, v in eras.items()}
            if not has_eras:
                t["structure"] = "film"
        if not themes:
            return None
        return {"title": str(data.get("title") or "").strip(), "logline": str(data.get("logline") or "").strip(),
                "genre": data.get("genre") or [], "characters": [c for c in data.get("characters") or [] if isinstance(c, dict)],
                "themes": themes, "recommend": int(data.get("recommend") or 1) if str(data.get("recommend") or 1).isdigit() else 1}
    payload = await _cached(tdir / "themes.json", {**prep.key, "v": 3, "events": _hash(story_lib.to_text(prep.ledger)),
                                                   "hint": s["theme_hint"], "eras": TP.format_eras(eras),
                                                   **({"storyline": _hash(prep.storyline)} if prep.storyline else {})}, make)
    if not payload:
        raise RuntimeError("没能提出解说主题")
    return payload


# ======================================================================================================== lines

def _material(prep: Prep, evs: list[dict[str, Any]], limit: int = 15000) -> str:
    """The dialogue and the silent-stretch descriptions around the events of a beat (what the lines' 'at' times come from)."""
    def ids_for(pad_before: float, span: float | None) -> set[str]:
        out: set[str] = set()
        for e in evs:
            lo = e["start"] - pad_before
            hi = e["end"] + 2 if span is None else e["start"] + span
            out.update(sc.id for sc in prep.scenes if sc.end >= lo and sc.start <= hi)
        return out
    ids = ids_for(8, None)
    text = scene_text(prep.scenes, prep.segments, ids, visuals=prep.vis_by)
    if len(text) > limit:
        text = scene_text(prep.scenes, prep.segments, ids_for(5, 45), visuals=prep.vis_by)
    return text[:limit * 2]


OVERVIEW_EVENTS = 25      # the moments of the film the overview is told from
BODY_ROLES = ("cold_open", "essay", "overview")   # beats whose size is not set by the footage of their events


def _overview_events(rows: list[dict[str, Any]], reveal: str | None, limit: int = OVERVIEW_EVENTS) -> list[str]:
    """The must-tell moments of the whole film, in the film's order, without the core reveal (the overview only hints at it:
    the beat that turns on it tells it). More than `limit` are thinned out evenly."""
    pool = [r for r in rows if r["importance"] >= 3 and r["id"] != reveal] or [r for r in rows if r["id"] != reveal]
    if len(pool) > limit:
        pool = [pool[int(k * len(pool) / limit)] for k in range(limit)]
    return [r["id"] for r in pool]


def _fix_beats(beats: list[dict[str, Any]], rows: list[dict[str, Any]], theme: dict[str, Any], total_lines: int,
               overview: bool = False) -> list[dict[str, Any]]:
    by_id = {r["id"]: r for r in rows}
    start = {r["id"]: r["start"] for r in rows}
    for b in beats:
        b["events"] = sorted({e for e in b["events"] if e in by_id}, key=lambda e: start[e])
    cold = [b for b in beats if b["role"] == "cold_open"]
    essay = [b for b in beats if b["role"] == "essay"]
    story = [b for b in beats if b["role"] not in ("cold_open", "essay") and not (overview and b["role"] == "overview")]
    if not cold:
        ev = (theme.get("cold_open") or {}).get("event")
        cold = [{"id": "B0", "role": "cold_open", "title": "冷开场", "events": [ev] if ev in by_id else [],
                 "lines": 5, "purpose": "用全片最抓人的一拍开口", "mood": "悬疑"}]
    cold = cold[:1]
    if not essay:
        essay = [{"id": "BZ", "role": "essay", "title": "终章", "events": [], "lines": 6,
                  "purpose": "落到每个人都有的生活经验", "mood": "温情"}]
    essay = essay[:1]
    # a beat with nothing to tell is dropped; the others keep the order of the film
    story = [b for b in story if b["events"]]
    story.sort(key=lambda b: start[b["events"][0]])
    # the events of the main line that no beat took are given to the beat they fall into
    told = {e for b in story for e in b["events"]}
    for e in theme.get("keep") or []:
        if e in told or e not in by_id or not story:
            continue
        host = max((b for b in story if start[b["events"][0]] <= start[e]), key=lambda b: start[b["events"][0]],
                   default=story[0])
        host["events"] = sorted(host["events"] + [e], key=lambda x: start[x])
        told.add(e)
    # a beat tells one time line (the present, what is past, what is only told): a beat that runs across two is cut at the
    # change, then the beats are put in the order of the theme's structure (film order / the past first / present-past-present)
    era_of = {r["id"]: r.get("era", TP.PRESENT) for r in rows}
    reveal = (theme.get("reveal") or {}).get("event")
    parts: list[dict[str, Any]] = []
    for b in story:
        runs = TP.split_by_era(b["events"], era_of)
        if len(runs) <= 1:
            b["era"] = runs[0][0] if runs else TP.PRESENT
            parts.append(b)
            continue
        for k, (era, evs) in enumerate(runs):
            nb = dict(b, id=f"{b['id']}{chr(ord('a') + k)}", events=evs, era=era,
                      lines=max(2, round(int(b["lines"]) * len(evs) / max(1, len(b["events"])))))
            if b["role"] == "turn" and reveal not in evs:
                nb["role"] = "story"
            parts.append(nb)
    story = TP.order_beats(parts, theme.get("structure", "film"), lambda e: start.get(e, 0.0))
    for b in cold:
        b["era"] = era_of.get((b["events"] or [""])[0], TP.PRESENT)
    for b in essay:
        b["era"] = TP.PRESENT
    # the overview comes right after the cold open: the whole film told once, in its true order, before the angle is taken
    ov: list[dict[str, Any]] = []
    if overview:
        ov = [{"id": "BO", "role": "overview", "title": "整体介绍", "events": _overview_events(rows, reveal),
               "lines": min(12, max(6, round(total_lines * 0.12))), "purpose": "先讲清这部片讲了什么，后面的角度才跟得上",
               "mood": "克制", "era": TP.PRESENT}]
    out = cold + ov + story + essay
    # the lines add up to about the budget
    have = sum(int(b["lines"]) for b in out)
    fixed = 11 + (int(ov[0]["lines"]) if ov else 0)
    if have and abs(have - total_lines) > 0.25 * total_lines:
        for b in out:
            if b["role"] not in BODY_ROLES:
                b["lines"] = max(3, round(int(b["lines"]) * (total_lines - fixed) / max(1, have - fixed)))
    # a beat has only as many lines as its footage carries (about 4 s of picture per line, never the same picture twice)
    for b in out:
        if b["role"] in BODY_ROLES:
            continue
        seconds = sum(by_id[e]["span"] for e in b["events"])
        b["cap"] = max(3, int(seconds / LINE_SECONDS))
        b["lines"] = min(int(b["lines"]), b["cap"])
    ids = set()
    for k, b in enumerate(out, 1):  # unique ids
        if not b["id"] or b["id"] in ids:
            b["id"] = f"B{k}"
        ids.add(b["id"])
    return out


def _parse_at(v: Any) -> float | None:
    return story_lib.parse_clock(v) if v not in (None, "") else None


async def _write_lines(ctx: TaskContext, cfg: Config, s: dict[str, Any], prep: Prep, rows: list[dict[str, Any]],
                       payload: dict[str, Any], theme: dict[str, Any], writer: ThemeWriter, report: dict[str, Any],
                       play: list[dict[str, Any]] | None = None
                       ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """-> (beats, lines). The lines are plain dicts: id, text, type, beat, events, at, role.
    play: scenes the film plays by itself (playscene.py); their events are not narrated."""
    by_id = {r["id"]: r for r in rows}
    cps = _cps(s["rate"])
    play = list(play or [])
    budget_chars = max(0.4 * s["target_sec"], s["target_sec"] - PS.seconds_of(play)) * cps * 0.9
    total_lines = max(24, round(budget_chars / 20))
    cast = _cast_text(payload.get("characters") or [])
    ctx.progress(36, "按主题搭结构：冷开场、主线、核心揭示、终章…")
    overview_on = bool(s.get("overview"))
    beats = await writer.plan_beats(theme, rows, cast, total_lines, s["target_sec"] / 60, s["hook_note"], s["extra"],
                                    storyline=prep.storyline_brief, overview=overview_on)
    beats = _fix_beats(beats, rows, theme, total_lines, overview=overview_on)
    hosts = _play_hosts(play, beats, rows)   # {scene id: the beat it belongs to}; the events of a scene leave the beats
    report["play_hosts"] = hosts
    has_overview = any(b["role"] == "overview" for b in beats)
    report["beats"] = [{**{k: b[k] for k in ("id", "role", "title", "lines", "events")}, "era": b.get("era", TP.PRESENT)}
                       for b in beats]

    lines: list[dict[str, Any]] = []
    prev_tail: list[str] = []
    cold_texts: list[str] = []
    cold_events: set[str] = set()
    prev_era: str | None = None
    reveal = (theme.get("reveal") or {}).get("event")
    last_events = rows[-3:]
    for i, beat in enumerate(beats):
        ctx.progress(38 + 12 * i / len(beats), f"撰写第 {beat['id']} 段《{beat.get('title', '')}》约 {beat['lines']} 句…")
        role = beat["role"]
        if role == "essay":
            evs = ([by_id[reveal]] if reveal in by_id else []) + last_events
        else:
            evs = [by_id[e] for e in beat["events"] if e in by_id]
        if not evs:
            continue
        evs = sorted({e["id"]: e for e in evs}.values(), key=lambda e: e["start"])
        around: list[dict[str, Any]] = []
        idx = {r["id"]: k for k, r in enumerate(rows)}
        taken = {e["id"] for e in evs}
        if role not in ("essay", "overview"):
            for e in (evs[0], evs[-1]):
                for j in (idx[e["id"]] - 1, idx[e["id"]] + 1):
                    if 0 <= j < len(rows) and rows[j]["id"] not in taken:
                        around.append(rows[j])
                        taken.add(rows[j]["id"])
        material = _material(prep, evs) if role != "overview" else ""
        if role == "overview":  # told from the whole film: the pictures come from anywhere in it
            material = "全片的重要时刻（at 从这些时间里选）：\n" + "\n".join(f"{e['time']} {e['event']}" for e in evs)
        if role == "essay":  # the closing words may use a picture from anywhere in the film
            material += "\n\n全片的重要时刻（at 也可以选这些时间）：\n" + "\n".join(
                f"{r['time']} {r['event']}" for r in rows if r["importance"] >= 3)
        era = beat.get("era", TP.PRESENT)
        first_story = role not in ("cold_open", "essay") and not any(b.get("role") not in ("cold_open",) for b in beats[:i])
        # the first beat after the overview leads from the summary into the angle
        after_overview = bool(i and beats[i - 1].get("role") == "overview" and role not in BODY_ROLES)
        # the narrator says it when the story moves to another time line (back to the present, back in time, into a told story)
        transition = "" if first_story or role in BODY_ROLES else TP.era_transition(prev_era, era)
        got = await writer.write_beat(theme, beat, evs, around, material, cast, prev_tail, s["humor"], s["quotes"],
                                      first_story=first_story,
                                      extra=s["extra"], ending_note=s["ending_note"], hook_note=s["hook_note"],
                                      already=cold_texts if cold_events & {e["id"] for e in evs} else None,
                                      era=era, transition=transition,
                                      storyline=prep.storyline if role == "overview" else prep.storyline_brief,
                                      overview_done=has_overview, after_overview=after_overview,
                                      play_note=PS.note_for([p for p in play if hosts.get(p["id"]) == beat["id"]]))
        if role not in BODY_ROLES:
            prev_era = era
        lo = max(s["start_sec"], min(e["start"] for e in evs) - 40)
        hi = min(prep.cutoff - 1, max(e["end"] for e in evs) + 40)
        mine: list[dict[str, Any]] = []
        for k, ln in enumerate(got):
            text = " ".join(str(ln["text"]).split())
            typ = str(ln.get("type") or "fact").strip().lower()
            if typ not in ("fact", "view", "quote", "bridge", "essay"):
                typ = "fact"
            if role == "essay":
                typ = "essay"
            elif role == "overview":   # the summary only tells: no comment, no quoted line
                typ = typ if typ in ("fact", "bridge") else "fact"
            elif typ == "essay":
                typ = "view"
            at = _parse_at(ln.get("at"))
            if role in ("essay", "overview"):
                ok = at is not None and prep.segments[0]["start"] - 1 <= at <= prep.cutoff - 1
            else:
                ok = at is not None and lo <= at <= hi
            if not ok:  # the model did not copy a time from the material: the event this line is about, in order
                pick = evs[min(len(evs) - 1, int(k * len(evs) / max(1, len(got))))]
                at = pick["start"]
            used = [e for e in expand_ids_safe(ln.get("events")) if e in by_id]
            if play and role not in ("essay", "overview"):   # a picture inside a scene that plays by itself is not for a line
                inner = next((p for p in play if PS.inside(float(at), [p])), None)
                if inner is not None:
                    at = float(inner["end"]) + 0.3
                    used = [e for e in used if e not in PS.covered_events([by_id[x] for x in used], [inner])]
            mine.append({"text": text, "type": typ, "beat": beat["id"], "events": used, "at": float(at),
                         "role": "hook" if role == "cold_open" else ("outro" if role == "essay" else ("overview" if role == "overview" else ""))})
        lines += mine
        prev_tail = [m["text"] for m in mine][-3:]
        if role == "cold_open":
            cold_texts = [m["text"] for m in mine]
            cold_events = {e["id"] for e in evs}
    for k, ln in enumerate(lines, 1):
        ln["id"] = f"L{k:03d}"
    report["lines_written"] = len(lines)
    return beats, lines


async def _plan_play(ctx: TaskContext, cfg: Config, s: dict[str, Any], prep: Prep, rows: list[dict[str, Any]],
                     theme: dict[str, Any], writer: ThemeWriter, tdir: Path, report: dict[str, Any]) -> list[dict[str, Any]]:
    """The scenes that play by themselves (playscene.py): chosen before the lines are written, cached with the other work."""
    n = PS.count_for(s["target_sec"] / 60, s["play_scenes"])
    info: dict[str, Any] = {"enabled": n > 0, "wanted": n}
    report["play_scenes"] = info
    if n <= 0 or s["script_text"].strip():   # an edited script carries its own scenes
        return []
    ctx.progress(34, f"挑 {n} 处交给原片自己讲的高潮（留白段）…")
    cold = (theme.get("cold_open") or {}).get("event")
    reveal = (theme.get("reveal") or {}).get("event") or ""
    avoid = [(float(r["start"]), float(r["end"])) for r in rows if r["id"] == cold]
    language = str(prep.tr.get("language") or "")
    key = {**prep.key, "v": 4, "n": n, "min": s["play_min_sec"], "max": s["play_max_sec"], "gap": s["play_gap_sec"],
           "lang": language, "start": s["start_sec"], "cutoff": round(prep.cutoff, 1), "reveal": reveal,
           "avoid": [list(a) for a in avoid], "thesis": _hash(theme.get("thesis", "")),
           "events": _hash(*[f"{e['id']}:{e['start']:.0f}:{e['importance']}" for e in prep.ledger])}
    try:
        max_chars = int(float(cfg.get("asr", "max_line_chars") or 18))
    except (KeyError, StopIteration, ValueError, TypeError):
        max_chars = 18

    async def make() -> dict[str, Any]:
        return await PS.plan(writer, prep.ledger, prep.speech, prep.cuts, s["start_sec"], prep.cutoff, n=n,
                             thesis=str(theme.get("thesis") or ""), min_sec=s["play_min_sec"], max_sec=s["play_max_sec"],
                             min_gap=s["play_gap_sec"], avoid=avoid, reveal=reveal, max_chars=max_chars,
                             grab=lambda t: frame_jpeg(cfg, Path(s["source"]), t))
    try:
        res = await _cached(tdir / "playscenes.json", key, make) or {"scenes": [], "info": {}}
    except Exception as e:  # noqa: BLE001 - without them the commentary is made as before
        info["error"] = str(e)[:200]
        return []
    info.update(res.get("info") or {})
    info["scenes"] = PS.brief(res["scenes"])
    return res["scenes"]


def _play_hosts(play: list[dict[str, Any]], beats: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, str]:
    """-> {scene id: id of the beat the scene belongs to}: the beat that tells the scene's events, else the last beat of the
    main line that begins before the scene. The events of a scene are taken out of the beats: the film tells them itself
    (the overview, which tells the whole film in a few lines, keeps them)."""
    if not play:
        return {}
    by_id = {r["id"]: r for r in rows}
    story = [b for b in beats if b["role"] not in ("cold_open", "essay", "overview") and b.get("events")]
    hosts: dict[str, str] = {}
    gone: set[str] = set()
    for sc in play:
        covered = PS.covered_events(rows, [sc])
        host = next((b for b in story if covered & set(b["events"])), None)
        if host is None:
            before = [b for b in story if by_id[b["events"][0]]["start"] <= float(sc["start"])]
            host = max(before, key=lambda b: by_id[b["events"][0]]["start"], default=None)
        if host is None:
            continue
        hosts[sc["id"]] = host["id"]
        gone |= covered
    for b in beats:
        if b["role"] not in ("overview", "cold_open", "essay"):
            b["events"] = [e for e in b["events"] if e not in gone]
    return hosts


def _insert_play(lines: list[dict[str, Any]], beats: list[dict[str, Any]], play: list[dict[str, Any]],
                 hosts: dict[str, str]) -> list[dict[str, Any]]:
    """The scenes go into the written lines: in their beat, after the last line whose picture comes before the scene (a beat
    with no line left gets the scene after the lines of the beats before it)."""
    order = [b["id"] for b in beats]
    for sc in sorted(play, key=lambda p: float(p["start"])):
        bid = hosts.get(sc["id"])
        if not bid:
            continue
        mine = [k for k, ln in enumerate(lines) if ln["beat"] == bid]
        if mine:
            before = [k for k in mine if float(lines[k]["at"]) < float(sc["start"]) + 0.5]
            pos = before[-1] + 1 if before else mine[0]
        else:
            earlier = set(order[:order.index(bid)]) if bid in order else set()
            prev = [k for k, ln in enumerate(lines) if ln["beat"] in earlier]
            pos = prev[-1] + 1 if prev else 0
        lines.insert(pos, {"id": "", "text": "", "type": "scene", "beat": bid, "events": list(sc.get("events") or []),
                           "at": float(sc["start"]), "role": "", "play": dict(sc)})
    for k, ln in enumerate(lines, 1):
        ln["id"] = f"L{k:03d}"
    return lines


def expand_ids_safe(v: Any) -> list[str]:
    if isinstance(v, str):
        return TP.expand_ids(v)
    if isinstance(v, (list, tuple)):
        return TP.expand_ids(" ".join(str(x) for x in v))
    return []


async def _tidy(ctx: TaskContext, s: dict[str, Any], lines: list[dict[str, Any]], rows: list[dict[str, Any]],
                payload: dict[str, Any], writer: ThemeWriter, report: dict[str, Any], prep: Prep,
                beats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keeps the narration clean: no picture talk, no stock intensifiers, no repeats, no sign-off, short sentences,
    nothing the event chain does not support, a length that fits."""
    notes: dict[str, Any] = {"name_guard": 0}
    people = names_lib.cast_names(payload.get("characters") or [])

    def keeps_people(old: str, new: str) -> bool:
        if names_lib.drops_name(old, new, people):   # "姜在熙……" -> "短发女子……": the name stays
            notes["name_guard"] += 1
            return False
        return True

    def neighbours(k: int) -> tuple[str, str]:
        return (lines[k - 1]["text"] if k > 0 else ""), (lines[k + 1]["text"] if k + 1 < len(lines) else "")

    async def rewrite(pred, instruction: str, label: str) -> int:
        todo = [(k, ln) for k, ln in enumerate(lines) if pred(ln)]
        if not todo:
            return 0
        items = []
        for k, ln in todo:
            p, n = neighbours(k)
            items.append({"id": ln["id"], "text": ln["text"], "prev": p, "next": n})
        done = 0
        for b0 in range(0, len(items), 40):
            try:
                new = await writer.rewrite_lines(items[b0:b0 + 40], instruction)
            except Exception as e:  # noqa: BLE001 - the lines stay as they are
                notes[label + "_error"] = str(e)[:160]
                continue
            for ln in lines:
                t = new.get(ln["id"])
                if t and MIN_LINE_CHARS <= TP.cn_len(t) <= MAX_LINE_CHARS + 6 and t != ln["text"] and keeps_people(ln["text"], t):
                    ln.setdefault("before", ln["text"])
                    ln["text"] = t
                    done += 1
        notes[label] = done
        return done

    for ln in lines:  # "此时画面中……" -> who does what (and drop bracket tags)
        ln["text"] = VL.plain(ln["text"]) if VL.is_meta(ln["text"]) else VL.strip_tags(ln["text"])
    ctx.progress(50, "整理文案：去掉流水账用语、强化词和重复…")
    await rewrite(lambda ln: bool(TP.sign_off_in(ln["text"])), "去掉“感谢、点赞、关注、下期”这类结束套话，换成与内容相关的话，不要喊口号", "sign_off")
    lines[:] = [ln for ln in lines if not (TP.sign_off_in(ln["text"]) and TP.cn_len(ln["text"]) <= 16)]
    await rewrite(lambda ln: bool(TP.banned_in(ln["text"])),
                  "去掉强化词（" + "、".join(TP.BANNED[:10]) + "等），用具体的事实或更平实的说法，不要用别的程度副词顶替", "banned")
    await rewrite(lambda ln: TP.cn_len(ln["text"]) > MAX_LINE_CHARS, "写短到 28 字以内，只留最要紧的信息，拆不开的改成更短的说法", "too_long")
    streak = set(TP.opening_streaks(lines))
    await rewrite(lambda ln: ln["id"] in streak, "换一种开头，不要和前面几句用同一个字开头", "same_opening")
    # "不是……而是……" aphorisms: the first few stay, the rest say it plainly
    axioms = [ln["id"] for ln in lines if TP.is_axiom(ln["text"])]
    extra = set(axioms[MAX_AXIOMS:])
    await rewrite(lambda ln: ln["id"] in extra, "不要用“不是……而是……”“从来不是……”这类对仗的警句，直接把想说的判断平实地说出来", "axiom")
    lines[:], gone = TP.drop_repeats(lines)
    lines[:], gone_q = TP.drop_repeated_quotes(lines)
    notes["repeats_dropped"] = gone + gone_q
    importance = {r["id"]: r["importance"] for r in rows}
    cps = _cps(s["rate"])

    def est(ln: dict[str, Any]) -> float:
        return TP.cn_len(ln["text"]) / cps + 0.15 + GAP
    cut = TP.trim_to_budget(lines, importance, est, s["target_sec"] * 1.1)
    if cut:
        lines[:] = [ln for ln in lines if ln["id"] not in set(cut)]
    notes["trimmed"] = cut

    ctx.progress(51, "核对解说里的事实（人名、因果、数字）…")
    fixed: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    cast = _cast_text(payload.get("characters") or [])
    rows_by_id = {r["id"]: r for r in rows}
    pos = {r["id"]: k for k, r in enumerate(rows)}
    by_beat: dict[str, list[dict[str, Any]]] = {}
    for ln in lines:
        by_beat.setdefault(ln["beat"], []).append(ln)
    beat_events = {b["id"]: b.get("events") or [] for b in beats}
    beat_role = {b["id"]: b.get("role") for b in beats}
    gone_ids: set[str] = set()
    jobs: list[tuple[list[dict[str, Any]], list[dict[str, Any]], str]] = []
    for bid, group in by_beat.items():
        ev_ids = {e for e in beat_events.get(bid, []) if e in pos} | {e for ln in group for e in ln["events"] if e in pos}
        if not ev_ids or all(ln["type"] == "essay" for ln in group):
            continue
        lo, hi = min(pos[e] for e in ev_ids), max(pos[e] for e in ev_ids)
        window = rows[max(0, lo - 1):hi + 2]
        material = _material(prep, [rows_by_id[e] for e in sorted(ev_ids, key=lambda x: pos[x])])
        if beat_role.get(bid) == "overview" and prep.storyline:
            # the overview spans the whole film: it is checked against the moments it names and the storyline, not a window
            window = [rows_by_id[e] for e in sorted(ev_ids, key=lambda x: pos[x])]
            material = "（全片故事线）\n" + prep.storyline
        for b0 in range(0, len(group), 45):
            jobs.append((group[b0:b0 + 45], window, material))

    sem_check = asyncio.Semaphore(int(s.get("check_concurrency") or 4))   # the beats do not depend on each other

    async def check(batch: list[dict[str, Any]], window: list[dict[str, Any]], material: str) -> None:
        async with sem_check:
            try:
                issues = await writer.verify_facts([{"id": ln["id"], "type": ln["type"], "text": ln["text"],
                                                     "events": ln["events"]} for ln in batch], window, cast, material)
            except Exception as e:  # noqa: BLE001 - the check is advisory
                notes["fact_check_error"] = str(e)[:160]
                return
        for ln in batch:
            f = issues.get(ln["id"])
            if not f:
                continue
            fix = f["fix"]
            if not (MIN_LINE_CHARS <= TP.cn_len(fix) <= MAX_LINE_CHARS + 6) or VL.is_meta(fix) or not keeps_people(ln["text"], fix):
                continue
            if TP.similarity(fix, ln["text"]) < 0.3:  # not the same sentence any more: what it said has no ground
                removed.append({"id": ln["id"], "problem": f["problem"], "before": ln["text"]})
                gone_ids.add(ln["id"])
                continue
            fixed.append({"id": ln["id"], "problem": f["problem"], "before": ln["text"], "after": fix})
            ln["before_fact"] = ln["text"]
            ln["text"] = fix
    await asyncio.gather(*(check(*j) for j in jobs))
    lines[:] = [ln for ln in lines if ln["id"] not in gone_ids]
    notes["facts_fixed"] = fixed
    notes["facts_removed"] = removed
    report["tidy"] = notes
    for k, ln in enumerate(lines, 1):
        ln["id"] = f"L{k:03d}"
    return lines


# ======================================================================================================== pictures

def _assign_windows(lines: list[Line], cuts: list[float], start: float, cutoff: float, fast_cut: bool) -> None:
    """Every line gets its stretch of the film: from its `at`, not shown twice, off the hard cuts, in shorter shots when
    the line is long. Depends only on the order, the `at` times and the lengths of the voice - run it again whenever one of
    them changes."""
    used = TP.Used()
    hi = cutoff - 0.5
    for ln in lines:   # the film's own sound is tied to its moment: those stretches are taken first and never moved
        if ln.orig:
            a, b = float(ln.orig["start"]), float(ln.orig["end"])
            ln.pieces, ln.src_in, ln.src_out, ln.shift = [[a, b - a]], a, b, 0.0
            used.add(a, b)
    for ln in lines:
        if ln.orig:
            continue
        length = ln.audio_dur + GAP
        t0 = TP.find_free(ln.at, length, used, start, hi, cuts)
        pieces = TP.split_pieces(t0, length, cuts, start, hi) if fast_cut else [(t0, length)]
        ln.pieces = [[a, d] for a, d in pieces]
        ln.src_in = pieces[0][0]
        ln.src_out = ln.src_in + length
        ln.shift = round(t0 - ln.at, 2)
        for a, d in pieces:
            used.add(a, a + d)


def _alt_starts(ln: Line, rows_by_id: dict[str, dict[str, Any]], lines: list[Line], start: float, cutoff: float,
                cuts: list[float]) -> list[float]:
    """Other starts for the picture of a line: inside the events it tells, or near the time it was set to."""
    length = ln.audio_dur + GAP
    used = TP.Used()
    for o in lines:
        if o is not ln:
            for a, d in o.pieces:
                used.add(a, a + d)
    spans = [(rows_by_id[e]["start"], rows_by_id[e]["end"]) for e in ln.events if e in rows_by_id]
    cands: list[float] = []
    for a, b in spans:
        t = a
        while t + length <= max(a + length, b):
            cands.append(t)
            t += max(2.5, length)
    cands += [ln.at + d for d in (-2.5, 2.5, -5.0, 5.0, -8.0, 8.0)]
    out: list[float] = []
    for t in sorted(cands, key=lambda x: abs(x - ln.src_in)):
        t = min(max(t, start), cutoff - 0.5 - length)
        if abs(t - ln.src_in) < 1.5 or any(abs(t - o) < 1.2 for o in out):
            continue
        if used.overlap(t, t + length) > 0.3 * length:
            continue
        out.append(round(t, 3))
        if len(out) >= 4:
            break
    return out


def _review_times(ln: Line) -> list[float]:
    """First, middle and last frame of the picture of a line."""
    first = ln.pieces[0][0] + 0.12
    lastp = ln.pieces[-1]
    last = lastp[0] + lastp[1] - GAP - 0.12
    if len(ln.pieces) > 1:
        mid_piece = ln.pieces[len(ln.pieces) // 2]
        mid = mid_piece[0] + min(0.6, mid_piece[1] / 2)
    else:
        mid = (first + last) / 2
    return [first, mid, max(first + 0.1, last)]


async def _originals(ctx: TaskContext, cfg: Config, s: dict[str, Any], src: Path, prep: Prep, lines: list[Line],
                     writer: ThemeWriter, tdir: Path, report: dict[str, Any]) -> int:
    """Quote lines whose spoken original is found play the film's own sound. Returns how many do."""
    info: dict[str, Any] = {"enabled": bool(s["orig_quotes"]), "quote_lines": sum(1 for ln in lines if ln.type == "quote"),
                            "used": 0, "notes": []}
    report["originals"] = info
    quotes = [ln for ln in lines if ln.type == "quote"]
    if not (s["orig_quotes"] and quotes):
        return 0
    language = str(prep.tr.get("language") or "")
    max_n = s["orig_max"] or TQ.max_originals(s["target_sec"] / 60)
    scenes = [{"start": ln.orig["start"], "end": ln.orig["end"]} for ln in lines if ln.orig.get("kind") == "scene"]
    key = {**prep.key, "v": 2, "lang": language, "start": s["start_sec"], "cutoff": round(prep.cutoff, 1),
           "lines": _hash(*[f"{ln.id}{ln.text}{ln.at:.1f}" for ln in quotes]),
           "scenes": _hash(*[f"{p['start']:.1f}-{p['end']:.1f}" for p in scenes])}

    async def make() -> dict[str, Any]:
        def prog(done: int, n: int) -> None:
            ctx.progress(52, f"在原片里找 {n} 句原话的原声（{done}/{n}）…")
        found = await TQ.pick_originals(writer, lines, prep.segments, s["start_sec"], prep.cutoff, language, prog)
        # the film's voice in a scene that plays by itself is already there
        found = {i: f for i, f in found.items() if not PS.overlaps(f["start"], f["end"], scenes)}
        notes: list[str] = []
        details: list[dict[str, Any]] = []
        if found:
            # listen to every clip again: a sentence cut off at the end is extended, one that is not heard as the transcript
            # says is dropped
            qs = {i: TQ.as_quote(i, f) for i, f in found.items()}
            ctx.progress(52, f"复核 {len(qs)} 条原声（结尾是否被切断、重新识别是否一致）…")
            drop, notes, details = await verify_quotes(
                cfg, src, list(qs.values()), lambda a, b: _dialogue_at(prep.segments, a, b), language or None, prep.cutoff,
                cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model"))
            for i, q in qs.items():
                if i in drop:
                    found.pop(i, None)
                    continue
                end = round(q.quote_end + QUOTE_PAD_OUT, 3)
                if end - found[i]["start"] > TQ.MAX_LEN:
                    found.pop(i, None)
                    notes.append(f"{i} 补全句尾后超过 {TQ.MAX_LEN:.0f} 秒，不用原声")
                else:
                    found[i]["end"] = end
        return {"found": found, "notes": notes, "details": details}

    try:
        got = await _cached(tdir / "originals.json", key, make)
    except Exception as e:  # noqa: BLE001 - without them the narrator says the quotes, as before
        info["error"] = str(e)[:200]
        return 0
    index = {ln.id: k for k, ln in enumerate(lines)}
    picks = [{"id": i, "line": index[i], "start": f["start"], "end": f["end"], "conf": f["conf"], "heard": f["heard"]}
             for i, f in got["found"].items() if i in index]
    kept, gate_notes = TQ.gate(picks, max_n)
    by_id = {ln.id: ln for ln in lines}
    for p in kept:
        ln = by_id[p["id"]]
        ln.orig = {"start": p["start"], "end": p["end"], "conf": p["conf"], "heard": p["heard"]}
        ln.kind, ln.audio, ln.audio_dur, ln.at = "quote", "", round(p["end"] - p["start"], 3), p["start"]
    info.update(found=len(picks), used=len(kept), max=max_n, notes=list(got.get("notes") or []) + gate_notes,
                lines=[{"id": p["id"], "start": p["start"], "end": p["end"], "conf": p["conf"]} for p in kept])
    return len(kept)


# ======================================================================================================== main

@usage_lib.tracked("theme")
async def make_theme_commentary(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    t_start = time.time()
    stages = Stages()
    s = _settings(params, cfg)
    src = Path(s["source"])
    if not src.is_file():
        raise RuntimeError(f"找不到原片：{src}")
    build = not (s["themes_only"] or s["script_only"])
    if build:
        if sc is None:
            raise RuntimeError("没有连接到 AICut")
        info = await sc.call("project.info")
        if info.get("modified") and not s["force"]:
            raise RuntimeError("当前工程有未保存的修改。请先保存（或关闭）当前工程再生成解说，生成时会新建工程。")
    meta = await probe(cfg, src)
    if not meta["has_audio"]:
        raise RuntimeError("原片没有音轨，无法转写台词")
    work = src.parent / f"{src.stem}.aicut解说"
    tdir = work / WORK_SUB
    (tdir / "tts").mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"settings": s, "source": meta, "mode": "theme"}
    writer = ThemeWriter(cfg)
    poster_task = posters_lib.start(src, s["title"], writer=writer) if build else None   # IMDb posters, in parallel with everything below

    stages.mark("读片（转写、字幕、故事线、事件链）")
    prep = await _prepare(ctx, cfg, s, src, meta, work, writer, report)
    rows = _event_rows(prep.ledger, prep.cutoff)
    rows_by_id = {r["id"]: r for r in rows}
    ids = set(rows_by_id)

    stages.mark("时间线和主题")
    # ---- the time lines and the theme ----------------------------------------------------------------------------
    eras = await _eras(ctx, prep, rows, writer, tdir, report)
    _set_eras(rows, eras)
    payload = await _themes(ctx, s, prep, rows, writer, tdir, src.stem, eras)
    themes = payload["themes"]
    if s["themes_only"]:
        text = TP.themes_to_text(themes)
        (tdir / "themes.txt").write_text(text, encoding="utf-8")
        head = [f"《{src.stem if str(payload.get('title') or '').strip() in ('', '本片', '未知', '片名') else payload['title']}》"
                f"{payload.get('logline', '')}",
                f"提出了 {len(themes)} 个主题，推荐第 {payload.get('recommend', 1)} 个："]
        head += [f"{i + 1}. {t.get('title', '')}：{t['thesis']}" for i, t in enumerate(themes)]
        film = str(payload.get("title") or "").strip()
        film = src.stem if film in ("", "本片", "未知", "片名") else film
        return {"summary": "\n".join(head) + f"\n主题文本已保存：{tdir / 'themes.txt'}", "themes": themes,
                "themes_text": text, "theme_blocks": [TP.theme_to_text(t, i + 1) for i, t in enumerate(themes)],
                "recommend": payload.get("recommend", 1), "title": film, "logline": payload.get("logline", ""),
                "event_chain": story_lib.to_text(prep.ledger)}
    if s["theme_text"].strip():
        theme = _ensure_refs(TP.clean_theme(TP.theme_from_text(s["theme_text"]), ids), rows)
    else:
        k = s["theme_index"] or int(payload.get("recommend") or 1)
        theme = themes[min(max(1, k), len(themes)) - 1]
    # the chosen theme's time lines and structure (as the user may have corrected them) decide how the beats are told
    emap = _set_eras(rows, theme.get("eras"))
    if not TP.mixed_eras(emap):
        theme["structure"] = "film"
    report["structure"] = theme.get("structure", "film")
    if not theme.get("title"):
        theme["title"] = payload.get("title") or src.stem
    (tdir / "theme.json").write_text(json.dumps(theme, ensure_ascii=False, indent=1), encoding="utf-8")
    report["theme"] = theme
    title = (s["title"] or payload.get("title") or "").strip()
    if title in ("", "本片", "未知", "片名"):
        title = src.stem
    cast = _cast_text(payload.get("characters") or [])
    names = [c.get("name", "") for c in payload.get("characters") or [] if isinstance(c, dict)]

    stages.mark("留白段")
    # ---- the scenes the film plays by itself, chosen before the lines are written ----------------------------------------
    play = await _plan_play(ctx, cfg, s, prep, rows, theme, writer, tdir, report)

    stages.mark("写解说")
    # ---- the lines ---------------------------------------------------------------------------------------------
    beats: list[dict[str, Any]]
    if s["script_text"].strip():  # the user's edited script
        edited = TP.script_from_text(s["script_text"])
        try:
            beats = json.loads((tdir / "beats.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            beats = [{"id": "B1", "role": "story", "title": "", "mood": ""}]
        beat_role = {b["id"]: b.get("role", "story") for b in beats}
        raw = [{"id": e["id"], "text": e["text"], "type": e["type"], "beat": e["beat"] or beats[0]["id"],
                "events": e["events"], "at": e["at"], **({"play": e["play"]} if e.get("play") else {}),
                "role": "hook" if beat_role.get(e["beat"]) == "cold_open" else (
                    "outro" if e["type"] == "essay" else ("overview" if beat_role.get(e["beat"]) == "overview" else ""))}
               for e in edited]
        for k, ln in enumerate(raw, 1):
            ln["id"] = f"L{k:03d}"
    else:
        wkey = {**prep.key, "v": 6, "theme": _hash(TP.theme_to_text(theme)), "min": round(s["target_sec"] / 60, 1),
                "humor": s["humor"], "quotes": s["quotes"], "extra": s["extra"], "hook": s["hook_note"],
                "end": s["ending_note"], "rate": s["rate"], "events": _hash(story_lib.to_text(prep.ledger)),
                **({"overview": 1} if s.get("overview") else {}),
                **({"play": _hash(*[f"{p['start']}-{p['end']}-{p.get('lead_in', '')}-{json.dumps(p.get('subs') or [], ensure_ascii=False)}"
                                    for p in play])} if play else {}),
                **({"storyline": _hash(prep.storyline_brief)} if prep.storyline_brief else {})}

        async def make_lines() -> dict[str, Any]:
            b, ls = await _write_lines(ctx, cfg, s, prep, rows, payload, theme, writer, report, play)
            ls = await _tidy(ctx, s, ls, rows, payload, writer, report, prep, b)
            if play:   # after the clean-up: the scenes have no text to clean
                ls = _insert_play(ls, b, play, report.get("play_hosts") or {})
            return {"beats": b, "lines": ls, "tidy": report.get("tidy")}
        written = await _cached(tdir / "lines.json", wkey, make_lines)
        beats, raw = written["beats"], written["lines"]
        report.setdefault("tidy", written.get("tidy"))
    (tdir / "beats.json").write_text(json.dumps(beats, ensure_ascii=False, indent=1), encoding="utf-8")
    if len(raw) < 8:
        raise RuntimeError(f"写出的解说太少（{len(raw)} 句）。可以再生成一次，或换一个主题。")

    acts_by_beat = TP.assign_acts(beats, {b["id"]: sum(1 for ln in raw if ln["beat"] == b["id"]) for b in beats})
    mood_by_beat = {b["id"]: b.get("mood", "") for b in beats}
    lines = [Line(id=r["id"], text=r["text"], type=r["type"], beat=r["beat"], act=acts_by_beat.get(r["beat"], 1),
                  role=r.get("role", ""), events=r.get("events") or [], at=float(r["at"])) for r in raw]
    # the scenes that play by themselves: no text, the stretch of the film is the line (`orig`, kind "scene")
    scene_subs_todo: list[Line] = []
    for ln, r in zip(lines, raw):
        pl = r.get("play") if r["type"] == "scene" else None
        if pl:
            a = max(s["start_sec"], float(pl["start"]))
            b = min(prep.cutoff - 0.5, float(pl["end"]))
            if b - a < 3.0:
                ln.type = "drop"
                continue
            ln.text, ln.kind, ln.at = "", "quote", a
            ln.audio_dur = round(b - a, 3)
            ln.orig = {"start": a, "end": b, "conf": "high", "heard": "", "kind": "scene", "subs": list(pl.get("subs") or []),
                       "event_texts": list(pl.get("event_texts") or []), "why": str(pl.get("why") or "")}
            if "subs" not in pl:
                scene_subs_todo.append(ln)
        elif r["type"] == "scene":
            ln.type = "drop"
    lines = [ln for ln in lines if ln.type != "drop"]
    for ln in scene_subs_todo:   # a scene from an edited script: its dialogue as subtitles
        cues, note = await PS.scene_subs(writer, {"start": ln.orig["start"], "end": ln.orig["end"]}, prep.segments,
                                         int(float(cfg.get("asr", "max_line_chars") or 18)))
        ln.orig["subs"] = cues
        if note:
            report.setdefault("play_scenes", {}).setdefault("notes", []).append(f"{ln.id} {note}")
    # ---- read-through: the lines against the whole film (a claim a later scene undoes, the wrong person, a result that is not there)
    report["proofread"] = {}
    if s["proofread"] and not s["script_text"].strip():   # a script the user edited is left as written
        stages.mark("通读校对")
        ctx.progress(48, "通读全篇解说，对照全片素材找前后矛盾、人物对错人、被后面剧情推翻的结论…")

        async def read_through() -> dict[str, Any]:
            @dataclass
            class P:   # what proofread.py reads of a line
                id: str
                text: str
                role: str
                match_start: float
                kind: str = "narr"
                review: dict[str, Any] = field(default_factory=dict)

            ps = [P(ln.id, ln.text, ln.role, ln.at) for ln in lines if ln.type not in ("quote", "scene")]
            return await proofread_lib.run(writer, ps, prep.scenes, prep.segments, prep.vis_by, prep.storyline, cast,
                                           int(s.get("check_concurrency") or 4), names=names_lib.cast_names(cast))
        try:
            report["proofread"] = await _cached(
                tdir / "proofread.json", {**prep.key, "v": 2, "lines": _hash(*[f"{ln.id}:{ln.text}" for ln in lines])},
                read_through) or {}
        except Exception as e:  # noqa: BLE001 - the lines as they are
            report["proofread"] = {"error": str(e)[:200]}
        by_line = {ln.id: ln for ln in lines}
        for fx in report["proofread"].get("fixes") or []:
            ln = by_line.get(fx["id"])
            if ln is not None and ln.text == fx["before"]:
                ln.review["proofread"] = {k: fx.get(k, "") for k in ("before", "problem", "evidence", "kind")}
                ln.text = fx["after"]
    # ---- the sign-off: the commentary ends on a fixed closing line instead of stopping after the last view ----------------
    if not any("感谢观赏" in ln.text for ln in lines[-2:]):
        last = lines[-1]
        used = {ln.id for ln in lines}
        lines.append(Line(id="L999" if "L999" not in used else "L9999", text=END_LINE, type="essay", beat=last.beat,
                          act=last.act, role="outro", at=last.at))
    cps = _cps(s["rate"])
    est_total = sum((ln.audio_dur if ln.orig else TP.cn_len(ln.text) / cps + 0.15 + GAP) for ln in lines)
    report["estimated_sec"] = round(est_total)
    script = TP.script_to_text([asdict(ln) for ln in lines], theme, beats, est_total)
    (tdir / "script.txt").write_text(script, encoding="utf-8")
    if s["script_only"]:
        return {"summary": (f"《{title}》主题解说稿：{len(lines)} 句，配音约 {est_total / 60:.1f} 分钟。\n主旨：{theme['thesis']}\n"
                            f"解说稿已保存：{tdir / 'script.txt'}（可以改了再把全文作为 script_text 传回）"),
                "script_text": script, "theme": theme, "lines": len(lines), "estimated_minutes": round(est_total / 60, 1)}

    stages.mark("原声")
    # ---- the film's own sound for some of the quotes ----------------------------------------------------------------
    n_orig = await _originals(ctx, cfg, s, src, prep, lines, writer, tdir, report)

    stages.mark("合成配音")
    # ---- voice -------------------------------------------------------------------------------------------------
    for ln in lines:
        ln.text = VL.strip_tags(ln.text)
    engine = s["engine"]
    voice = s["voice"] or (cfg.get("commentary", "voice") if engine == "azure" else tts.default_voice(cfg, engine))
    sem = asyncio.Semaphore(s["tts_concurrency"])
    done = 0
    # AI 设置 > 配音 > 配音后用本地声纹换声: lines go to the background converter as soon as their TTS file exists; the review and the
    # read-back use the ORIGINAL files, the converted ones replace them just before the timeline is built
    vc, vc_note = VoiceConverter.create(cfg, tdir)
    vc_src: dict[str, Path] = {}
    if vc_note:
        report["voice_convert"] = {"enabled": False, "note": vc_note}
        ctx.progress(52, vc_note)

    async def synth(ln: Line, total: int) -> None:
        nonlocal done
        rate = s["rate"] + (OUTRO_RATE_DELTA if ln.role == "outro" else 0)
        path = tdir / "tts" / f"{_hash(engine, voice, rate, s['tts_style'], ln.text)}.wav"
        if not path.exists():
            async with sem:
                tmp = path.with_suffix(".part.wav")
                await tts.synthesize_to_wav(cfg, engine, ln.text, voice, rate, tmp, s["tts_style"] or None)
                tmp.replace(path)
        ln.audio, ln.audio_dur = str(path), wav_duration(path)
        if vc is not None:
            if vc_src.get(ln.id) not in (None, path):
                vc.discard(vc_src[ln.id])      # the line was written again
            vc_src[ln.id] = path
            vc.submit(path)
        done += 1
        ctx.progress(52 + 10 * min(done, total) / max(1, total), f"合成解说配音 {min(done, total)}/{total}（{engine} / {voice}）…")

    voiced = [ln for ln in lines if not ln.orig]
    await asyncio.gather(*(synth(ln, len(voiced)) for ln in voiced))

    stages.mark("配画面和看图审查")
    # ---- picture windows, review ---------------------------------------------------------------------------------
    info = await sdrproxy.video_info(cfg, src)
    if info["hdr"]:
        ctx.progress(62, "HDR 片源：重新检测镜头切点（普通阈值在 HDR 画面上几乎检测不到切换）…")
        fine = await _cached(tdir / "shots-fine.json", {**prep.key, "v": 1, "th": HDR_CUT_THRESHOLD},
                             lambda: _fine_cuts(cfg, src))
        if fine:
            prep.cuts = sorted(fine)
            report["shot_cuts_fine"] = len(fine)
    start, cutoff = s["start_sec"], prep.cutoff
    _assign_windows(lines, prep.cuts, start, cutoff, s["fast_cut"])
    review: dict[str, Any] = {"checked": 0, "mismatch": 0, "swapped": 0, "rewritten": 0, "rounds": 0, "unresolved": []}
    if s["visual_review"]:
        await _visual_review(ctx, cfg, s, writer, src, lines, rows_by_id, prep, cast, synth, review)
    report["review"] = review

    asr_stats: dict[str, Any] = {"checked": 0, "flagged": 0, "misread": 0, "unresolved": []}
    if s["asr_check"]:
        await _read_back(ctx, cfg, writer, voiced, names, synth, asr_stats, prep, s, vc)
        _assign_windows(lines, prep.cuts, start, cutoff, s["fast_cut"])
    report["asr"] = asr_stats

    stages.mark("画面处理")
    # ---- picture copies: HDR, black bars, full screen ---------------------------------------------------------------
    ctx.progress(82, "检查画面：HDR、黑边、全屏裁切…")
    fps = info["fps"] if 1.0 <= info["fps"] <= 240.0 else 25.0
    box = await _cached(tdir / "picture-box.json", {**prep.key, "v": 1}, lambda: _picture_box(cfg, src, info))
    bottom = int(prep.band[0] * info["height"]) if prep.band else None
    crop, fit = sdrproxy.plan_crop((info["width"], info["height"]), tuple(box["box"]), 16 / 9, s["fill"], bottom)
    W, H = 1920, 1080
    needs_proxy = bool(info["hdr"] or crop or fit)
    report["picture"] = {"hdr": info["hdr"], "frame": [info["width"], info["height"]], "box": box["box"], "bars": box["bars"],
                         "crop": crop, "fit": fit, "proxy": needs_proxy, "fps": fps}
    frames: list[list[int]] = []
    pos_frames: list[int] = []
    for ln in lines:
        total = max(1, int(round((ln.src_in + (ln.src_out - ln.src_in)) * fps)) - int(round(ln.src_in * fps)))
        pos_frames.append(total)
        frames.append(TP.piece_frames([(a, d) for a, d in ln.pieces], fps, total))
    proxies: dict[tuple[int, int], str] = {}
    if needs_proxy:
        spec = sdrproxy.ProxySpec(str(src), info["hdr"], W, H, fps, crop, fit)
        wins = [(ln.pieces[j][0], frames[i][j]) for i, ln in enumerate(lines) for j in range(len(ln.pieces))]
        keys = [(i, j) for i, ln in enumerate(lines) for j in range(len(ln.pieces))]

        def prog(d: int, n: int) -> None:
            ctx.progress(82 + 6 * d / max(1, n), f"生成画面副本（{'HDR 转 SDR、' if info['hdr'] else ''}"
                                                f"{'去黑边、' if box['bars'] else ''}{'全屏裁切' if crop else '适配画面'}）{d}/{n}…")
        try:
            outs = await sdrproxy.make_proxies(cfg, spec, wins, tdir / "sdr", prog)
        except RuntimeError as e:
            raise RuntimeError(f"生成画面副本失败：{e}") from e
        proxies = {k: str(p) for k, p in zip(keys, outs)}

    if vc is not None:
        # the converted lines are as long as the originals, so nothing above depended on them; the last ones are waited for here
        ctx.progress(88, "换声：等后台把配音换成你的声音…")
        await vc.drain(lambda d, n: ctx.progress(88, f"换声：{d}/{n} 句配音已换成你的声音…"))
        swapped = 0
        for ln in voiced:
            out = vc.converted(vc_src[ln.id]) if ln.id in vc_src else None
            if out is not None:
                ln.audio, ln.audio_dur = str(out), wav_duration(out)
                swapped += 1
        report["voice_convert"] = {**vc.stats(), "swapped": swapped, "narration_lines": len(voiced)}
        await vc.close()

    stages.mark("合成时间线")
    # ---- timeline ---------------------------------------------------------------------------------------------------
    ctx.progress(88, "在 AICut 里搭建时间线…")
    result = await _build(ctx, cfg, sc, s, src, tdir, lines, frames, pos_frames, proxies, fps, W, H, beats, theme,
                          payload, acts_by_beat, mood_by_beat, report, title)
    report.update({"title": title, "elapsed_sec": round(time.time() - t_start), "timings": stages.done(), "llm_calls": writer.calls,
                   "narration_lines": len(lines), "tts_chars": sum(len(ln.text) for ln in lines),
                   "units": [asdict(u) for u in lines]})
    report["posters"] = await posters_lib.finish(poster_task, src, [title, str(payload.get("title") or "")], writer=writer)
    report["llm_usage"] = usage_lib.snapshot()      # tokens and cost of this run (usage.py)
    (tdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    unresolved = review.get("unresolved") or []
    shots = sum(len(ln.pieces) for ln in lines)
    report["shots"] = shots
    summary = (f"《{title}》主题解说已生成：{result['duration_sec'] / 60:.1f} 分钟，{len(lines)} 句解说。\n"
               f"主旨：{theme['thesis']}\n"
               f"配乐：{'；'.join(result['bgm']) if result['bgm'] else '无'}\n"
               f"画面：{'HDR 已转 SDR；' if info['hdr'] else ''}{'已去黑边；' if box['bars'] else ''}"
               f"{'全屏裁切；' if crop and s['fill'] else ''}{shots} 个镜头，"
               f"平均 {result['duration_sec'] / max(1, shots):.1f} 秒一个。\n"
               f"AI 看图审查：检查 {review['checked']} 句，对不上 {review['mismatch']} 句，换画面 {review['swapped']} 句、"
               f"改写 {review['rewritten']} 句，最终仍对不上 {len(unresolved)} 句。\n"
               f"配音回听：可疑 {asr_stats['flagged']} 句，读错重配 {asr_stats['misread']} 句。\n"
               f"原声：{n_orig} 处用了角色自己的声音"
               f"（{report['originals']['quote_lines']} 句原话里找到 {report['originals'].get('found', 0)} 处可用）。\n"
               f"{_play_line(lines, report)}"
               f"整理文案：{_tidy_line(report.get('tidy') or {})}\n"
               f"{_proof_line(report.get('proofread') or {})}"
               f"{posters_lib.summary_line(report['posters'])}"
               f"工程已保存：{result['project']}\n解说稿：{tdir / 'script.txt'}\n"
               f"用时 {(time.time() - t_start) // 60:.0f} 分 {(time.time() - t_start) % 60:.0f} 秒，大模型调用 {writer.calls} 次。\n"
               f"各步骤用时：{Stages.text(report.get('timings') or {})}\n"
               + usage_lib.summary_line(report["llm_usage"])
               + result["export_line"])
    return {"summary": summary, "project": result["project"], "work_dir": str(tdir), "video": result["video"], "title": title,
            "llm_usage": report["llm_usage"],
            "duration_sec": result["duration_sec"], "narration_lines": len(lines), "theme": theme["thesis"]}


def _play_line(lines: list[Line], report: dict[str, Any]) -> str:
    scenes = [ln for ln in lines if ln.orig.get("kind") == "scene"]
    info = report.get("play_scenes") or {}
    if scenes:
        secs = sum(ln.orig["end"] - ln.orig["start"] for ln in scenes)
        return (f"高潮留白段：{len(scenes)} 处交给原片自己讲（共 {secs:.0f} 秒，带原声、配乐关掉、对白显示成字幕），"
                "时间线上有绿色标记，可以拖边界。\n")
    if info.get("error"):
        return f"高潮留白段未能生成：{str(info['error'])[:80]}\n"
    if info.get("enabled"):
        return "高潮留白段：没有找到合适的片段。\n"
    return ""


def _proof_line(pr: dict[str, Any]) -> str:
    if pr.get('checked'):
        return (f"通读校对：读了 {pr['checked']} 句，找出 {pr.get('found', 0)} 处与全片素材矛盾或没有依据的说法，"
                f"改写 {pr.get('fixed', 0)} 句（原句→新句标在时间线上）。\n")
    return f"通读校对未完成：{pr['error'][:80]}\n" if pr.get('error') else ''


def _tidy_line(t: dict[str, Any]) -> str:
    parts = []
    for key, label in (("banned", "去强化词"), ("too_long", "缩短长句"), ("same_opening", "改开头"), ("sign_off", "去套话")):
        if t.get(key):
            parts.append(f"{label} {t[key]} 句")
    if t.get("repeats_dropped"):
        parts.append(f"删重复 {len(t['repeats_dropped'])} 句")
    if t.get("trimmed"):
        parts.append(f"为控制时长删 {len(t['trimmed'])} 句")
    if t.get("facts_fixed"):
        parts.append(f"事实核对改 {len(t['facts_fixed'])} 句")
    return "、".join(parts) or "没有需要改的"


async def _picture_box(cfg: Config, src: Path, info: dict[str, Any]) -> dict[str, Any]:
    return await sdrproxy.detect_picture_box(cfg, src, info)


HDR_CUT_THRESHOLD = 0.14


async def _fine_cuts(cfg: Config, src: Path) -> list[float]:
    """Hard cuts of an HDR film. PQ / HLG pictures are flat to ffmpeg's scene score: at the usual 0.28 a whole film has a
    couple of dozen 'cuts' (2 in four minutes of a film with a cut every 3 s), at 0.14 it finds them. The shared cache of
    the other mode is left as it is; these are used for the picture windows only."""
    from ..ai.audio import find_ffmpeg
    from .media import NO_WINDOW, _run

    exe, env = find_ffmpeg(cfg)
    rc, _o, err = await _run(exe, ["-hide_banner", "-nostats", "-threads", "0", "-skip_loop_filter", "all", "-i", str(src),
                                   "-an", "-sn", "-vf", f"scale=160:90,select='gt(scene\\,{HDR_CUT_THRESHOLD})',showinfo",
                                   "-f", "null", "-"], env)
    if rc != 0:
        raise RuntimeError(f"镜头切点检测失败：{err.strip()[-300:]}")
    return [float(m) for m in re.findall(r"pts_time:\s*([0-9.]+)", err)]


async def _visual_review(ctx: TaskContext, cfg: Config, s: dict[str, Any], writer: ThemeWriter, src: Path, lines: list[Line],
                         rows_by_id: dict[str, dict[str, Any]], prep: Prep, cast: str, synth, review: dict[str, Any]) -> None:
    """First, middle and last frame of every line that tells the film are looked at; a picture that does not fit gets
    another stretch of the events it tells, and when none fits the line is rewritten to what the picture shows."""
    start, cutoff = s["start_sec"], prep.cutoff
    todo = [ln for ln in lines if ln.type in ("fact", "quote") and ln.role != "outro" and not ln.orig]
    people = names_lib.cast_names(cast)   # a rewrite from the picture must not swap a name for "黑衣男子" (names.drops_name)
    try:
        rounds = int(s.get("review_rounds") or 3)
        for rnd in range(rounds):
            review["rounds"] = rnd + 1
            for b0 in range(0, len(todo), 6):
                batch = todo[b0:b0 + 6]
                ctx.progress(62 + 14 * (rnd * 0.5 + 0.5 * b0 / max(1, len(todo))),
                             f"AI 看图审查（第 {rnd + 1} 轮）{b0 + 1}~{b0 + len(batch)}/{len(todo)}…")
                strips = await asyncio.gather(*(strip_jpeg(cfg, src, _review_times(ln)) for ln in batch))
                items = [{"id": ln.id, "text": ln.text, "image": img, "speaker": None,
                          "dialogue": _dialogue_at(prep.segments, ln.src_in, ln.src_out)}
                         for ln, img in zip(batch, strips) if img]
                if not items:
                    continue
                by_id = {r.get("id"): r for r in await writer.review_frames(items, cast) if isinstance(r, dict)}
                for ln in batch:
                    r = by_id.get(ln.id)
                    if not r:
                        continue
                    ok = r.get("verdict", "ok") != "mismatch"
                    ln.review.update({"verdict": "ok" if ok else "mismatch", "issue": "" if ok else (r.get("issue") or "content"),
                                      "seen": r.get("seen", ""), "round": rnd + 1})
                    review["checked"] += 1
            bad = [ln for ln in todo if ln.review.get("verdict") == "mismatch"]
            if rnd == 0:
                review["mismatch"] = len(bad)
            if not bad or rnd == rounds - 1:
                break
            # 1. another stretch of the events it tells
            ctx.progress(72, f"给 {len(bad)} 句对不上的解说在相关情节里找更合适的画面…")
            asks = []
            for ln in bad[:20]:
                starts = _alt_starts(ln, rows_by_id, lines, start, cutoff, prep.cuts)
                if not starts:
                    continue
                length = ln.audio_dur + GAP
                imgs = await asyncio.gather(*(strip_jpeg(cfg, src, [t + 0.12, t + length / 2, t + length - GAP - 0.12])
                                              for t in starts))
                cands = [{"key": "ABCD"[k], "image": img, "start": t,
                          "dialogue": _dialogue_at(prep.segments, t, t + length)}
                         for k, (t, img) in enumerate(zip(starts, imgs)) if img]
                if cands:
                    asks.append((ln, cands))
            for b0 in range(0, len(asks), 3):
                chunk = asks[b0:b0 + 3]
                picks = await writer.pick_footage([{"id": ln.id, "text": ln.text, "issue": ln.review.get("issue"),
                                                    "candidates": c} for ln, c in chunk], cast)
                for ln, cands in chunk:
                    key = str((picks.get(ln.id) or {}).get("pick") or "none").strip().upper()
                    hit = next((c for c in cands if c["key"] == key), None)
                    if hit:
                        ln.at = hit["start"]
                        ln.review.update({"verdict": "ok", "issue": "", "swapped": True,
                                          "seen": (picks.get(ln.id) or {}).get("seen", "")})
                        review["swapped"] += 1
            # 2. the line follows the picture
            # a line of the overview is a summary of the film: its picture is another stretch of what it tells, never a reason
            # to rewrite it
            # a line of the overview, or one that tells a must-tell event, is not written again to what the picture shows
            plot = {ln.id for ln in bad if any(rows_by_id.get(e, {}).get("importance", 0) >= 3 for e in ln.events)}
            still = [ln for ln in bad if ln.review.get("verdict") == "mismatch" and ln.role != "overview"
                     and (ln.id not in plot or ln.review.get("issue") in ("speaker", "subject"))]
            if still:
                ctx.progress(75, f"改写 {len(still)} 句与画面对不上的解说…")
                new = await writer.rewrite_mismatches([{"id": ln.id, "text": ln.text, "seen": ln.review.get("seen", ""),
                                                        "issue": ln.review.get("issue"),
                                                        "dialogue": _dialogue_at(prep.segments, ln.src_in, ln.src_out)}
                                                       for ln in still])
                for ln in still:
                    t = new.get(ln.id)
                    if (t and t.strip() != ln.text and TP.cn_len(t) >= MIN_LINE_CHARS and not VL.is_meta(t)
                            and review_guard.rewrite_ok(ln.text, t, ln.review.get("issue") != "subject")
                            and not names_lib.drops_name(ln.text, t, people)):
                        ln.review.setdefault("before", ln.text)
                        ln.text = t.strip()
                        review["rewritten"] += 1
            changed = [ln for ln in bad if ln.review.get("swapped") or ln.review.get("before")]
            subj = [ln for ln in still if ln.review.get("issue") == "subject" and ln.review.get("before") and ln.text != ln.review["before"]]
            if subj:   # the other lines of the same event often name the same wrong thing
                ev = {e for ln in subj for e in ln.events}
                sib = [ln for ln in lines if ln not in changed and ln.type != "quote" and not ln.orig and ln.role != "outro" and ev & set(ln.events)]
                try:
                    aligned = await writer.align_subject([{"before": ln.review["before"], "after": ln.text, "seen": ln.review.get("seen", "")}
                                                          for ln in subj], [{"id": ln.id, "text": ln.text} for ln in sib])
                except Exception as e:  # noqa: BLE001 - the lines as they are
                    aligned = {}
                    review["subject_error"] = str(e)[:200]
                for ln in sib:
                    t = aligned.get(ln.id)
                    if (t and t.strip() != ln.text and review_guard.rewrite_ok(ln.text, t, False)
                            and not names_lib.drops_name(ln.text, t, people)):
                        ln.review.setdefault("before", ln.text)
                        ln.text = t.strip()
                        review["rewritten"] += 1
                        review["subject_aligned"] = review.get("subject_aligned", 0) + 1
                        changed.append(ln)
            if not changed:
                break
            await asyncio.gather(*(synth(ln, len(changed)) for ln in changed))
            _assign_windows(lines, prep.cuts, start, cutoff, s["fast_cut"])
            todo = changed
            for ln in changed:
                ln.review.pop("verdict", None)
    except Exception as e:  # noqa: BLE001 - the review is best effort
        review["error"] = str(e)[:200]
    review["unresolved"] = [{"id": ln.id, "text": ln.text, "issue": ln.review.get("issue"), "seen": ln.review.get("seen")}
                            for ln in lines if ln.review.get("verdict") == "mismatch" and ln.role != "overview"]


async def _read_back(ctx: TaskContext, cfg: Config, writer: ThemeWriter, lines: list[Line], names: list[str], synth,
                     stats: dict[str, Any], prep: Prep, s: dict[str, Any], vc=None) -> None:
    """Whisper listens to every line; a line the voice really read wrong is written another way and voiced again.
    vc: the background voice converter, held while Whisper has the GPU (two GPU jobs together are far slower than in turn)."""
    try:
        ctx.progress(78, f"配音回听：用 Whisper 把 {len(lines)} 句配音再听一遍…")
        model = cfg.get("asr", "local_model")
        if vc is not None:
            await vc.pause()
        try:
            results = await narration_asr(cfg, [(ln.id, ln.audio, ln.text) for ln in lines], names, model)
        finally:
            if vc is not None:
                vc.resume()
        by_id = {r["id"]: r for r in results}
        for ln in lines:
            if ln.id in by_id:
                ln.asr.update(by_id[ln.id])
        stats["checked"] = len(results)
        flagged = [ln for ln in lines if ln.asr.get("flagged")]
        stats["flagged"] = len(flagged)
        if not flagged:
            return
        fixes = await writer.fix_pronunciation([{"id": ln.id, "text": ln.text, "heard": ln.asr.get("heard", ""),
                                                 "why": ln.asr.get("why", [])} for ln in flagged])
        kept = {ln.id: fixes[ln.id] for ln in flagged if ln.id in fixes and keeps_names(ln.text, fixes[ln.id], names)}
        stats["name_guard"] = len(fixes) - len(kept)   # rewrites that changed a name
        fixes = kept
        changed = []
        for ln in flagged:
            if ln.id not in fixes:
                ln.asr["flagged"] = False
                ln.asr["judged"] = "asr_error"
            elif fixes[ln.id] != ln.text:
                ln.asr["before"] = ln.text
                ln.text = fixes[ln.id]
                changed.append(ln)
        stats["misread"] = len(changed)
        await asyncio.gather(*(synth(ln, max(1, len(changed))) for ln in changed))
        for ln in changed:
            ln.asr["flagged"] = False
        stats["unresolved"] = [{"id": ln.id, "text": ln.text, "heard": ln.asr.get("heard")} for ln in lines if ln.asr.get("flagged")]
    except Exception as e:  # noqa: BLE001 - the read-back is advisory
        stats["error"] = str(e)[:200]


# ======================================================================================================== timeline

async def _build(ctx: TaskContext, cfg: Config, sc: ShotcutClient, s: dict[str, Any], src: Path, tdir: Path, lines: list[Line],
                 frames: list[list[int]], pos_frames: list[int], proxies: dict[tuple[int, int], str], fps: float, W: int,
                 H: int, beats: list[dict[str, Any]], theme: dict[str, Any], payload: dict[str, Any],
                 acts_by_beat: dict[str, int], mood_by_beat: dict[str, str], report: dict[str, Any], title: str) -> dict[str, Any]:
    from ..pipelines import export_result, subtitle_style

    def clip_for(i: int, j: int, position: int) -> dict[str, Any]:
        start_sec, _d = lines[i].pieces[j]
        n = frames[i][j]
        if (i, j) in proxies:
            return {"path": proxies[(i, j)], "in": 0, "out": n, "position": position}
        f0 = int(round(start_sec * fps))
        return {"path": str(src), "in": f0, "out": f0 + n, "position": position}

    await sc.call("project.new", force=True, profile={"width": W, "height": H, "fps": fps})
    first = clip_for(0, 0, 0)
    first_clip = await sc.call("timeline.insert", path=first["path"], in_sec=first["in"] / fps, out_sec=first["out"] / fps)
    pinfo = await sc.call("project.info")
    pfps = float(pinfo["profile"]["fps"])
    if abs(pfps - fps) > 0.01:
        fps = pfps
    PLACE_CHUNK = 60
    pos = 0
    layout: list[tuple[Line, int, int]] = []
    clips = []
    for i, ln in enumerate(lines):
        layout.append((ln, pos, pos_frames[i]))
        off = 0
        for j in range(len(ln.pieces)):
            if not (i == 0 and j == 0):
                clips.append(clip_for(i, j, pos + off))
            off += frames[i][j]
        pos += pos_frames[i]
    total_frames = pos
    v_track = first_clip["track"]
    for i in range(0, len(clips), PLACE_CHUNK):
        await sc.call("timeline.place_clips", track=v_track, clips=clips[i:i + PLACE_CHUNK], label="AI 主题解说：画面")

    state = await sc.call("timeline.state", blanks=False, verbose=False)
    audio_tracks = [t["index"] for t in state["tracks"] if t["type"] == "audio"]
    while len(audio_tracks) < 3:
        await sc.call("timeline.add_track", type="audio")
        state = await sc.call("timeline.state", blanks=False, verbose=False)
        audio_tracks = [t["index"] for t in state["tracks"] if t["type"] == "audio"]
    v_track = next(t["index"] for t in state["tracks"] if t["type"] == "video" and t["clips"])
    a_narr, a_orig, a_bgm = audio_tracks[:3]
    for idx, name in ((v_track, "画面"), (a_narr, "解说"), (a_orig, "原声"), (a_bgm, "配乐")):
        await sc.call("timeline.track", track=idx, name=name)
    await sc.call("timeline.track", track=v_track, mute=True)

    def fr(sec: float) -> int:
        return int(round(sec * fps))

    narr_clips = [{"path": ln.audio, "in": 0, "out": max(1, fr(ln.audio_dur)), "position": p}
                  for (ln, p, _n) in layout if not ln.orig]
    for i in range(0, len(narr_clips), PLACE_CHUNK):
        await sc.call("timeline.place_clips", track=a_narr, clips=narr_clips[i:i + PLACE_CHUNK], label="AI 主题解说：配音")

    # the film's own sound for the quotes: level matched to the narrator's voice
    orig_sound: dict[str, tuple[Path, float]] = {}      # line id -> (file, start second) that the 原声 track plays
    orig_lines = [(ln, p, n) for (ln, p, n) in layout if ln.orig]
    if orig_lines:
        voiced = [ln for (ln, _p, _n) in layout if not ln.orig][:5]
        lvls = [lv for lv in await asyncio.gather(*(loudness(cfg, Path(ln.audio)) for ln in voiced)) if lv is not None]
        voice_lufs = sum(lvls) / len(lvls) if lvls else -18.0
        orig_clips = []
        # the film's own sound: a surround track is cut out as stereo with its center (the dialogue) kept, because the editor's
        # own down-mix leaves the center of a file with an unnamed channel layout out (origaudio.py); the level is measured
        # on what is played
        orig_audio = await origaudio_lib.OrigAudio(cfg, src, tdir).open()
        for ln, p, n in orig_lines:
            path, st = await orig_audio.clip(ln.id, ln.src_in, n / fps)
            orig_sound[ln.id] = (path, st)
            span = (ln.src_out - ln.src_in) if path == src else n / fps
            q = await loudness(cfg, path, st, span)
            top = PS.MAX_GAIN_DB if ln.orig.get("kind") == "scene" else 12.0
            ln.orig["gain_db"] = PS.match_gain(voice_lufs, q, await peak_db(cfg, path, st, span) if q is not None else None, top)
            f0 = fr(st)
            orig_clips.append({"path": str(path), "in": f0, "out": f0 + n, "position": p, "gain_db": ln.orig["gain_db"]})
        report["orig_audio"] = orig_audio.info()
        await sc.call("timeline.place_clips", track=a_orig, clips=orig_clips, label="AI 主题解说：原声")

    # music, one piece per act
    bgm_used = await _place_bgm(ctx, cfg, sc, s, tdir, layout, fps, total_frames, a_bgm, beats, theme, payload,
                                acts_by_beat, mood_by_beat, report, src, orig_sound)

    state = await sc.call("timeline.state", blanks=False, verbose=False)
    by_track = {t["index"]: t["clips"] for t in state["tracks"]}
    for idx in (v_track, a_bgm):
        cl = by_track.get(idx) or []
        if cl:
            await sc.call("timeline.fade", uuid=cl[-1]["uuid"], out_sec=min(FADE_OUT, cl[-1]["duration"]["sec"] / 2))
    if by_track.get(a_bgm):
        await sc.call("timeline.fade", uuid=by_track[a_bgm][0]["uuid"], in_sec=0.2)

    cues = []
    max_chars = float(cfg.get("asr", "max_line_chars") or 18)
    for (ln, p, _n) in layout:
        t0 = p / fps
        if ln.orig.get("kind") == "scene":   # the dialogue of a scene that plays by itself, at its own times
            cues += PS.timeline_cues(float(ln.orig["start"]), float(ln.orig["end"]), ln.orig.get("subs") or [], t0)
            continue
        cues += segments_to_cues([{"start": t0, "end": t0 + ln.audio_dur, "text": VL.strip_tags(ln.text)}], max_chars)
    srt = tdir / "commentary.srt"
    srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
    imported = await sc.call("subtitles.import", path=str(srt), name="解说字幕", language="chi")
    await sc.call("subtitles.burn_in", name=imported["name"], **subtitle_style(cfg))

    marks = _markers(layout, fps) if s["markers"] else []
    if marks:
        await sc.call("markers.add", markers=marks, label="AI 主题解说：审查标记")
    report["markers"] = [{"text": m["text"], "start_sec": round(m["start"] / fps, 2)} for m in marks]

    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60] or src.stem
    project = tdir / f"{safe}-主题解说.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)
    video: str | None = None
    export_line = "时间线上可以直接修改；满意后用 AI > 快速导出 MP4。"
    if s["export"]:
        ctx.progress(93, "导出成片 MP4…")
        video, line = await export_result(ctx, sc, output_video(src), 93, 99.5, cfg)
        export_line = line + ("\n改了时间线后要重新导出（AI > 快速导出 MP4）。" if video else "")
    return {"project": str(project), "video": video, "duration_sec": round(total_frames / fps, 1), "bgm": bgm_used,
            "export_line": export_line}


MARKER_PREFIX = "AI审查"


def _markers(layout: list[tuple[Line, int, int]], fps: float) -> list[dict[str, Any]]:
    out = []
    for (ln, p, n) in layout:
        if ln.orig.get("kind") == "scene":
            out.append({"start": p, "end": max(p, p + n - 1), "color": "#43a047",
                        "text": f"{MARKER_PREFIX}·留白｜{ln.id} {PS.marker_text(ln.orig)}"[:180]})
            continue
        if ln.review.get("verdict") == "mismatch":
            out.append({"start": p, "end": max(p, p + n - 1), "color": "#e53935",
                        "text": f"{MARKER_PREFIX}·画面｜{ln.id} 画面和解说对不上：{ln.review.get('seen', '')} ｜ {ln.text}"[:180]})
        if ln.asr.get("flagged"):
            out.append({"start": p, "end": max(p, p + n - 1), "color": "#fb8c00",
                        "text": f"{MARKER_PREFIX}·读音｜{ln.id} 配音听成「{ln.asr.get('heard', '')}」｜ {ln.text}"[:180]})
        pr = ln.review.get("proofread")
        if pr:
            out.append({"start": p, "end": max(p, p + n - 1), "color": "#00897b",
                        "text": f"{MARKER_PREFIX}·校对｜{ln.id} 通读改了：{pr.get('before', '')} → {ln.text} ｜ {pr.get('problem', '')}"
                                f"（依据 {pr.get('evidence', '')}）"[:180]})
    return out


async def _place_bgm(ctx: TaskContext, cfg: Config, sc: ShotcutClient, s: dict[str, Any], tdir: Path,
                     layout: list[tuple[Line, int, int]], fps: float, total_frames: int, a_bgm: int,
                     beats: list[dict[str, Any]], theme: dict[str, Any], payload: dict[str, Any],
                     acts_by_beat: dict[str, int], mood_by_beat: dict[str, str], report: dict[str, Any],
                     src: Path, orig_sound: dict[str, tuple[Path, float]] | None = None) -> list[str]:
    if s["bgm_mode"] == "none":
        return []

    def fr(sec: float) -> int:
        return int(round(sec * fps))

    act_ids = sorted({ln.act for (ln, _p, _n) in layout})
    sample = [ln for (ln, _p, _n) in layout if not ln.orig][:5]
    lvls = [lv for lv in await asyncio.gather(*(loudness(cfg, Path(ln.audio)) for ln in sample)) if lv is not None]
    voice_lufs = sum(lvls) / len(lvls) if lvls else -18.0
    if s["bgm_mode"] == "files" and s["bgm_files"]:
        files = [f for f in s["bgm_files"] if Path(f).is_file()]
        picks = [{"path": files[i % len(files)], "title": Path(files[i % len(files)]).stem} for i in range(len(act_ids))] if files else []
    else:
        tracks_lib = bgm_lib.library_tracks(cfg, s["bgm_library"])
        report["bgm_source"] = {"folder": s["bgm_library"] or str(cfg.get("commentary", "bgm_library") or ""),
                                "tracks": len(tracks_lib)}
        moods = []
        for a in act_ids:
            beat_ids = [b["id"] for b in beats if acts_by_beat.get(b["id"]) == a]
            mood = next((mood_by_beat[b] for b in beat_ids if mood_by_beat.get(b)), "") or "、".join(theme.get("mood") or []) or "温情"
            moods.append(mood)
        picks = bgm_lib.pick_for_acts(tracks_lib, moods, payload.get("genre") or []) if tracks_lib else []
    gap = float(cfg.get("commentary", "bgm_gap_db") or mix_lib.TARGET_GAP)
    ctx.progress(90, "实测混音：测量解说和配乐的电平…")
    voice_tl = mix_lib.Timeline(total_frames / fps)
    sem_env = asyncio.Semaphore(6)

    async def voice_env(ln: Line, p: int, n: int) -> None:
        async with sem_env:
            if ln.orig:
                qp, qs = (orig_sound or {}).get(ln.id, (src, ln.src_in))
                env = await mix_lib.envelope(cfg, qp, qs, n / fps)
            else:
                env = await mix_lib.envelope(cfg, Path(ln.audio), 0.0, ln.audio_dur)
        voice_tl.add_voice(p / fps, env, float(ln.orig.get("gain_db", 0.0)) if ln.orig else 0.0, quote=bool(ln.orig))
    await asyncio.gather(*(voice_env(ln, p, n) for (ln, p, n) in layout))
    quote_spans = [(p, p + n) for (ln, p, n) in layout if ln.orig]
    play_spans = [(p, p + n) for (ln, p, n) in layout if ln.orig.get("kind") == "scene"]   # the music is off under these
    bgm_clips: list[dict[str, Any]] = []
    mix_report: list[dict[str, Any]] = []
    used: list[str] = []
    for act_no, pick in zip(act_ids, picks):
        if not pick:
            continue
        try:
            path = await mix_lib.level_bgm(cfg, Path(pick["path"]), tdir / "bgm")
        except RuntimeError as e:
            report.setdefault("mix_errors", []).append(str(e)[:160])
            path = Path(pick["path"])
        meta_b = await probe(cfg, path)
        blen = fr(meta_b["duration"])
        if blen < fr(5):
            continue
        span = [(p, n) for (ln, p, n) in layout if ln.act == act_no]
        a0, a1 = span[0][0], span[-1][0] + span[-1][1]
        file_env = await mix_lib.envelope(cfg, path, 0.0, min(meta_b["duration"], (a1 - a0) / fps + 1.0))
        bgm_slots = [-120.0] * len(voice_tl.voice)
        s0, s1 = int(round(a0 / fps / mix_lib.STEP)), int(round(a1 / fps / mix_lib.STEP))
        for i in range(s0, min(s1, len(bgm_slots))):
            if file_env:
                bgm_slots[i] = file_env[(i - s0) % len(file_env)]
        windows = mix_lib.gap_windows(voice_tl, bgm_slots, s0, s1)
        lv = await loudness(cfg, path, 0, min(90.0, meta_b["duration"]))
        fallback = max(-40.0, min(6.0, voice_lufs - gap - (lv if lv is not None else -16.0)))
        plan = mix_lib.plan_gain(windows, fallback, target=gap)
        duck = mix_lib.quote_duck(windows, plan["gain"]) if quote_spans else 0.0
        mix_report.append({"act": act_no, "title": pick["title"], "duck_db": duck, **plan})
        # cut points: the act's ends, the file's loop points, and the edges of the film's own sound (the music goes down there)
        pts_set = {a0, a1, *[a0 + blen * k for k in range(1, (a1 - a0) // blen + 1) if a0 + blen * k < a1]}
        for qa, qb in quote_spans:
            pts_set.update(x for x in (qa, qb) if a0 < x < a1)
        pts = sorted(pts_set)
        for x, y in zip(pts, pts[1:]):
            off = (x - a0) % blen
            ducked = any(qa <= x < qb for qa, qb in quote_spans)
            off_air = any(qa <= x < qb for qa, qb in play_spans)
            bgm_clips.append({"path": str(path), "in": off, "out": off + (y - x), "position": x,
                              "gain_db": round(plan["gain"] - (PS.DUCK_DB if off_air else duck if ducked else 0.0), 1)})
        used.append(f"第{act_no}幕：{pick['title']}")
    report["mix"] = mix_report
    if bgm_clips:
        await sc.call("timeline.place_clips", track=a_bgm, clips=bgm_clips, label="AI 主题解说：配乐")
    return used
