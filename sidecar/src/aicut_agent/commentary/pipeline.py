"""One-click commentary: source video -> narrated, subtitled, scored AICut timeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..ai import tts
from ..ai.asr import transcribe_local
from ..ai.audio import wav_duration
from ..ai.voiceconv import VoiceConverter
from ..client import ShotcutClient
from ..pipelines import export_failed_line, export_result, start_export
from .. import usage as usage_lib
from ..config import Config
from ..subtitles import segments_to_cues, to_srt
from ..tasks import TaskContext
from . import bgm as bgm_lib
from . import clarity as clarity_lib
from . import origaudio as origaudio_lib
from . import closing as closing_lib
from . import coverage as coverage_lib
from . import repeats as repeats_lib
from . import facts as facts_lib
from . import castphotos as castphotos_lib
from . import faces as faces_lib
from . import names as names_lib
from . import posters as posters_lib
from . import proofread as proofread_lib
from . import softsubs as softsubs_lib
from . import review_guard
from . import tuning
from .timing import Stages
from .transcript_fix import split_bridged
from . import dialogue as dialogue_lib
from . import episode as episode_lib
from . import hardsub as hardsub_lib
from . import subocr as subocr_lib
from . import video as video_lib
from . import mix as mix_lib
from . import playscene as PS
from . import story as story_lib
from .checks import keeps_names, narration_asr, snap_window, speaker_claim, verify_quotes
from .media import frame_jpeg, loudness, peak_db, probe, shot_cuts, strip_jpeg
from .resolve import find_anchor, find_anchor_between, sentence_end
from .scenes import build_scenes, build_tokens, hms, scene_text

log = logging.getLogger("aicut.commentary.pipeline")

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
    role: str = ""               # hook | outro | recap | explain | ""
    # explain: a line that tells something about the story (a rule, who someone is, whose confession this is, why the
    # evidence matters) instead of what the picture shows. Its picture only has to be about the same subject, so the
    # picture checks do not rewrite it and the "picture is behind the dialogue" repairs do not drop it.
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
    source: str = ""             # picture from another file (previous episode); "" = this source
    asr: dict[str, Any] = field(default_factory=dict)
    pin: float | None = None     # picture start chosen by the footage swap (overrides the anchor)
    # play: a play-through scene (playscene.py): kind "quote" with a stretch of 15~40 s that plays by itself, no narrator;
    # `text` is empty, the dialogue is in `subs` ({start, end, text} in the film's own clock)
    play: bool = False
    subs: list[dict[str, Any]] = field(default_factory=list)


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
        "bgm_library": str((p.get("bgm") or {}).get("library") or "").strip().strip('"'),   # folder chosen for this film
        "hook_style": p.get("hook_style") or "auto",
        "hook_note": p.get("hook_note", ""),
        "ending_style": p.get("ending_style") or "auto",
        "ending_note": p.get("ending_note", ""),
        "extra": p.get("extra", ""),
        "finale": bool(p.get("finale", kind == "film")),
        "visual_review": bool(p.get("visual_review", cfg.get("commentary", "visual_review"))),
        # describe the dialogue-free stretches with the vision model, so picture-only plot is not lost
        "visual_gaps": bool(p.get("visual_gaps", True)),
        # the story ledger (commentary/story.py): the whole story as a chain of events, built before the narration;
        # story_only returns it as text for the user to read / edit, story_text is that text coming back edited
        "story_ledger": bool(p.get("story_ledger", True)),
        "story_only": bool(p.get("story_only", False)),
        # the whole film read in one request before the event chain (commentary/storyline.py)
        "storyline": bool(p.get("storyline", True)),
        # the video model (commentary/video.py) for the long wordless sequences, sudden events, gaps in the chain and
        # claims of a death; off = the old way, stills only. None = the setting 一键解说 > 用视频模型看画面
        "video_model": video_lib.enabled(cfg, p.get("video_model")),
        # the hard subtitles read as text next to the transcript (commentary/subocr.py); off = the transcript alone
        "subtitle_ocr": subocr_lib.enabled(cfg, p.get("subtitle_ocr")),
        # after the run: let a model that only reads the narration answer questions about the story (report only).
        # Off by default (about 6 more requests per run); also available as `python -m aicut_agent.commentary.comprehension`
        "comprehension": bool(p.get("comprehension", False)),
        # the finished narration read once more against the whole film (commentary/proofread.py); wrong lines are rewritten
        "proofread": proofread_lib.enabled(cfg, p.get("proofread")),
        # 电影深度解说 and 剧集解说 (commentary/clarity.py): time-line and story-line bridges, the first-time viewer's questions
        # answered (an episode: what the earlier episodes made clear is known, facts.py), words about the material taken
        # out. Off = the narration as the writer wrote it
        "clarity": clarity_lib.enabled(cfg, p.get("clarity")),
        # commentary/repeats.py: a line that tells again what a line just before it told (or what the quote next to it says) is
        # taken out. Off = every line the steps wrote stays
        "dedupe": bool(p.get("dedupe", True)),
        # commentary/coverage.py: an important picture-only stretch with a must-tell event that no line shows gets a line
        # anchored on it (and a marker when there is none). Off = the lines as the writer anchored them
        "visual_coverage": bool(p.get("visual_coverage", True)),
        # the film's own text subtitles as the transcript when the file has them in the language of its sound
        "soft_subs": softsubs_lib.enabled(cfg, p.get("soft_subs")),
        "story_text": str(p.get("story_text") or ""),
        "quote_per_min": tuning.ratio(cfg, "quote_per_min", QUOTES_PER_MIN, 0.5, 6.0),
        "tts_concurrency": tuning.number(cfg, "tts_concurrency", 4),
        "check_concurrency": tuning.number(cfg, "check_concurrency", 4),
        "review_rounds": tuning.number(cfg, "review_rounds", 3, 1, 3),
        "hardsub": p.get("hardsub") or cfg.get("commentary", "hardsub") or "auto",
        "hardsub_band": p.get("hardsub_band"),  # optional manual [y0, y1] as fractions of the height
        "prev_source": (p.get("prev_source") or "").strip() if kind == "recap" else "",
        "excluded": episode_lib.parse_ranges(p.get("excluded")),
        # with a previous episode: find this episode's opening song / "previously on" by sound
        "auto_exclude": bool(p.get("auto_exclude", True)),
        "asr_check": bool(p.get("asr_check", cfg.get("commentary", "asr_check"))),
        "markers": bool(p.get("markers", True)),
        # play-through scenes (playscene.py): None = automatic, 0 = off, n = at most n
        **PS.settings(p, cfg),
        "force": bool(p.get("force", False)),
        # last step: render <source>-解说.mp4 next to the source
        "export": bool(p.get("export", True)),
        # the export goes on in the background and the task returns without waiting for it (episodes of a series: the next
        # episode is made while this one renders); the caller waits for the job in the result
        "export_async": bool(p.get("export_async", False)),
        # benchmark: stop after the read-back, before the timeline is built (what the model settings change ends there)
        "stop_before_build": bool(p.get("stop_before_build", False)),
        # series batch: characters of the earlier episodes, so names stay the same
        "series_cast": str(p.get("series_cast") or ""),
        # what the earlier episodes already made clear (facts.py: rules, identities, truths, motives); filled in from the file
        # next to the episodes when the episode is made. A caller can pass a text of its own
        "series_known": str(p.get("series_known") or ""),
        # 人脸识别认人 (faces.py) and the IMDb cast portraits (castphotos.py); imdb_id: the title when the search cannot find it
        "face_id": faces_lib.enabled(cfg, p.get("face_id")),
        "cast_photos": castphotos_lib.enabled(cfg, p.get("cast_photos")),
        "imdb_id": str(p.get("imdb_id") or "").strip(),
    }


def output_video(src: Path) -> Path:
    """Where the finished commentary of a source goes (next to it, so a series ends up in one folder)."""
    return src.parent / f"{src.stem}-解说.mp4"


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


async def _name_people(ctx: TaskContext, cfg: Config, s: dict[str, Any], src: Path, writer: Any, work: Path,
                       key: dict[str, Any], visuals: list[dict[str, Any]], storyline: dict[str, Any], cast_rows: str,
                       names: list[str], segments: list[dict[str, Any]], faces: "faces_lib.Faces | None",
                       bank: "faces_lib.FaceBank | None", photos: dict[str, Any], cast_reg: Any) -> dict[str, Any]:
    """After the storyline: the face clusters get their names (cast portraits, then the vision model with the crops), the face
    codes in the picture descriptions are resolved, and the appearance labels left are replaced by one text pass. The
    descriptions are changed in place; the result for the next episode's recap is saved as visual_gaps_named.json."""
    out: dict[str, Any] = {}
    series = s["kind"] == "recap"
    if faces is not None and s["cast_photos"] and cast_rows and (not photos.get("people")
                                                                 or any(not p.get("name") for p in photos["people"])):
        ctx.progress(30.85, "对照 IMDb 演员表和演员照认人…")
        own = src.parent.name if series else src.stem
        photos.update(await castphotos_lib.fetch(
            src.parent, writer, cfg, imdb_id=s["imdb_id"] or (str(cast_reg.imdb.get("id") or "") if cast_reg else ""),
            titles=[s["title"], own], cast_rows=cast_rows, names=names, series=series,
            title_for_guess=castphotos_lib.clean_title(s["title"] or own)))
        if cast_reg is not None and photos.get("imdb") and photos["imdb"] != cast_reg.imdb:
            cast_reg.imdb = photos["imdb"]
            cast_reg.save()
        out["cast_photos"] = photos.get("note")
    if faces is not None:
        if photos.get("people"):
            faces.name(faces_lib.best_names(faces.clusters, castphotos_lib.refs(photos), faces_lib.REF_SIM), "photo")

        async def ask() -> dict[str, Any]:
            ctx.progress(30.9, "看图认人：把认不出的人脸对照人物表…")
            st = await faces_lib.name_clusters(writer, faces, cast_rows, names, segments)
            return {"named": {cid: [n, faces.how.get(cid, "")] for cid, n in faces.named.items()}, "roles": faces.roles,
                    "stats": st}

        ckey = {**key, "v": 1, "cast": _hash(cast_rows), "n": len(faces.clusters),
                "pre": _hash(json.dumps(faces.named, sort_keys=True, ensure_ascii=False))}
        got = await _cached(work / "faces_named.json", ckey, ask) or {}
        for cid, (name, how) in (got.get("named") or {}).items():
            if cid in faces.by_id and name in names:
                faces.named.setdefault(cid, name)
                faces.how.setdefault(cid, how)
        faces.roles.update({k: v for k, v in (got.get("roles") or {}).items() if k not in faces.named})
        resolved = 0
        labels = {**faces.roles, **faces.named}
        for v in visuals:
            if names_lib.MARK.search(v.get("text", "")):
                v["text"] = names_lib.resolve_marks(v["text"], labels)
                resolved += 1
        out["faces"] = {**faces.stats(), "resolved": resolved, "asked": got.get("stats")}
        if bank is not None:
            learned = bank.learn(faces)
            if learned:
                bank.save()
                out["faces"]["banked"] = learned
    else:   # a description written without face tags can still carry a code from an older run
        for v in visuals:
            v["text"] = names_lib.strip_marks(v.get("text", ""))

    before = {v["id"]: v["text"] for v in visuals}

    async def relabel() -> dict[str, Any]:
        ctx.progress(30.95, "把画面描述里的“黑衣男子”“长发女子”换成人名或身份…")
        st = await names_lib.relabel(writer, visuals, cast_rows, names, segments, s["check_concurrency"])
        return {"stats": st, "texts": {v["id"]: v["text"] for v in visuals if v["text"] != before[v["id"]]}}

    if cast_rows.strip() and any(names_lib.LABEL.search(t) for t in before.values()):
        rkey = {**key, "v": 1, "vis": _hash(*before.values()), "cast": _hash(cast_rows)}
        got = await _cached(work / "relabel.json", rkey, relabel) or {}
        texts = got.get("texts") or {}
        for v in visuals:
            if v["id"] in texts and v["text"] == before[v["id"]]:
                v["text"] = texts[v["id"]]
        out["relabel"] = {**(got.get("stats") or {}), "applied": sum(1 for v in visuals if v["text"] != before[v["id"]])}
    try:
        (work / "visual_gaps_named.json").write_text(json.dumps(visuals, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return out


def _cps(rate: float) -> float:
    """Chinese characters per second for Azure neural voices (SOP: +22% ~ 5.2)."""
    return 4.3 * (1 + rate / 100.0)


def _hash(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


async def _transcript(ctx: TaskContext, cfg: Config, src: Path, work: Path, language: str,
                      lo: float, hi: float, soft: bool = False) -> dict[str, Any]:
    if soft:   # the film's own text subtitles (commentary/softsubs.py) instead of ten minutes of Whisper
        try:
            got = await softsubs_lib.load(cfg, src, language)
        except Exception as e:  # noqa: BLE001 - Whisper, as before
            log.info("soft subtitles not used: %s", e)
            got = None
        if got:
            info = got["soft_subs"]
            ctx.progress(hi, f"使用原片自带的文字字幕（第 {info['stream']} 轨{'，SDH' if info['sdh'] else ''}，{info['lines']} 句台词），不用 Whisper 转写")
            return got
    model = cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model")
    st = src.stat()
    cache = work / f"transcript-{model}-{language}.json"
    key = {"path": str(src), "size": st.st_size, "mtime": int(st.st_mtime)}
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("_key") == key and data.get("segments"):
            data["segments"], _ = split_bridged(data["segments"])
            ctx.progress(hi, f"使用已缓存的转写（{len(data['segments'])} 句台词）")
            return data

    def on_progress(p: float, msg: str) -> None:
        ctx.progress(-1 if p < 0 else lo + (hi - lo) * p / 100.0, "全片转写：" + msg)

    lang = None if language == "auto" else language
    data = await transcribe_local(cfg, src, lang, on_progress, word_timestamps=True, model=model)
    data["_key"] = key
    cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    data["segments"], _ = split_bridged(data["segments"])
    return data


def _plan_acts(outline: dict[str, Any], scene_ids: list[str], total_lines: int,
               durations: dict[str, float] | None = None) -> list[dict[str, Any]]:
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
    shares = _density_shares(outline, scene_ids, acts, durations)
    if shares:  # by how much story happens in each act (weighted plot points), a little by running time
        for a, sh in zip(acts, shares):
            a["lines"] = max(8, round(total_lines * sh))
        return acts
    planned = sum(int(a.get("lines") or 0) for a in acts) or 1
    for a in acts:
        a["lines"] = max(8, round(int(a.get("lines") or total_lines / len(acts)) * total_lines / planned))
    return acts


def _density_shares(outline: dict[str, Any], scene_ids: list[str], acts: list[dict[str, Any]],
                    durations: dict[str, float] | None) -> list[float] | None:
    """Share of the narration per act: 75% by the importance-weighted plot points in it, 25% by its
    running time. None when the outline has (almost) no plot points to go by."""
    pos = {sid: k for k, sid in enumerate(scene_ids)}
    ranges = [(pos[a["first_scene"]], pos[a["last_scene"]]) for a in acts]
    weight = [0.0] * len(acts)
    n = 0
    for e in outline.get("events") or []:
        if not isinstance(e, dict):
            continue
        idx = [pos[x] for x in e.get("scenes") or [] if x in pos]
        if not idx:
            continue
        try:
            imp = max(1.0, min(3.0, float(e.get("importance") or 2)))
        except (TypeError, ValueError):
            imp = 2.0
        first = min(idx)
        for k, (a, b) in enumerate(ranges):
            if a <= first <= b:
                weight[k] += imp
                n += 1
                break
    if n < 4 or sum(weight) <= 0:
        return None
    if durations:
        secs = [sum(durations.get(scene_ids[i], 0.0) for i in range(a, b + 1)) for a, b in ranges]
    else:
        secs = [float(b - a + 1) for a, b in ranges]
    ev = [w / sum(weight) for w in weight]
    tm = [x / (sum(secs) or 1) for x in secs]
    mix = [0.75 * e + 0.25 * t for e, t in zip(ev, tm)]
    floor = 0.08  # no act is skipped entirely
    mix = [max(floor, m) for m in mix]
    total = sum(mix)
    return [m / total for m in mix]


JUMP_AHEAD = 30.0   # seconds: a line this far ahead of the lines after it is out of order


def drop_forward_outliers(units: list[Unit], jump: float = JUMP_AHEAD) -> tuple[list[Unit], list[Unit]]:
    """Lines whose anchor lies far AHEAD of the lines that follow them (the writer anchored a 'story' line
    to a scene that comes much later, e.g. the opening-hook scene) are removed. Left in, one such line moves
    the picture cursor to the end of the film and every following line - anchored where the story really
    is - becomes 'more than 3 s behind the picture' and gets deleted by the re-anchoring step: an 8-minute
    episode came out with 23 of 106 lines.

    Opening-hook lines (they flash forward on purpose, and do not move the cursor) and lines on the previous
    episode are not looked at. The in-order lines are the longest non-decreasing run of anchors.
    Returns (kept units, dropped units)."""
    idx = [i for i, u in enumerate(units) if u.source == "" and u.role not in ("hook", "recap")
           and (u.kind == "narr" or u.kind == "quote")]
    a = [units[i].match_start for i in idx]
    n = len(a)
    if n < 4:
        return units, []
    # longest non-decreasing subsequence, with the chain recoverable
    tails: list[int] = []      # index (into a) of the smallest tail for each length
    prev = [-1] * n
    for i in range(n):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if a[tails[mid]] <= a[i]:
                lo = mid + 1
            else:
                hi = mid
        if lo > 0:
            prev[i] = tails[lo - 1]
        if lo == len(tails):
            tails.append(i)
        else:
            tails[lo] = i
    chain: set[int] = set()
    k = tails[-1]
    while k != -1:
        chain.add(k)
        k = prev[k]
    drop: set[int] = set()
    for pos in range(n):
        if pos in chain:
            continue
        nxt = next((a[q] for q in range(pos + 1, n) if q in chain), None)
        if nxt is not None and a[pos] > nxt + jump:
            drop.add(idx[pos])
    gone = [units[i] for i in sorted(drop)]
    return [u for i, u in enumerate(units) if i not in drop], gone


def _quote_budget_line(report: dict[str, Any]) -> str:
    qb = report.get("quote_budget") or {}
    if not qb:
        return ""
    return (f"原声插句：{report.get('quotes', 0)} 条（解说约 {qb['estimated_min']} 分钟，每分钟最多 {qb['per_min']:g} 条，名额 {qb['cap']}，"
            f"写稿时挑出 {qb['candidates']} 条候选）。\n")


def _short_warning(report: dict[str, Any], s: dict[str, Any]) -> str:
    """Say it when the commentary came out much shorter than asked, and why."""
    got, want = float(report.get("duration_sec") or 0), float(s.get("target_sec") or 0)
    if not want or got >= want * 0.7:
        return ""
    why = []
    dropped = (report.get("shift_repair") or {}).get("dropped") or 0
    if dropped:
        why.append(f"{dropped} 句因为落后画面太多被删掉")
    if report.get("out_of_order"):
        why.append(f"{len(report['out_of_order'])} 句顺序错乱被删掉")
    if report.get("unmatched"):
        why.append(f"{len(report['unmatched'])} 句没能对上原片台词")
    return (f"注意：成片只有 {got / 60:.1f} 分钟，比目标 {want / 60:.0f} 分钟短不少"
            f"（{'；'.join(why) if why else '原因见 report.json'}）。可以再生成一次，或把“成片时长”调大。\n")


def _clarity_line(report: dict[str, Any]) -> str:
    cl = report.get("clarity") or {}
    ms = report.get("meta_sweep") or {}
    bits = []
    if cl.get("bridges"):
        bits.append(f"{len(cl['bridges'])} 处时间线切换补了过渡句")
    if cl.get("explained"):
        bits.append(f"{len(cl['explained'])} 处观众可能看不懂的地方补了讲解句")
    if ms.get("fixed"):
        bits.append(f"{ms['fixed']} 句“旁白道出/画面显示”式的句子改成了直接讲事")
    left = len(ms.get("left") or [])
    if left:
        bits.append(f"仍有 {left} 句带这类说法没能改掉（见 report.json 的 meta_sweep）")
    return ("让观众看懂：" + "；".join(bits) + "。\n") if bits else ""


TAIL_UNTOLD_SEC = 15.0   # seconds before the cutoff that nothing (line, event, picture description) reaches


def _tail_untold(report: dict[str, Any], ledger: list[dict[str, Any]] | None, visuals: list[dict[str, Any]] | None,
                 last_speech: float, cutoff: float) -> float:
    """How many seconds before the end of the story nothing reaches: the last spoken line, the last event of the story
    chain and the last described picture are all earlier than that. A long stretch means a closing scene that nobody
    looked at or told. Written to report["story"]["tail_untold_sec"]."""
    reach = max([last_speech] + [float(e.get("start") or 0.0) for e in ledger or [] if isinstance(e, dict)]
                + [float(v.get("end") or 0.0) for v in visuals or [] if isinstance(v, dict)])
    gap = round(max(0.0, cutoff - reach), 1)
    report.setdefault("story", {})["tail_untold_sec"] = gap
    return gap


def _tail_untold_line(report: dict[str, Any]) -> str:
    gap = float((report.get("story") or {}).get("tail_untold_sec") or 0.0)
    if gap < TAIL_UNTOLD_SEC:
        return ""
    return (f"注意：片尾截止点之前的最后 {gap:.0f} 秒没有台词、事件，也没有画面描述，结尾可能有没讲到的画面，"
            f"建议看一下成片的最后一分钟（片尾判断见 report.json 的 story_end）。\n")


def _long_warning(report: dict[str, Any], s: dict[str, Any]) -> str:
    """Say it when what has to be told does not fit in the time asked for (the commentary then runs longer, or is hurried):
    the user can ask for more minutes instead of getting a story told in fragments."""
    want = float(s.get("target_sec") or 0) / 60
    got = float(report.get("duration_sec") or 0) / 60
    needs = float((report.get("story") or {}).get("needs_min") or 0)
    if not want:
        return ""
    if needs > want * 1.15:
        return (f"注意：这部片必须讲到的情节需要约 {needs:.0f} 分钟（目标 {want:.0f} 分钟，成片 {got:.1f} 分钟）。"
                f"时间不够时每个情节只能一两句带过，观众容易看不明白；建议把“成片时长”调到 {needs:.0f} 分钟以上。\n")
    if got > want * 1.2:
        return f"注意：成片 {got:.1f} 分钟，比目标 {want:.0f} 分钟长 {100 * (got / want - 1):.0f}%（必须讲到的情节较多）。\n"
    return ""


def _comprehension_line(report: dict[str, Any]) -> str:
    from . import comprehension as comp_lib

    c = report.get("comprehension") or {}
    if c.get("error"):
        return f"观众理解测试没能完成：{c['error'][:80]}\n"
    return comp_lib.summary_line(c)


def relax_verdict(role: str, verdict: str, issue: str) -> tuple[str, str]:
    """The picture review of an explain line (a line about the story, not about what the picture shows): the picture only
    has to be usable. A black frame / credits card / cover (issue "blank") still counts, another scene, another subject
    or another speaker does not."""
    if role == "explain" and issue != "blank":
        return "ok", ""
    return verdict, issue


def _dialogue_at(segments: list[dict[str, Any]], a: float, b: float) -> str:
    return " / ".join(s["text"].strip() + (f"〔字幕：{s['zh']}〕" if s.get("zh") else "")
                      for s in segments if s["end"] > a and s["start"] < b)[:200]


def _assign_windows(units: list[Unit], start: float, cutoff: float, cuts: list[float] | None = None,
                    excluded: list[tuple[float, float]] | None = None,
                    prev: "episode_lib.PrevEpisode | None" = None) -> int:
    """Source windows: narration plays over the anchor's moment; time only moves forward.
    Narration windows are nudged (<= 0.6 s) off hard cuts so no clip starts or ends with a
    few frames of another shot, and moved past excluded ranges; quotes are never moved.
    Lines on the previous episode (前情承接) use that file's own clock, cuts and cutoff.
    Returns how many windows were nudged off a cut."""
    cursor = start
    prev_cursor = 0.0
    snapped = 0
    # where the next unit with a fixed stretch of the film starts (a play-through scene, a quote of the opening hook), for
    # every unit: a narration line must not run into it (the same footage would be shown twice in a row)
    next_play: list[float | None] = [None] * len(units)
    ahead: float | None = None
    for k in range(len(units) - 1, -1, -1):
        next_play[k] = ahead
        if (units[k].play or (units[k].kind == "quote" and units[k].role == "hook")) and not units[k].source:
            ahead = max(start, units[k].match_start - 0.1)
    for k, u in enumerate(units):
        u.shift = 0.0
        if u.kind == "narr" and u.source and prev is not None:
            length = u.audio_dur + GAP
            t0 = max(prev_cursor, u.match_start - 0.25)
            if t0 + length > prev.cutoff - 0.3:
                t0 = max(0.0, prev.cutoff - 0.3 - length)
            s0 = snap_window(prev.cuts, t0, length, max(0.0, prev_cursor - 0.05), prev.cutoff - 0.3)
            snapped += s0 != t0
            u.src_in, u.src_out = s0, s0 + length
            prev_cursor = max(prev_cursor, u.src_out)
            continue
        if u.kind == "narr" and u.role == "outro" and u.pin is not None:
            # the closing words play over a highlight of the film (closing.py): anywhere, not in the film's order
            length = u.audio_dur + GAP
            t0 = min(max(u.pin, start), cutoff - 0.5 - length)
            if cuts:
                t0 = snap_window(cuts, t0, length, start, cutoff - 0.5)
            # not over a scene that plays by itself: the viewer would see its footage a second time (right after it if it
            # fits before the end of the story, else right before it)
            for p in (x for x in units if x.play and not x.source):
                a, b = p.match_start - 0.1, p.quote_end + 0.3
                if t0 < b and a < t0 + length:
                    t0 = b + 0.2 if b + 0.2 + length <= cutoff - 0.5 else max(start, a - length - 0.2)
            u.src_in, u.src_out = t0, t0 + length
            continue
        if u.kind == "narr" and u.pin is not None:
            # footage chosen by the swap step (already off cuts and in order); keep it
            length = u.audio_dur + GAP
            t0 = min(max(u.pin, cursor - 0.05 if u.role != "hook" else start), cutoff - 0.5 - length)
            u.src_in, u.src_out = t0, t0 + length
            if u.role != "hook":
                cursor = max(cursor, u.src_out)
            continue
        if u.kind == "narr":
            length = u.audio_dur + GAP
            t0 = max(start, u.match_start - 0.25)
            if u.role != "hook" and t0 < cursor - 0.05:
                u.shift = cursor - t0
                t0 = cursor
            if excluded:
                t0 = episode_lib.skip_excluded(t0, length, excluded)
            if t0 + length > cutoff - 0.5:
                t0 = max(start, cutoff - 0.5 - length)
            if cuts:
                lo = start if u.role == "hook" else max(start, cursor - 0.05)
                s = snap_window(cuts, t0, length, lo, cutoff - 0.5)
                if s != t0:
                    snapped += 1
                    t0 = s
            nxt = next_play[k]
            if nxt is not None and t0 < nxt < t0 + length:
                # the picture of this line would run into the stretch that plays by itself: start it earlier when the
                # picture before it is free
                earlier = nxt - 0.05 - length
                if earlier >= (start if u.role == "hook" else cursor - 0.05):
                    t0 = earlier
            u.src_in, u.src_out = t0, t0 + length
            if u.role != "hook":
                cursor = max(cursor, u.src_out)
        else:
            u.src_in = max(start, u.match_start - 0.1)
            u.src_out = min(cutoff - 0.5, u.quote_end + 0.3)
            if u.role != "hook":   # a quote of the opening hook flashes forward like the hook lines: the cursor stays
                cursor = max(cursor, u.src_out)
    return snapped


MAX_SWAPS = 30
SWAP_OFFSETS = (-2.5, 2.5, -5.0, 5.0, -8.0, 8.0)


def footage_candidates(units: list[Unit], idx: int, start: float, cutoff: float, cuts: list[float] | None,
                       excluded: list[tuple[float, float]] | None, max_n: int = 4) -> list[float]:
    """Other picture starts for units[idx] near its anchor: inside the gap between the windows of
    the lines before and after it (so the order of the film is kept), off excluded ranges and
    hard cuts, at least 1.2 s from the current window and from each other. Nearest first."""
    u = units[idx]
    length = u.src_out - u.src_in
    main = [x for x in units if not x.source and x.role != "hook"]
    lo = max([start] + [x.src_out for x in main if units.index(x) < idx])
    end_hi = min([cutoff - 0.5] + [x.src_in for x in main if units.index(x) > idx])
    out: list[float] = []
    for d in SWAP_OFFSETS:
        t = u.match_start - 0.25 + d
        if excluded:
            t = episode_lib.skip_excluded(t, length, excluded)
        if t < lo or t + length > end_hi:
            continue
        if cuts:
            t = snap_window(cuts, t, length, lo, end_hi)
            if t < lo - 1e-6 or t + length > end_hi + 1e-6:
                continue
        if abs(t - u.src_in) < 1.2 or any(abs(t - c) < 1.2 for c in out):
            continue
        out.append(round(t, 3))
        if len(out) >= max_n:
            break
    return out


# The film's own voice is stronger than the narrator's retelling of it: wherever a quoted line can be heard clearly, it is
# played as the film has it. A clip may be up to QUOTE_MAX_SEC long, two may be close in the film, and one narration line
# between them is enough.
QUOTE_MIN_SEC, QUOTE_MAX_SEC = 1.0, 14.0
QUOTE_GAP_HIGH, QUOTE_GAP = 5.0, 9.0     # seconds of film between two quotes (marked high / the others)
QUOTE_MIN_NARR = 1                       # narration lines between two quotes


QUOTES_PER_MIN = 2.0     # at most: about one quote for every 30 seconds of the commentary
QUOTES_CEILING = 60
# a plan counts 28 characters a line and a line is about 20: what the plan needs (needs_min) is about 1.2 times what comes out
# (episodes 1 to 6 of a series: 0.73 ... 0.98 of it, 0.84 on average)
NEEDS_TO_ACTUAL = 0.8


def _raise_acts(acts: list[dict[str, Any]], ledger: list[dict[str, Any]], scene_ids: list[str], play_events: set[str]) -> int:
    """Completeness comes before the target length: an act with many must-tell events gets as many lines as it takes (about
    1.15 per must-tell event, half a line per ordinary plot event), however long the film gets. -> how many acts were raised."""
    pos = {sid: k for k, sid in enumerate(scene_ids)}
    raised = 0
    for a in acts:
        lo, hi = pos[a["first_scene"]], pos[a["last_scene"]]
        mine = [e for e in ledger if e["scene"] in pos and lo <= pos[e["scene"]] <= hi and e["id"] not in play_events]
        need = -(-(23 * sum(1 for e in mine if e["importance"] >= 3)
                   + 10 * sum(1 for e in mine if e["importance"] == 2)) // 20)
        quota = story_lib.quotas(mine)   # a crowded stretch (the climax) needs more than one line per event
        need = max(need, -(-(21 * sum(quota.values()) + 10 * sum(1 for e in mine if e["importance"] == 2)) // 20))
        if need > a["lines"]:
            a["lines"], raised = need, raised + 1
    return raised


def _needs_minutes(acts: list[dict[str, Any]], play: list[dict[str, Any]], rate: float) -> float:
    """How long the planned narration is. A line of the narration is about 28 characters (the writers' limit) plus the pause
    after it: measured 5.6 s a line at the usual rate (210 lines of a film took 1171 s). The 19 characters the plan counts with
    are the plan's, not the lines'."""
    return (sum(int(a["lines"]) for a in acts) * (28 / _cps(rate) + 0.25) + PS.seconds_of(play)) / 60


def max_quotes_for(minutes: float, per_min: float = QUOTES_PER_MIN) -> int:
    """At most `per_min` quotes (原声插句) for every minute of the commentary: `minutes` is how long it really is, not the
    length that was asked for (a commentary asked to be 8 minutes that has 15, because the story needs them, has the quotes
    of 15: it had 16 for every episode before, the number of 8 minutes). What the writer offers and the checks let through
    decides how many there really are."""
    return max(10, min(QUOTES_CEILING, int(round(minutes * per_min))))


def estimate_minutes(units: list[Unit], play: list[dict[str, Any]] | None, rate: float) -> float:
    """How long the commentary will be, from its lines (the narration at the speed of the voice, a pause after each line, the
    scenes that play by themselves); the quotes are not in it. Within a few percent of what the finished episodes had."""
    narr = [u for u in units if u.kind != "quote" and not getattr(u, "play", False)]
    secs = sum(len(re.sub(r"\W", "", u.text)) / _cps(rate) + 0.25 for u in narr) + (PS.seconds_of(play) if play else 0.0)
    return secs / 60


def _gate_quotes(units: list[Unit], segments: list[dict[str, Any]], max_quotes: int) -> tuple[list[Unit], list[str]]:
    """SOP quote gate: length, clarity, spacing, budget by priority. Returns kept units + notes."""
    notes: list[str] = []
    cands = [u for u in units if u.kind == "quote"]
    order = {"high": 0, "normal": 1, "low": 2}
    accepted: list[Unit] = []
    for u in sorted(cands, key=lambda u: order.get(u.priority, 1)):
        length = u.quote_end + 0.3 - (u.match_start - 0.1)
        seg = next((s for s in segments if s["start"] <= u.match_start + 0.05 <= s["end"] + 0.05), None)
        if not QUOTE_MIN_SEC <= length <= QUOTE_MAX_SEC:
            notes.append(f"{u.id} 原声时长 {length:.1f}s 不在 {QUOTE_MIN_SEC:g}~{QUOTE_MAX_SEC:g} 秒")
            continue
        if seg and (seg.get("avg_logprob", 0) < -1.0 or seg.get("no_speech_prob", 0) > 0.6):
            notes.append(f"{u.id} 原声识别置信度低")
            continue
        gap = QUOTE_GAP_HIGH if u.priority == "high" else QUOTE_GAP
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
            if u.id not in keep_ids or narr_since < QUOTE_MIN_NARR or u.role == "outro":
                if u.id in keep_ids:
                    notes.append(f"{u.id} 与上一条原声之间解说太少")
                continue
            narr_since = 0
        else:
            narr_since += 1
        kept.append(u)
    return kept, notes


async def _plan_play(cfg: Config, s: dict[str, Any], writer, work: Path, key: dict[str, Any], language: str,
                     segments: list[dict[str, Any]], cuts: list[float], cutoff: float, ledger: list[dict[str, Any]],
                     outline: dict[str, Any], scenes: list[Any], report: dict[str, Any], n: int) -> list[dict[str, Any]]:
    """The scenes that play by themselves (playscene.py), cached next to the other work files."""
    info: dict[str, Any] = {"enabled": True, "wanted": n}
    report["play_scenes"] = info
    hook_scene = (outline.get("hook") or {}).get("scene")
    avoid = [(float(x.start), float(x.end)) for x in scenes if x.id == hook_scene] + list(s.get("excluded") or [])
    ckey = {**key, "v": 4, "n": n, "min": s["play_min_sec"], "max": s["play_max_sec"], "gap": s["play_gap_sec"],
            "lang": language, "start": s["start_sec"], "cutoff": round(cutoff, 1), "avoid": [list(a) for a in avoid],
            "events": _hash(*[f"{e['id']}:{e['start']:.0f}:{e['importance']}" for e in ledger])}
    try:
        max_chars = int(float(cfg.get("asr", "max_line_chars") or 18))
    except (KeyError, StopIteration, ValueError, TypeError):
        max_chars = 18

    async def make() -> dict[str, Any]:
        return await PS.plan(writer, ledger, segments, cuts, s["start_sec"], cutoff, n=n,
                             thesis=str(outline.get("theme") or ""), min_sec=s["play_min_sec"], max_sec=s["play_max_sec"],
                             min_gap=s["play_gap_sec"], avoid=avoid, max_chars=max_chars,
                             grab=lambda t: frame_jpeg(cfg, Path(s["source"]), t))
    try:
        res = await _cached(work / "playscenes.json", ckey, make) or {"scenes": [], "info": {}}
    except Exception as e:  # noqa: BLE001 - without them the commentary is made as before
        info["error"] = str(e)[:200]
        return []
    info.update(res.get("info") or {})
    info["scenes"] = PS.brief(res["scenes"])
    return res["scenes"]


def _drop_in_play(units: list[Unit], play: list[dict[str, Any]]) -> tuple[list[Unit], list[str]]:
    """Narration lines and quotes whose moment lies inside a scene that plays by itself are dropped (the film tells it
    itself); the hook, the recap and the closing words are kept, whatever picture they use. -> (units, dropped ids)."""
    dropped: list[str] = []
    kept: list[Unit] = []
    for u in units:
        if not (u.play or u.source or u.role in ("hook", "recap", "outro")):
            end = u.quote_end + 0.3 if u.kind == "quote" else u.match_start
            if PS.inside(u.match_start, play, 0.2) or (u.kind == "quote" and PS.overlaps(u.match_start - 0.1, end, play)):
                dropped.append(u.id)
                continue
        kept.append(u)
    return kept, dropped


def _insert_play(units: list[Unit], play: list[dict[str, Any]]) -> list[Unit]:
    """The scenes that play by themselves go into the line-up, in the film's order (after _gate_quotes, which would
    take them for quotes it did not choose)."""
    kept = list(units)
    for k, sc in enumerate(sorted(play, key=lambda s: float(s["start"])), 1):
        pos = next((i for i, u in enumerate(kept)
                    if u.role not in ("hook", "recap") and not u.source and u.match_start >= float(sc["start"])), len(kept))
        act = kept[pos - 1].act if pos else (kept[0].act if kept else 1)
        kept.insert(pos, Unit(id=f"p_{k:03d}", kind="quote", act=act, text="", anchor="", chapter="原声", priority="high",
                              match_start=float(sc["start"]) + 0.1, match_end=float(sc["end"]),
                              quote_end=float(sc["end"]) - 0.3, play=True, subs=list(sc.get("subs") or []),
                              review={"play": {k2: v for k2, v in sc.items() if k2 != "subs"}}))
    return kept


MARKER_PREFIX = "AI审查"
MARKER_COLORS = {"画面": "#e53935", "读音": "#fb8c00", "时间": "#fdd835", "对白": "#8e24aa", "配乐": "#1e88e5", "校对": "#00897b",
                 "留白": "#43a047"}


def _review_markers(layout: list[tuple[Unit, int, int]], fps: float, report: dict[str, Any],
                    s: dict[str, Any], names: list[str]) -> list[dict[str, Any]]:
    """Markers (frames) for what the checks left unresolved, one per problem."""
    def mark(kind: str, start: int, end: int, detail: str) -> dict[str, Any]:
        return {"start": start, "end": max(start, end - 1), "color": MARKER_COLORS[kind],
                "text": f"{MARKER_PREFIX}·{kind}｜{detail}"[:180]}

    issue_text = {"scene_jump": "念完前画面切到了下一场戏", "speaker": "说话人对不上", "blank": "黑场/字幕/遮挡",
                  "content": "画面和解说对不上", "subject": "解说里的主体和画面对不上"}
    out = []
    left = dialogue_lib.check([(u.id, u.text) for (u, _, _) in layout if u.kind == "narr"], names)["issues"]
    for (u, p, length) in layout:
        if u.play:
            out.append(mark("留白", p, p + length, PS.marker_text(u.review.get("play") or
                                                                   {"start": u.src_in, "end": u.src_out})))
            continue
        if u.review.get("verdict") == "mismatch":
            out.append(mark("画面", p, p + length, f"{u.id} {issue_text.get(u.review.get('issue'), '对不上')}："
                                                  f"{u.review.get('seen', '')} ｜ {u.text}"))
        if u.asr.get("flagged"):
            out.append(mark("读音", p, p + length, f"{u.id} 配音听成「{u.asr.get('heard', '')}」｜ {u.text}"))
        if u.kind == "narr" and u.role not in ("hook", "recap", "outro", "explain") and u.shift > 3:
            out.append(mark("时间", p, p + length, f"{u.id} 画面比台词晚 {u.shift:.0f} 秒 ｜ {u.text}"))
        if u.id in left:
            out.append(mark("对白", p, p + length, f"{u.id} “谁说/谁问”写法 ｜ {u.text}"))
        pr = u.review.get("proofread")
        if pr:
            out.append(mark("校对", p, p + length, f"{u.id} 通读改了：{pr.get('before', '')} → {u.text} ｜ {pr.get('problem', '')}"
                                                   f"（依据 {pr.get('evidence', '')}）"))
    for gap in (report.get("visual_gaps") or {}).get("uncovered") or []:
        # an important picture-only stretch that no line shows: marked where the film jumps over it
        hit = next(((p, length) for (u, p, length) in layout if not u.source and u.role != "outro"
                    and u.src_in >= gap["from"] - 0.01), None)
        if hit:
            out.append(mark("画面", hit[0], hit[0] + hit[1],
                            f"{gap['id']} 重要画面没有演出来：原片 {hms(gap['from'])}–{hms(gap['to'])} 被跳过"
                            f"（{'、'.join(gap.get('events') or []) or '突发'}）"))
    for m in report.get("mix") or []:
        if m.get("measured") and m.get("outside_share", 0) > 0.15:
            span = [(p, length) for (u, p, length) in layout if u.act == m["act"]]
            if span:
                out.append(mark("配乐", span[0][0], span[-1][0] + span[-1][1],
                                f"第{m['act']}幕 {int(m['outside_share'] * 100)}% 的时段配乐不在人声下 14~20 dB"))
    return out


def _extra_summary(report: dict[str, Any]) -> str:
    """Summary lines for read-back, dialogue rules, measured mix, recap and markers."""
    lines = []
    ps = report.get("play_scenes") or {}
    if ps.get("placed"):
        lines.append(f"高潮留白段：{ps['placed']} 处交给原片自己讲（共 {ps.get('seconds', 0)} 秒，带原声、配乐关掉、对白显示成字幕），"
                     "时间线上有绿色标记，可以拖边界。")
    elif ps.get("error"):
        lines.append(f"高潮留白段未能生成：{ps['error'][:80]}")
    elif ps.get("enabled") and not ps.get("scenes") and not ps.get("skipped"):
        lines.append("高潮留白段：没有找到合适的片段。")
    a = report.get("asr") or {}
    if a.get("checked"):
        lines.append(f"配音回听：{a['checked']} 句，初筛可疑 {a.get('flagged', 0)} 句（多为识别成繁体或同音字），"
                     f"大模型确认读错并重配 {a.get('misread', 0)} 句，仍可疑 {len(a.get('unresolved') or [])} 句。")
    elif a.get("error"):
        lines.append(f"配音回听未完成：{a['error'][:80]}")
    d = report.get("dialogue") or {}
    if d:
        b = d.get("before", {})
        line = f"对白写法：“谁说/谁问”句 {b.get('tagged', 0)} 句（{b.get('ratio', 0) * 100:.0f}%）"
        if d.get("issues"):
            af = d.get("after", {})
            line += f"，改写 {d.get('rewritten', 0)} 句后 {af.get('tagged', 0)} 句（{af.get('ratio', 0) * 100:.0f}%），剩余问题 {d.get('remaining', 0)} 处"
        lines.append(line + "。")
    pr = report.get("proofread") or {}
    if pr.get("checked"):
        lines.append(f"通读校对：读了 {pr['checked']} 句解说，找出 {pr.get('found', 0)} 处与全片素材矛盾或没有依据的说法，"
                     f"改写 {pr.get('fixed', 0)} 句（原句→新句都标在时间线上）。")
    elif pr.get("error"):
        lines.append(f"通读校对未完成：{pr['error'][:80]}")
    mx = [m for m in report.get("mix") or [] if m.get("measured")]
    if mx:
        parts = [f"第{m['act']}幕 增益 {m['gain']:+.1f} dB、中位差 {m['median_gap']:.0f} dB、越界 {int(m['outside_share'] * 100)}%"
                 for m in mx]
        lines.append("实测混音（配乐已整平，目标低于人声 14~20 dB）：" + "；".join(parts) + "。")
    rp = report.get("repeats") or {}
    if rp.get("dropped"):
        lines.append(f"重复检查：删掉 {len(rp['dropped'])} 句把前面刚讲过的事（或旁边原声说的话）又讲了一遍的解说"
                     f"（词面相同 {sum(1 for x in rp['dropped'] if x.get('by') == 'wording')} 句，大模型判定 "
                     f"{sum(1 for x in rp['dropped'] if x.get('by') == 'model')} 句）。")
    elif rp.get("error"):
        lines.append(f"重复检查未完成：{rp['error'][:80]}")
    vg = report.get("visual_gaps") or {}
    if vg.get("added"):
        lines.append(f"画面检查：{len(vg['added'])} 段重要的无对白画面原本没有被演出来，已补写 {len(vg['added'])} 句解说去讲它。")
    if vg.get("uncovered"):
        lines.append(f"画面检查：仍有 {len(vg['uncovered'])} 段重要的无对白画面被跳过，时间线上有标记。")
    r = report.get("recap")
    if r:
        lines.append(f"前情承接：{r['from_prev']} 句取自上一集结尾" + ("，1 句桥句" if r.get("bridge") else "") + "。")
    if report.get("excluded"):
        lines.append("排除区间：" + "、".join(f"{hms(x)}-{hms(y)}" for x, y in report["excluded"]) + "。")
    if report.get("auto_excluded"):
        from .intro import describe

        lines.append("对比上一集自动检测到并排除：" + describe(report["auto_excluded"]) + "。")
    marks = report.get("markers") or []
    if marks:
        lines.append(f"时间线上标记了 {len(marks)} 处待人工确认（“标记”面板里点击可跳转，文字以“{MARKER_PREFIX}”开头）。")
    return "".join(x + "\n" for x in lines)


@usage_lib.tracked("commentary")
async def make_commentary(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .writer import Writer  # needs LLM config only when actually used

    t_start = time.time()
    stages = Stages()
    s = _settings(params, cfg)
    src = Path(s["source"])
    if not src.is_file():
        raise RuntimeError(f"找不到原片：{src}")
    info = await sc.call("project.info")
    if info.get("modified") and not s["force"] and not s["story_only"]:
        raise RuntimeError("当前工程有未保存的修改。请先保存（或关闭）当前工程再生成解说，生成时会新建工程。")

    meta = await probe(cfg, src)
    if not meta["has_audio"]:
        raise RuntimeError("原片没有音轨，无法转写台词")
    work = src.parent / f"{src.stem}.aicut解说"
    (work / "tts").mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"settings": s, "source": meta}

    # One Chinese name per character for the whole series: the registry next to the episodes (or, the first time, the
    # dossiers of the episodes before this one) decides, whatever batch or single run this is
    from . import cast as cast_lib

    cast_reg: cast_lib.CastRegistry | None = None
    if s["kind"] == "recap":
        cast_reg = cast_lib.CastRegistry(src.parent / cast_lib.FILE)
        cast_reg.open(src)
        if cast_reg.people:
            s["series_cast"] = cast_reg.as_text()
            report["cast_registry"] = {"people": len(cast_reg.people), "path": str(cast_reg.path)}

    # What the earlier episodes already made clear: the facts file next to the episodes, like the names above
    facts_reg: facts_lib.FactsRegistry | None = None
    if s["kind"] == "recap" and s["clarity"]:
        facts_reg = facts_lib.FactsRegistry(src.parent / facts_lib.FILE)
        facts_reg.sync(src)
        if not s["series_known"]:
            s["series_known"] = facts_reg.as_text(src)
        if s["series_known"]:
            report["series_facts"] = {"known": len(facts_lib.known_texts(s["series_known"])), "path": str(facts_reg.path)}

    stages.mark("转写和镜头切点")
    # 1. Transcript + shot cuts (in parallel; both cached) ---------------------
    key = _source_key(src)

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

    want_faces = s["face_id"] and s["visual_gaps"] and not s["story_only"]
    tr, cuts, face_data = await asyncio.gather(
        _transcript(ctx, cfg, src, work, s["language"], 1, 30, s["soft_subs"]),
        _cached(work / "shots.json", key, detect_cuts),
        _cached(work / "faces.json", {**key, "v": 1, "step": faces_lib.STEP}, scan_faces) if want_faces else no_faces())
    cuts = sorted(cuts or [])
    faces = faces_lib.Faces(face_data) if face_data and face_data.get("clusters") else None
    if face_data and faces is None:
        report["faces"] = {"clusters": 0}
    if tr.get("soft_subs"):
        report["transcript"] = tr["soft_subs"]
    segments = [x for x in tr["segments"] if x["end"] > s["start_sec"]]
    if not segments:
        raise RuntimeError("没有识别到台词")
    writer = Writer(cfg)
    # official posters from IMDb, next to the video; runs beside everything below, so the run is not longer (a series: the
    # official poster of the series with its name and the episode written on it, made in finish())
    poster_task = None if s["story_only"] else posters_lib.start(
        src, s["title"], series=s["kind"] == "recap", writer=writer,
        imdb_id=s["imdb_id"] or (str(cast_reg.imdb.get("id") or "") if cast_reg is not None else ""))
    seer = video_lib.Seer(cfg, writer, src) if s["video_model"] else None
    last_speech = float(segments[-1]["end"])
    if s["cutoff_sec"]:
        cutoff = s["cutoff_sec"]
    else:
        # The story does not stop at the last spoken line: a closing scene told by picture and music comes before the
        # credits. Cutting at the last line threw the ending of every episode away.
        from . import ending as ending_lib

        async def find_end() -> dict[str, Any]:
            return await ending_lib.story_end(cfg, writer, src, last_speech, meta["duration"], cuts)
        ctx.progress(30, "检查最后一句台词之后还有没有剧情，找出片尾字幕从哪里开始…")
        try:
            end_info = await _cached(work / "ending.json", {**key, "v": 4, "last": round(last_speech, 1)}, find_end)
        except Exception as e:  # noqa: BLE001 - the last spoken line, as before
            end_info = {"cutoff": min(meta["duration"], last_speech + 2.0), "tail": 0.0, "error": str(e)[:200]}
        cutoff = float(end_info["cutoff"])
        report["story_end"] = end_info
    segments = [x for x in segments if x["start"] < cutoff]
    if s["prev_source"] and s["auto_exclude"] and Path(s["prev_source"]).is_file():
        from . import intro

        prev_file = Path(s["prev_source"])

        async def find_repeats() -> dict[str, Any]:
            return await intro.detect_repeats(cfg, src, prev_file)
        ctx.progress(30, "对比上一集的声音，检测片头曲和本集自带的前情提要…")
        try:
            rep = await _cached(work / "repeats.json", {**key, "prev": _source_key(prev_file), "v": 1}, find_repeats)
            found = [(float(a), float(b)) for a, b, _ in rep.get("ranges", [])]
            if found:
                report["auto_excluded"] = rep["ranges"]
                s["excluded"] = episode_lib.parse_ranges([*map(list, s["excluded"]), *map(list, found)])
        except RuntimeError as e:  # no local Python / numpy: keep the manual ranges
            report["auto_exclude_error"] = str(e)[:200]
    if s["excluded"]:
        segments = episode_lib.drop_excluded(segments, s["excluded"])
        report["excluded"] = s["excluded"]
        if not segments:
            raise RuntimeError("排除区间之外没有台词")
    tokens = build_tokens(segments)

    # previous episode's ending, for the 前情承接 opening
    prev: episode_lib.PrevEpisode | None = None
    if s["prev_source"]:
        prev_path = Path(s["prev_source"])
        if not prev_path.is_file():
            raise RuntimeError(f"找不到上一集：{prev_path}")
        prev = await episode_lib.load_prev(
            cfg, prev_path, cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model"),
            s["language"] if s["language"] != "auto" else tr.get("language"),
            lambda msg: ctx.progress(30, msg), writer=writer)
        report["prev_episode"] = {"path": str(prev_path), "scenes": len(prev.scenes),
                                  "tail_from": round(prev.segments[0]["start"], 1), "cutoff": round(prev.cutoff, 1)}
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

    stages.mark("读原片字幕")
    # 1a2. The subtitles on the picture read as text (subocr.py): off unless asked for, and only when hard subtitles were
    # found. They are attached to the transcript lines (field "zh") and the rest become Z items.
    subs: list[dict[str, Any]] = []
    speech: list[dict[str, Any]] = segments
    if s["subtitle_ocr"] and tr.get("soft_subs"):   # the dialogue is already the film's own subtitle track: nothing to read
        report["subtitle_ocr"] = {"skipped": "台词已取自原片自带的文字字幕轨"}
    elif s["subtitle_ocr"]:
        if band:
            ctx.progress(30.2, "读原片自带的中文字幕（OCR）…")
            try:
                ocr = await subocr_lib.run(cfg, writer, src, band, s["start_sec"], cutoff, work, key,
                                           lambda m: ctx.progress(30.2, m), segments, s["excluded"])
            except Exception as e:  # noqa: BLE001 - the transcript alone, as without the option
                ocr = None
                report["subtitle_ocr"] = {"error": str(e)[:200]}
            if ocr:
                subs, speech = ocr["subs"], ocr["marks"]
                report["subtitle_ocr"] = ocr["stats"]
        else:
            report["subtitle_ocr"] = {"skipped": "没有检测到原片自带字幕"}

    # 1a3. Who the faces are, as far as it is known before the film is read: the faces of the earlier episodes (the series
    # face bank) and the IMDb portraits of the cast mapped to the names of the registry (faces.py, castphotos.py) -----------
    bank: faces_lib.FaceBank | None = None
    photos: dict[str, Any] = {}
    if s["kind"] == "recap" and faces is not None:
        bank = faces_lib.FaceBank(src.parent / faces_lib.BANK_FILE).load()
        faces.name(faces_lib.best_names(faces.clusters, bank.refs(), faces_lib.BANK_SIM), "bank")
    if s["cast_photos"] and s["visual_gaps"] and cast_reg is not None and cast_reg.people:
        ctx.progress(30.4, "找 IMDb 上的演员表和演员照，用来认人…")
        photos = await castphotos_lib.fetch(
            src.parent, writer, cfg, imdb_id=s["imdb_id"] or str(cast_reg.imdb.get("id") or ""),
            titles=[s["title"], src.parent.name], cast_rows=cast_reg.as_text(), names=cast_reg.names(), series=True,
            title_for_guess=castphotos_lib.clean_title(s["title"] or src.parent.name))
        if photos.get("imdb") and photos["imdb"] != cast_reg.imdb:
            cast_reg.imdb = photos["imdb"]
            cast_reg.save()
        if faces is not None:
            faces.name(faces_lib.best_names(faces.clusters, castphotos_lib.refs(photos), faces_lib.REF_SIM), "photo")
    if photos.get("note"):
        report["cast_photos"] = photos["note"]

    stages.mark("看没有台词的画面")
    # 1b. What happens where nobody talks (the writer only reads dialogue) -------------
    visuals: list[dict[str, Any]] = []
    if s["visual_gaps"]:
        from . import visuals as visuals_lib

        gaps = visuals_lib.find_gaps(speech, s["start_sec"], cutoff, s["excluded"])
        if cuts:
            bursts = visuals_lib.find_action_bursts(cuts, speech, s["start_sec"], cutoff, existing_gaps=gaps)
            if bursts:
                gaps = sorted(gaps + bursts, key=lambda g: g[0])
        gaps = visuals_lib.add_climax_gaps(gaps, speech, s["start_sec"], cutoff, s["excluded"])
        climax = visuals_lib.climax_from(s["start_sec"], cutoff)

        portraits = castphotos_lib.portraits(photos) if faces is None else []
        vkey = {**key, "v": 9, "gaps": [list(g) for g in gaps], **({"video": 1} if seer else {}),
                **({"ocr": 1} if subs else {}),
                **({"faces": _hash(len(faces.clusters), json.dumps(faces.named, sort_keys=True, ensure_ascii=False))}
                   if faces is not None else {}),
                **({"portraits": _hash(*(n for n, _u in portraits))} if portraits else {})}
        partial_path = work / "visual_gaps_partial.json"
        vstats: dict[str, Any] = {}

        async def look() -> list[dict[str, Any]]:
            def prog(done: float, n: int) -> None:
                ctx.progress(30.5, f"看没有台词的 {n} 段画面（打斗、发现、离开……只靠画面交代的剧情）… {done * 100:.0f}%")
            known: list[dict[str, Any]] = []
            try:  # windows already described by an interrupted run of the same file: not asked again
                saved = json.loads(partial_path.read_text(encoding="utf-8"))
                if saved.get("_key") == vkey:
                    known = saved["value"]
            except (OSError, ValueError, KeyError):
                pass
            got = await visuals_lib.describe(cfg, Writer(cfg), src, gaps, s.get("series_cast", ""), prog, cuts=cuts,
                                             known=known, stats=vstats, segments=speech, seer=seer, climax_from=climax,
                                             faces=faces, portraits=portraits)
            if vstats.get("failed"):
                # Some windows were never described (network / API errors): keep what we have for the next run, but
                # do not cache it as the result - a cache with holes silently dropped the second half of an episode.
                partial_path.write_text(json.dumps({"_key": vkey, "value": got}, ensure_ascii=False), encoding="utf-8")
                return None
            partial_path.unlink(missing_ok=True)
            return got or None  # nothing described (vision model failed): not cached, retried next time
        if gaps:
            ctx.progress(30.5, f"看没有台词的 {len(gaps)} 段画面…")
            try:
                visuals = await _cached(work / "visual_gaps.json", vkey, look) or []
            except Exception as e:  # noqa: BLE001 - dialogue only, as before
                report["visual_gaps_error"] = str(e)[:200]
            failed = int(vstats.get("failed") or 0)
            if failed:
                total = int(vstats.get("windows") or 0)
                visuals = vstats.get("items") or visuals
                if failed > max(3, 0.03 * total):
                    # A script written without the pictures of a big part of the film invents what happens there
                    # (a car crash became a sniper shot): stop and let the next run continue from where this stopped.
                    raise RuntimeError(
                        f"没有台词的画面有 {failed}/{total} 段没能看完（多半是网络或大模型接口中断）。已保存进度，"
                        "网络恢复后重新运行会从断点继续，不会重看已经看完的部分。")
                report["visual_gaps_warning"] = f"{failed}/{total} 段画面没有看成功，这些位置的解说只靠台词"
        report["visual_gaps"] = {"stretches": len(gaps), "windows": int(vstats.get("windows") or len(visuals)),
                                 "described": len(visuals), "failed": int(vstats.get("failed") or 0),
                                 "reused": int(vstats.get("reused") or 0),
                                 "important": sum(1 for v in visuals if v.get("important")),
                                 "sudden": sum(1 for v in visuals if v.get("sudden"))}
    from . import visuals as _vl

    vis_by = _vl.for_scenes([*visuals, *subs], scenes) if (visuals or subs) else {}
    vis_map = {v["id"]: v for v in [*visuals, *subs]}
    (work / "scenes.txt").write_text(scene_text(scenes, segments, visuals=vis_by), encoding="utf-8")

    stages.mark("故事线")
    # 1b2. Storyline: the whole film read in one request -> people (one name each), how the film tells its story, the rules
    # the plot depends on, the complete story and the key points a viewer must understand. Everything after reads it ---
    from . import storyline as storyline_lib

    storyline: dict[str, Any] = {}
    if s["storyline"]:
        storyline = await storyline_lib.ensure(writer, work, key, scene_text(scenes, segments, visuals=vis_by),
                                               s.get("series_cast", ""), _cached, _hash, report,
                                               lambda msg: ctx.progress(30.8, msg), episode=s["kind"] == "recap",
                                               series_known=s["series_known"])
        if facts_reg is not None and storyline:   # this episode's rules, identities, truths and motives for the next ones
            report["series_facts"] = {**report.get("series_facts", {}), "added": facts_reg.add_episode(src, storyline)}
            facts_reg.save()
    storyline_text = storyline_lib.to_text(storyline)
    ledger_cast = "\n".join(x for x in (s.get("series_cast", ""), storyline_lib.cast_text(storyline)) if x)

    # 1b3. Names for the people of the picture descriptions, now that the film's people and their looks are known: the face
    # clusters get names (portraits, the vision model) and their codes are resolved; the appearance labels left get the names
    # by one text pass (names.py). The looks go into the series registry for the next episode --------------------------
    if visuals:
        stages.mark("认人")
        people_names = names_lib.cast_names(storyline.get("characters") or [],
                                            cast_reg.people if cast_reg is not None else [])
        report["names"] = await _name_people(ctx, cfg, s, src, writer, work, key, visuals, storyline, ledger_cast,
                                             people_names, speech, faces, bank, photos, cast_reg)
        vis_by = _vl.for_scenes([*visuals, *subs], scenes) if (visuals or subs) else {}
        vis_map = {v["id"]: v for v in [*visuals, *subs]}
        (work / "scenes.txt").write_text(scene_text(scenes, segments, visuals=vis_by), encoding="utf-8")
    if cast_reg is not None and storyline.get("characters"):
        got = cast_reg.update_looks(storyline["characters"], cast_lib._number(src.name))
        if got:
            cast_reg.save()
            report.setdefault("cast_registry", {})["looks"] = got

    stages.mark("事件链")
    # 1c. Story ledger: the whole story as a chain of events, jumps between neighbours looked at again in the footage --
    from . import story as story_lib

    ledger: list[dict[str, Any]] = []
    if s["story_ledger"]:
        if s["story_text"].strip():  # edited by the user
            ledger = story_lib.from_text(s["story_text"], scenes)
        else:
            scenes_blob = scene_text(scenes, segments, visuals=vis_by)

            async def make_ledger() -> list[dict[str, Any]] | None:
                def p1(done: float, n: int) -> None:
                    ctx.progress(31 + 1.2 * done, f"整理剧情事件链：通读 {n} 段场景…")

                def p2(done: float, n: int) -> None:
                    ctx.progress(32.2 + 0.6 * done, f"事件链里有 {n} 处衔接不上，回原片逐镜头看中间发生了什么…")
                evs = await story_lib.extract(writer, scenes, segments, vis_by, ledger_cast, p1,
                                              until=cutoff, storyline=storyline_text)
                if evs and cuts is not None:
                    report.setdefault("story", {})["bridged"] = await story_lib.bridge_gaps(
                        cfg, writer, src, evs, cuts, p2, seer=seer)
                if evs and storyline:  # what a viewer must understand joins the must-tell events
                    report.setdefault("story", {})["storyline_points"] = storyline_lib.merge_key_points(
                        evs, storyline, facts_lib.known_texts(s["series_known"]) or None)
                return (story_lib.finalize(evs, scenes, visuals, climax_from=_vl.climax_from(s["start_sec"], cutoff))
                        if evs else None)

            try:
                ctx.progress(31, "整理剧情事件链…")
                ledger = await _cached(work / "story.json",
                                       {**key, "v": 4, "scenes": _hash(scenes_blob),
                                        "storyline": _hash(storyline_text), **({"video": 1} if seer else {}),
                                        **({"known": _hash(s["series_known"])} if s["series_known"] else {})},
                                       make_ledger) or []
            except Exception as e:  # noqa: BLE001 - the dossier alone, as before
                if s["story_only"]:
                    raise
                ledger = []
                report.setdefault("story", {})["error"] = str(e)[:200]
        if ledger:
            (work / "story.txt").write_text(story_lib.to_text(ledger), encoding="utf-8")
        report.setdefault("story", {}).update({"events": len(ledger),
                                               "must_tell": sum(1 for e in ledger if e["importance"] >= 3),
                                               "gaps_flagged": sum(1 for e in ledger if e.get("gap"))})
    if s["story_only"]:
        if not ledger:
            raise RuntimeError("没能整理出剧情事件链。" + (report.get("story") or {}).get("error", ""))
        return {"story_text": story_lib.to_text(ledger), "events": len(ledger),
                "summary": f"剧情事件链：{len(ledger)} 个事件，其中必须讲到的 {report['story']['must_tell']} 个。"}

    # 1d. Time lines: which events are not the film's now (a memory, a told story). The order of the film stays; the writer
    # is told where the lines are and says so when the narration moves between them ------------------------------------
    eras: dict[str, str] = {}
    if s["clarity"] and ledger:
        eras = await clarity_lib.tag_eras(writer, ledger, ledger_cast, work, key, _cached, _hash, report)
        report["clarity"] = {"eras": len(eras)}
    # ... and, for an episode, the story lines that run side by side (the hero acts while the police investigate)
    threads: dict[str, str] = {}
    if s["clarity"] and s["kind"] == "recap" and ledger:
        threads = await clarity_lib.tag_threads(writer, ledger, ledger_cast, work, key, _cached, _hash, report)
        report.setdefault("clarity", {})["threads"] = sorted(set(threads.values()))

    stages.mark("大纲")
    # 2. Dossier + outline -----------------------------------------------------
    total_lines = max(20, round(s["target_sec"] * _cps(s["rate"]) * 0.85 / 19))
    ctx.progress(33, f"大模型通读全片 {len(scenes)} 个场景，整理人物、情节和四幕结构…")
    outline = await writer.outline(scene_text(scenes, segments, visuals=vis_by), s, total_lines, scene_ids,
                                   storyline=storyline_text)
    if s["title"]:
        outline["title"] = s["title"]
    if cast_reg is not None:
        # The model sometimes chooses another transliteration in spite of the list: characters that are the same person
        # (by their English name) get the registered name, also in the texts that already mention them
        chars = [c for c in outline.get("characters") or [] if isinstance(c, dict)]
        renamed = cast_reg.apply(chars)
        for old, new in renamed:
            outline = json.loads(json.dumps(outline, ensure_ascii=False).replace(old, new))
            for e in ledger:
                e["text"] = e["text"].replace(old, new)
        added = cast_reg.add([c for c in outline.get("characters") or [] if isinstance(c, dict)])
        cast_reg.save()
        report["cast_registry"] = {"people": len(cast_reg.people), "added": added, "renamed": renamed,
                                   "path": str(cast_reg.path)}
    # the names no rewrite below may swap for an appearance label ("姜在熙……" -> "短发伤者……", names.drops_name)
    guard_names = names_lib.cast_names(outline.get("characters") or [], storyline.get("characters") or [],
                                       cast_reg.people if cast_reg is not None else [])

    def keeps_people(old: str, new: str) -> bool:
        return not names_lib.drops_name(old, new, guard_names)

    report["name_guard"] = 0
    if ledger:  # the complete, ordered chain replaces the plot points the outline call listed itself
        outline["events"] = story_lib.for_writer(ledger)
    # the scenes that the film plays by itself (playscene.py): chosen now, so the narration is written around them
    play: list[dict[str, Any]] = []
    report["play_scenes"] = {"enabled": False}
    # a commentary that has to be longer than asked (the story needs it) gets scenes for its real length: the plan is worked
    # out once without scenes, only to know how long it will be
    asked_min = s["target_sec"] / 60
    if ledger and s["play_scenes"] is None:
        plan0 = _plan_acts(outline, scene_ids, total_lines, {x.id: x.end - x.start for x in scenes})
        _raise_acts(plan0, ledger, scene_ids, set())
        long_min = _needs_minutes(plan0, [], s["rate"]) * NEEDS_TO_ACTUAL
    else:
        long_min = 0.0
    n_play = PS.count_for(max(asked_min, long_min), s["play_scenes"])
    report.setdefault("story", {})["play_basis_min"] = round(max(asked_min, long_min), 1)
    if n_play and ledger:
        ctx.progress(33.5, f"挑 {n_play} 处交给原片自己讲的高潮（留白段）…")
        # speech (the transcript plus the OCR'd hard subtitles): a stretch Whisper did not hear but that
        # has subtitles is not wordless, and its lines become the subtitles of a play-through scene
        play = await _plan_play(cfg, s, writer, work, key, str(tr.get("language") or ""), speech, cuts, cutoff, ledger,
                                outline, scenes, report, n_play)
    elif n_play:
        report["play_scenes"] = {"enabled": True, "wanted": n_play, "skipped": "没有事件链"}
    play_events = PS.covered_events(ledger, play) if play else set()
    if play:
        total_lines = max(20, total_lines - int(round(PS.seconds_of(play) * _cps(s["rate"]) * 0.85 / 19)))
    if s["clarity"]:   # what clarity.py adds afterwards (explanation lines, time-line bridges) comes out of the plan
        reserve = clarity_lib.reserve_lines(total_lines)
        total_lines = max(20, total_lines - reserve)
        report.setdefault("clarity", {})["reserved_lines"] = reserve
    acts = _plan_acts(outline, scene_ids, total_lines, {x.id: x.end - x.start for x in scenes})
    if ledger:
        # Completeness comes before the target length: an act with many must-tell events gets as many lines as it takes
        # (about 1.15 per must-tell event, half a line per ordinary plot event), however long the film gets.
        raised = _raise_acts(acts, ledger, scene_ids, play_events)
        report.setdefault("story", {})["acts_raised"] = raised
        # how long the narration has to be to tell what must be told (the target is not raised: the user decides that)
        report["story"]["needs_min"] = round(_needs_minutes(acts, play, s["rate"]), 1)
    _tail_untold(report, ledger, visuals, last_speech, cutoff)   # (`visuals` is replaced by the timeline pieces further down)
    outline["acts"] = acts
    (work / "dossier.json").write_text(json.dumps(outline, ensure_ascii=False, indent=1), encoding="utf-8")

    # 3a. 前情承接 (non-first episodes): previous episode's ending + a bridge line ---------
    recap_units: list[Unit] = []
    if prev is not None:
        n_recap = 2 if s["target_sec"] <= 240 else 3 if s["target_sec"] <= 720 else 5
        ctx.progress(33, f"撰写前情承接（上一集结尾 {n_recap} 句 + 桥句）…")
        # the previous episode's own picture descriptions and events (with the names) next to its dialogue: its ending is
        # often told by picture alone, and the dialogue gave the recap nothing to say who was in it
        report.setdefault("recap", {})["prev_results"] = {"visuals": len(prev.visuals), "events": len(prev.events)}
        lines = await writer.recap_lines(prev.text(),
                                         scene_text(scenes, segments, set(scene_ids[:3]), visuals=vis_by), outline, n_recap, s)
        for ln in lines:
            from_prev = ln.get("source") != "current"
            m = (find_anchor(ln["anchor"], prev.tokens, prev.segments, prev.scenes, ln.get("scene")) if from_prev
                 else find_anchor(ln["anchor"], tokens, segments, scenes, ln.get("scene")))
            if m is None:
                continue
            recap_units.append(Unit(id=f"r_{len(recap_units) + 1:03d}", kind="narr", act=1, text=ln["text"].strip(),
                                    anchor=ln["anchor"], scene=ln.get("scene"), chapter="前情承接", role="recap",
                                    match_start=m.start, match_end=m.end, source=str(prev.path) if from_prev else ""))
        # SOP: the bridge (this episode's picture) is the last recap line; all others come from prev
        prev_lines = [u for u in recap_units if u.source]
        bridge = [u for u in recap_units if not u.source][-1:]
        recap_units = prev_lines + bridge
        report["recap"].update({"lines": len(recap_units), "from_prev": len(prev_lines), "bridge": bool(bridge),
                                "written": len(lines)})
        if not prev_lines:
            recap_units = []  # nothing anchored on the previous episode: fall back to a normal hook

    stages.mark("写解说")
    # 3. Scene-First lines per act ------------------------------------------
    raw: list[dict[str, Any]] = []
    prev_tail: list[str] = [u.text for u in recap_units][-3:]
    for i, act in enumerate(acts):
        ctx.progress(34 + 14 * i / len(acts), f"撰写第 {act['act']} 幕《{act.get('title', '')}》约 {act['lines']} 句…")
        ids = set(scene_ids[scene_ids.index(act["first_scene"]):scene_ids.index(act["last_scene"]) + 1])
        if i == 0 and not recap_units and (outline.get("hook") or {}).get("scene") in scene_ids:
            ids.add(outline["hook"]["scene"])
        act_play: list[dict[str, Any]] = []
        if play:   # the scenes of this act, by the time of its first and last scene (the hook's borrowed scene is left out)
            by_sid = {x.id: x for x in scenes}
            a_lo, a_hi = by_sid[act["first_scene"]].start, by_sid[act["last_scene"]].end
            act_play = [p for p in play if a_lo - 0.5 <= float(p["start"]) <= a_hi]
        lines = await writer.act_lines(act, scene_text(scenes, segments, ids, visuals=vis_by), outline, s,
                                       i == 0, i == len(acts) - 1, prev_tail, has_recap=bool(recap_units),
                                       act_scenes=ids, storyline=storyline_text, play=act_play, eras=eras, threads=threads)
        for ln in lines:
            ln["act"] = act["act"]
        raw.extend(lines)
        prev_tail = [ln.get("text", "") for ln in lines if ln.get("type") != "quote"][-3:]

    stages.mark("对齐台词和核对")
    # 4. Resolve anchors (+ one repair round) --------------------------------
    ctx.progress(49, f"把 {len(raw)} 句解说对齐到原片台词…")

    def resolve(ln: dict[str, Any]):
        v = vis_map.get(_vl.item_key(ln.get("anchor", "")))
        if v is not None:  # a line about a dialogue-free stretch: it plays over that picture
            if ln.get("type") == "quote":
                return None  # a quote needs spoken words
            from .resolve import Match

            a = float(v["start"]) + 0.4
            return Match(start=a, end=min(float(v["end"]), a + 4.0), tok_from=-1, tok_to=-1, score=1.0,
                         seg_end=float(v["end"]))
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
            fixes = await writer.repair_anchors(bad, scene_text(scenes, segments, near or None, visuals=vis_by))
        except Exception:
            fixes = {}
        for k, f in fixes.items():
            if 0 <= k < len(raw) and matches[k] is None:
                raw[k].update({kk: v for kk, v in f.items() if kk in ("scene", "anchor", "text") and v})
                matches[k] = resolve(raw[k])
    unmatched = [ln.get("text") or ln.get("subtitle") for ln, m in zip(raw, matches) if m is None]

    units: list[Unit] = list(recap_units)
    hook_left = 0 if recap_units else 2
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
        if not is_quote:
            text = _vl.strip_tags(text)
        u = Unit(id=f"{'q' if is_quote else 'u'}_{len(units) + 1:03d}", kind="quote" if is_quote else "narr",
                 act=int(ln.get("act", 1)), text=text.strip(), anchor=ln.get("anchor", ""),
                 scene=ln.get("scene"), chapter=ln.get("chapter", ""), role=role,
                 priority=ln.get("priority", "normal"), match_start=m.start, match_end=m.end)
        if is_quote:
            u.quote_end = sentence_end(tokens, segments, m)
        elif ledger:  # the events of the story ledger this line tells
            known_ids = {e["id"] for e in ledger}
            u.review["events"] = [str(x) for x in (ln.get("events") or []) if str(x) in known_ids]
        units.append(u)
    # A quote between two lines of the opening hook is part of the hook: it flashes forward like them. Without this it
    # was taken for a line that is out of order and dropped, and the hook lost its quote.
    hook_at = [k for k, u in enumerate(units) if u.role == "hook"]
    if len(hook_at) >= 2:
        for k in range(hook_at[0], hook_at[-1]):
            if units[k].kind == "quote":
                units[k].role = "hook"

    # 4a. Lines about dialogue-free stretches must sound like the rest of the narration -----
    if visuals:
        def vis_of(u: Unit) -> dict[str, Any] | None:
            return vis_map.get(_vl.item_key(u.anchor))

        narr = [u for u in units if u.kind == "narr"]
        todo = []
        for k, u in enumerate(narr):
            v = vis_of(u)
            if v is None and not _vl.META_START.match(u.text):
                continue  # dialogue-anchored lines are only touched when they open like an image caption
            if _vl.is_meta(u.text):
                todo.append({"id": u.id, "text": u.text, "seen": (v or {}).get("text", ""),
                             "prev": narr[k - 1].text if k > 0 else "",
                             "next": narr[k + 1].text if k + 1 < len(narr) else ""})
        report["picture_lines_restyled"] = 0
        if todo:
            ctx.progress(49.2, f"{len(todo)} 句看图写的解说像在描述图片，改成和台词解说一致的口吻…")
            cast_names = "；".join(f"{c.get('name')}：{c.get('note', '')}" for c in outline.get("characters", [])[:16]
                                  if isinstance(c, dict) and c.get("name"))
            try:
                new = await writer.restyle_picture_lines(todo, cast_names)
            except Exception as e:  # noqa: BLE001 - keep the original wording
                new = {}
                report["picture_lines_error"] = str(e)[:200]
            by_unit = {u.id: u for u in units}
            for uid, text in new.items():
                u = by_unit.get(uid)
                if u is None or not text:
                    continue
                text = _vl.plain(text)
                if not keeps_people(u.text, text):
                    report["name_guard"] += 1
                    continue
                if len(text) >= 6 and not _vl.is_meta(text):
                    u.text = text
                    report["picture_lines_restyled"] += 1

    # 4a1. Story ledger coverage: every must-tell event (importance 3: turns, deaths, sudden accidents) has to be in the
    # narration. A line that is missing leaves the previous line standing in a stand-off and the next one in a changed
    # situation (a car runs a detective down and nobody says so). The missing events get a line each ---------
    cast_names = "；".join(f"{c.get('name')}：{c.get('note', '')}" for c in outline.get("characters", [])[:16]
                          if isinstance(c, dict) and c.get("name"))
    if ledger:
        narr = [u for u in units if u.kind == "narr"]
        told = {i for u in narr for i in (u.review.get("events") or [])}

        # the hook, the recap and the closing words play over footage of their own choosing (a flash-forward, the previous
        # episode, a highlight): where their anchor lies says nothing about the picture at that moment
        untagged = [u for u in narr if not (u.review.get("events") or []) and u.role not in ("hook", "recap", "outro")]

        def covered(e: dict[str, Any]) -> bool:
            if e["id"] in told or e["id"] in play_events:   # a scene that plays by itself tells its events
                return True
            if e.get("source") == "storyline":  # a fact about the story: a line near that moment does not tell it
                return False
            # a line the writer tagged tells the events it names and nothing else; only a line without any tag may stand
            # for an event next to it (a line near the moment used to count, whatever it said)
            return any(e["start"] - 1.0 <= u.match_start <= e["end"] + 0.5 for u in untagged)

        must = [e for e in ledger if e["importance"] >= 3]
        missing = [e for e in must if not covered(e)]
        missing.sort(key=lambda e: (not e.get("sudden"), e["start"]))
        missing = sorted(missing[:40], key=lambda e: e["start"])
        st = report.setdefault("story", {})
        st.update({"must_told": len(must) - len(missing), "missing_added": 0})
        if missing:
            items = []
            for e in missing:
                before = [u for u in narr if u.match_start <= e["start"] + 0.4]
                after = [u for u in narr if u.match_start > e["start"] + 0.4]
                items.append({"id": e["id"], "event": e["text"], "time": hms(e["start"]),
                              "prev": before[-1].text if before else "", "next": after[0].text if after else ""})
            ctx.progress(49.1, f"{len(missing)} 个必须讲的情节没被解说交代，补写…")
            try:
                new = await writer.write_missing_lines(items, cast_names)
            except Exception as e:  # noqa: BLE001
                new = {}
                st["error"] = str(e)[:200]
            for e in missing:
                text = _vl.plain(new.get(e["id"], ""))
                if not (8 <= len(text) <= 40) or _vl.is_meta(text):
                    continue
                before = [k for k, u in enumerate(units) if u.kind == "narr" and u.match_start <= e["start"] + 0.4]
                base = units[before[-1] if before else 0]
                a = float(e["start"]) + 0.4
                units.insert((before[-1] if before else 0) + 1,
                             Unit(id=f"u_ev_{e['id']}", kind="narr", act=base.act, text=text,
                                  role="explain" if e.get("source") == "storyline" else "",
                                  anchor=e.get("vid") or f"[事件 {e['id']}]", scene=base.scene, chapter=base.chapter,
                                  match_start=a, match_end=min(float(e["end"]), a + 4.0),
                                  review={"events": [e["id"]]}))
                st["missing_added"] += 1
        # a line may tell several events only when they are close in the film (the picture plays on from the first)
        by_id = {e["id"]: e for e in ledger}
        far = story_lib.merged_far([(u.id, [by_id[i]["start"] for i in (u.review.get("events") or []) if i in by_id])
                                    for u in units if u.kind == "narr"])
        if far:
            st["merged_far"] = far

    # 4a3. State mutation verification: verify fatal/violent actions against real footage
    report["state_mutations_verified"] = []
    if src.exists():
        from .writer import MUTATION_RE
        mutation_lines = []
        cands_by_line = {}
        for u in units:
            if u.kind != "narr" or u.role == "explain":  # explain lines state facts of the story, not of this picture
                continue
            m = MUTATION_RE.search(u.text)
            if not m:
                continue
            claimed = m.group(0)
            v_desc = (vis_map.get(_vl.item_key(u.anchor)) or {}).get("text", "")
            source_context = f"{u.anchor} {v_desc}"
            if claimed not in source_context:
                mutation_lines.append({"id": u.id, "text": u.text, "claimed_action": claimed, "time": u.match_start})

        if mutation_lines:
            ctx.progress(49.4, f"核实 {len(mutation_lines)} 句重大死伤/动作情节在原片中的真实死因与动作…")
            video_fixes: dict[str, dict[str, str]] = {}
            video_done: set[str] = set()
            if seer is not None and seer.usable:  # the clip around the claimed action, watched by the video model

                async def check_clip(ml: dict[str, Any]) -> None:
                    try:
                        res = await seer.run("mutation", max(0.0, ml["time"] - 12.0), 15.0,
                                             lambda url: writer.verify_mutation_video(ml, url, cast_names))
                    except Exception:  # noqa: BLE001 - the stills below
                        seer.fell_back("mutation")
                        return
                    video_done.add(ml["id"])
                    if res:
                        video_fixes[ml["id"]] = res

                await asyncio.gather(*(check_clip(ml) for ml in mutation_lines))
            remaining = [ml for ml in mutation_lines if ml["id"] not in video_done]
            for ml in remaining:
                t = ml["time"]
                cand_shots = _vl.sample_recall_shots(cuts, max(0.0, t - 12.0), t + 3.0, max_shots=5)
                if cand_shots:
                    try:
                        cands = await _vl.build_recall_candidates(cfg, src, cand_shots)
                        if cands:
                            cands_by_line[ml["id"]] = cands
                    except Exception:
                        pass
            if cands_by_line or video_fixes:
                mutation_fixes = dict(video_fixes)
                if cands_by_line:
                    try:
                        mutation_fixes.update(await writer.verify_state_mutations(remaining, cands_by_line, cast_names))
                    except Exception as e:  # noqa: BLE001
                        report["state_mutations_error"] = str(e)[:200]
                by_unit = {u.id: u for u in units}
                for uid, fix in mutation_fixes.items():
                    u = by_unit.get(uid)
                    if u and fix.get("rewrite") and not keeps_people(u.text, _vl.plain(fix["rewrite"])):
                        report["name_guard"] += 1
                        continue
                    if u and fix.get("rewrite"):
                        u.review["mutation_before"] = u.text
                        u.text = _vl.plain(fix["rewrite"])
                        report["state_mutations_verified"].append({
                            "id": uid,
                            "original": u.review["mutation_before"],
                            "actual": fix.get("actual"),
                            "new_text": u.text
                        })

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
    # Lines that are out of order, and lines inside a scene that plays by itself, go first: they must not use up the
    # quota of quotes (a run had 12 good quotes, 8 places, and two of the 8 were then dropped as out of order)
    units, out_of_order = drop_forward_outliers(units)
    report["out_of_order"] = [{"id": u.id, "text": u.text, "anchor_sec": round(u.match_start, 1)} for u in out_of_order]
    if out_of_order:
        ctx.progress(49.6, f"{len(out_of_order)} 句解说的原片位置跳到了后面的剧情（顺序错乱），已删掉，免得带着后面的句子全部落后…")
    play_dropped: list[str] = []
    if play:
        units, play_dropped = _drop_in_play(units, play)
    est_min = estimate_minutes(units, play, s["rate"])
    quote_cap = max_quotes_for(max(target_min, est_min), s["quote_per_min"])
    report["quote_budget"] = {"asked_min": round(target_min, 1), "estimated_min": round(est_min, 1), "per_min": s["quote_per_min"],
                              "cap": quote_cap, "candidates": sum(1 for u in units if u.kind == "quote")}
    units, gate_notes = _gate_quotes(units, segments, quote_cap)
    quote_notes += gate_notes
    # the scenes that play by themselves (decided before the narration was written) go into the line-up
    if play:
        units = _insert_play(units, play)
        report["play_scenes"]["placed"] = sum(1 for u in units if u.play)
        report["play_scenes"]["seconds"] = round(PS.seconds_of(play))
        report["play_scenes"]["lines_dropped"] = play_dropped

    def assign() -> int:
        return _assign_windows(units, s["start_sec"], cutoff, cuts, s["excluded"], prev)

    def segs_of(u: Unit) -> list[dict[str, Any]]:
        return prev.segments if (u.source and prev is not None) else segments

    cps = _cps(s["rate"])
    # 4b3. Pictures that matter and that nobody shows (commentary/coverage.py). The ledger check above asks whether a must-tell
    # event has a line; a line that tells "the torpedo hit" over the dialogue 30 seconds later passes it while the viewer never
    # sees the hit. Where the picture-only stretch of a must-tell event is not on the screen, a line anchored on it is written ---
    must_show: list[dict[str, Any]] = []
    if s["visual_coverage"] and visuals:
        must_show = coverage_lib.must_show(visuals, ledger, s["start_sec"], cutoff, s["excluded"], units)
        vg = report.setdefault("visual_gaps", {})
        vg.update({"must_show": len(must_show), "added": [], "uncovered": []})
        if must_show:
            for u in units:
                if u.kind == "narr" and not u.audio:
                    u.audio_dur = len(u.text) / cps + 0.15  # estimate until TTS has run
            assign()
            todo_show = coverage_lib.unseen(must_show, coverage_lib.windows(units))
            vg["not_shown"] = len(todo_show)
            todo_show = coverage_lib.pick(todo_show)
            if todo_show:
                ctx.progress(49.7, f"{len(todo_show)} 段重要的无对白画面没有被解说演出来，补写…")
                made = await coverage_lib.fill(writer, units, todo_show, cast_names)
                for m in sorted(made, key=lambda m: (m["index"], m["item"]["start"]), reverse=True):
                    it = m["item"]
                    base = units[max(0, m["index"] - 1)] if units else None
                    units.insert(m["index"], Unit(
                        id=f"u_vg_{it['id']}", kind="narr", act=base.act if base else 1, text=m["text"], anchor=it["id"],
                        scene=base.scene if base else None, chapter=base.chapter if base else "",
                        match_start=it["from"] + 0.4, match_end=min(it["to"], it["from"] + 4.4),
                        review={"events": list(it["events"]), "visual_gap": it["id"]}))
                    vg["added"].append({"id": f"u_vg_{it['id']}", "gap": it["id"], "text": m["text"],
                                        "from": it["from"], "to": it["to"]})
                vg["added"].reverse()

    # 4c. Lines whose anchor lies > 3 s behind the picture: re-anchor or drop -----------
    repaired = dropped = 0
    for _round in range(2):
        for u in units:
            if u.kind == "narr" and not u.audio:
                u.audio_dur = len(u.text) / cps + 0.15  # estimate until TTS has run
        assign()
        # outro lines (the closing 终章 with "全剧终") are told over whatever picture is left: they were dropped as
        # "too late" because their anchors are the last dialogue lines, so the closing lines vanished
        # explain lines are about the story, not about the picture: a picture that comes late is no reason to drop them
        late = [u for u in units if u.kind == "narr" and u.role not in ("hook", "recap", "outro", "explain") and u.shift > 3]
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

    # 4d. Dialogue rules: <= 18% "X 说" lines, no "X 说" chains, no "他说……" openings -----
    names = [c.get("name", "") for c in outline.get("characters", []) if isinstance(c, dict)]
    narr_lines = [u for u in units if u.kind == "narr"]
    before_check = dialogue_lib.check([(u.id, u.text) for u in narr_lines], names)
    report["dialogue"] = {"before": {k: before_check[k] for k in ("tagged", "ratio")},
                          "issues": len(before_check["issues"])}
    if before_check["issues"]:
        ctx.progress(49.9, f"{len(before_check['issues'])} 句“谁说/谁问”的写法太多，改写…")
        pos = {u.id: k for k, u in enumerate(narr_lines)}
        items = []
        for uid, reason in before_check["issues"].items():
            k = pos[uid]
            items.append({"id": uid, "text": narr_lines[k].text, "reason": reason,
                          "prev": narr_lines[k - 1].text if k > 0 else "",
                          "next": narr_lines[k + 1].text if k + 1 < len(narr_lines) else ""})
        try:
            rewrites = await writer.rewrite_dialogue(items)
        except Exception:
            rewrites = {}
        for u in narr_lines:
            if rewrites.get(u.id) and not keeps_people(u.text, rewrites[u.id]):
                report["name_guard"] += 1
                continue
            if rewrites.get(u.id):
                u.review["dialogue_before"] = u.text
                u.text = rewrites[u.id].strip()
        after_check = dialogue_lib.check([(u.id, u.text) for u in narr_lines], names)
        report["dialogue"].update({"rewritten": sum(1 for u in narr_lines if u.review.get("dialogue_before")),
                                   "after": {k: after_check[k] for k in ("tagged", "ratio")},
                                   "remaining": len(after_check["issues"])})

    # 4e. Polish narration flow: co-reference chains & smooth transitions ----
    narr_lines = [u for u in units if u.kind == "narr"]
    report["narration_polished"] = 0
    if len(narr_lines) >= 2:
        ctx.progress(49.95, "全篇审读润色：优化指代与人名衔接，增强句间连贯性…")
        items = [{"id": u.id, "text": u.text, "scene": u.scene, "act": u.act} for u in narr_lines]
        try:
            polished = await writer.polish_narration_flow(items, cast_names)
        except Exception as e:  # noqa: BLE001
            polished = {}
            report["polish_error"] = str(e)[:200]
        if polished:
            by_id = {u.id: u for u in narr_lines}
            for uid, text in polished.items():
                u = by_id.get(uid)
                if not u or not text:
                    continue
                text = _vl.plain(text)
                if not keeps_people(u.text, text):
                    report["name_guard"] += 1
                    continue
                if 10 <= len(text) <= 32 and not _vl.is_meta(text):
                    u.review["polish_before"] = u.text
                    u.text = text
                    report["narration_polished"] += 1

    # 4e2. Can someone who has not seen the film follow it? (commentary/clarity.py) Where the narration changes time line without
    # a word, a bridge line; where a first-time viewer gets lost, an explanation line from the storyline in front of the line.
    # They are "explain" lines (about the story, not the picture); the planned line budget already made room for them -------
    def explain_before(target: Unit, text: str, new_id: str, why: dict[str, Any]) -> None:
        units.insert(units.index(target), Unit(id=new_id, kind="narr", act=target.act, text=text, anchor=target.anchor,
                                               scene=target.scene, chapter=target.chapter, role="explain",
                                               match_start=target.match_start, match_end=target.match_end,
                                               review={"clarity": why}))

    if s["clarity"]:
        cl = report.setdefault("clarity", {})
        cl.update({"bridges": [], "explained": [], "confusions": []})
        if eras or threads:
            switches = clarity_lib.era_switches(units, eras) if eras else []
            if threads:      # a line that is already given a time-line bridge does not get a second one
                taken = {x["id"] for x in switches}
                switches += [x for x in clarity_lib.thread_switches(units, threads) if x["id"] not in taken]
            if switches:
                ctx.progress(49.96, f"{len(switches)} 处回忆 / 故事线的切换没有交代，补过渡句…")
                try:
                    bridges = await clarity_lib.write_bridges(writer, switches[:clarity_lib.MAX_BRIDGES], cast_names)
                except Exception as e:  # noqa: BLE001 - the narration as it is
                    bridges = {}
                    cl["bridges_error"] = str(e)[:200]
                by_unit = {u.id: u for u in units}
                for sw in switches[:clarity_lib.MAX_BRIDGES]:
                    text, target = bridges.get(sw["id"]), by_unit.get(sw["id"])
                    if text and target is not None:
                        explain_before(target, text, f"u_br_{sw['id']}", {"kind": sw["kind"], "from": sw["from"], "to": sw["to"]})
                        cl["bridges"].append({"before": sw["id"], "kind": sw["kind"], "text": text, "from": sw["from"],
                                              "to": sw["to"]})
        narr_now = [u for u in units if u.kind == "narr"]
        if len(narr_now) >= 12:
            ctx.progress(49.965, "让一位没看过片的观众通读解说，找看不懂的地方…")
            try:
                fixes, points = await clarity_lib.reader_fixes(
                    writer, [u.text for u in narr_now], storyline_text, ledger_cast, clarity_lib.fix_budget(len(narr_now)),
                    known="\n".join(x for x in (s.get("series_cast", ""), s.get("series_known", "")) if x))
            except Exception as e:  # noqa: BLE001 - the narration as it is
                fixes, points = [], []
                cl["reader_error"] = str(e)[:200]
            cl["confusions"] = [{"line": p["line"], "kind": p["kind"], "what": p["what"]} for p in points]
            for k, f in enumerate(fixes, 1):
                target = narr_now[f["line"] - 1]
                if target.role in clarity_lib.SKIP_ROLES:
                    continue
                explain_before(target, f["text"], f"u_cl_{k:02d}", {"kind": f["kind"], "what": f["what"]})
                cl["explained"].append({"before": target.id, "kind": f["kind"], "text": f["text"]})

    # 4f. Read-through: the whole narration against the whole film (what a line says is still true a minute later?) ------
    report["proofread"] = {}
    if s["proofread"]:
        ctx.progress(49.97, "通读全篇解说，对照全片素材找前后矛盾、人物对错、被后面剧情推翻的结论…")
        try:
            report["proofread"] = await proofread_lib.run(
                writer, units, scenes, segments, vis_by, storyline_text, ledger_cast, s["check_concurrency"],
                names=guard_names)
        except Exception as e:  # noqa: BLE001 - the narration as it is
            report["proofread"] = {"error": str(e)[:200]}

    # 4f2. Words about the material ("旁白道出…", "字幕显示…", "画面显示…") in any line, whichever step wrote it: the narration IS the
    # narrator, the picture is in front of the viewer. A line is rewritten as the story itself ----------------------------
    try:
        report["meta_sweep"] = await clarity_lib.sweep_meta(
            writer, units, lambda u: (vis_map.get(_vl.item_key(u.anchor)) or {}).get("text", ""), cast_names,
            names=guard_names)
    except Exception as e:  # noqa: BLE001 - the lines as they are
        report["meta_sweep"] = {"error": str(e)[:200]}

    # 4f3. The same thing told twice (commentary/repeats.py): two lines about one event, a line that translates the quote next to
    # it, an explanation line that repeats the line it stands in front of. The steps above each add lines without knowing the
    # others; this is the one place that looks at the line-up as a whole. The cold open and the closing words are left alone -----
    report["repeats"] = {"dropped": [], "asked": 0}
    if s["dedupe"]:
        try:
            units, report["repeats"] = await repeats_lib.sweep(writer, units)
        except Exception as e:  # noqa: BLE001 - the lines as they are
            report["repeats"] = {"dropped": [], "asked": 0, "error": str(e)[:200]}
        if report["repeats"]["dropped"]:
            ctx.progress(49.98, f"{len(report['repeats']['dropped'])} 句解说把前面刚讲过的事又讲了一遍，已删掉…")

    if sum(1 for u in units if u.kind == "narr") < 8:
        raise RuntimeError(f"能对齐到原片台词的解说太少（{len(unmatched)} 句没对上）。可以换一个更大的转写模型再试。")

    stages.mark("合成配音")
    reset = closing_lib.normalize_roles(units)   # only the run at the end is the closing (voice speed, picture, review)
    if reset:
        report["outro_reset"] = reset
    # 5. Narration TTS -------------------------------------------------------
    for u in units:
        if u.kind == "narr":
            u.text = _vl.strip_tags(u.text)
    engine = s["engine"]
    voice = s["voice"] or (cfg.get("commentary", "voice") if engine == "azure" else tts.default_voice(cfg, engine))
    narr = [u for u in units if u.kind == "narr"]
    sem = asyncio.Semaphore(s["tts_concurrency"])
    done = 0
    # AI 设置 > 配音 > 配音后用本地声纹换声: every line is handed to the background converter as soon as its TTS file exists; the
    # review and the read-back below go on with the ORIGINAL files, the converted ones replace them before the timeline is built
    vc, vc_note = VoiceConverter.create(cfg, work)
    vc_src: dict[str, Path] = {}
    if vc_note:
        report["voice_convert"] = {"enabled": False, "note": vc_note}
        ctx.progress(50, vc_note)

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
        if vc is not None:
            if vc_src.get(u.id) not in (None, path):
                vc.discard(vc_src[u.id])      # the line was written again
            vc_src[u.id] = path
            vc.submit(path)
        done += 1
        ctx.progress(50 + 20 * done / len(narr), f"合成解说配音 {done}/{len(narr)}（{engine} / {voice}）…")

    await asyncio.gather(*(synth(u) for u in narr))
    if closing_lib.tail_run(units):   # the summing-up plays over highlights, not over the credits
        report["closing_footage"] = await closing_lib.pin_outro(writer, units, ledger, s["start_sec"], cutoff)
    report["flash_fixed"] = assign()

    stages.mark("看图审查")
    # 6. AI visual review: first/middle/last frame + speaker, up to review_rounds rounds -------------
    review_stats: dict[str, Any] = {"checked": 0, "mismatch": 0, "rewritten": 0, "rounds": 0,
                                    "speaker_checks": 0, "unresolved": []}
    if s["visual_review"]:
        cast = "；".join(f"{c.get('name')}：{c.get('note', '')}" for c in outline.get("characters", [])[:16]
                        if isinstance(c, dict) and c.get("name"))
        batch_size = 6

        async def review(todo: list[Unit], lo: float, hi: float) -> None:
            for b0 in range(0, len(todo), batch_size):
                batch = todo[b0:b0 + batch_size]
                ctx.progress(lo + (hi - lo) * b0 / len(todo),
                             f"AI 看图审查（第 {review_stats['rounds']} 轮）{b0 + 1}~{b0 + len(batch)}/{len(todo)}…")
                strips = await asyncio.gather(*(strip_jpeg(cfg, Path(u.source) if u.source else src,
                                                           [u.src_in + 0.12, (u.src_in + u.src_out) / 2,
                                                            u.src_out - GAP - 0.12]) for u in batch))
                items = []
                for u, img in zip(batch, strips):
                    if not img:
                        continue
                    claim = None if u.role == "explain" else speaker_claim(u.text, names)
                    items.append({"id": u.id, "text": u.text, "image": img, "speaker": claim,
                                  "dialogue": _dialogue_at(segs_of(u), u.src_in, u.src_out)})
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
                    verdict, issue = relax_verdict(u.role, verdict, issue)
                    u.review.update({"verdict": verdict, "issue": issue if verdict == "mismatch" else "",
                                     "seen": r.get("seen", ""), "round": review_stats["rounds"]})
                    if it["speaker"]:
                        u.review["speaker"] = f"{it['speaker']}={r.get('speaker_ok', '?')}"
                    review_stats["checked"] += 1

        # The outro plays over the film's last minutes / end card by design; reviewing
        # it would "fix" the closing lines into descriptions of the credits.
        todo = [u for u in units if u.kind == "narr" and u.role != "outro"]
        # a line that tells a must-tell event keeps its text: the picture is changed, not the story
        plot_ids = review_guard.plot_unit_ids(units, ledger) if ledger else set()
        review_stats.update({"plot_lines": len(plot_ids), "plot_kept": 0, "rewrite_refused": 0})
        try:
            for rnd in range(s["review_rounds"]):
                review_stats["rounds"] = rnd + 1
                await review(todo, 70 + rnd * 5, 74 + rnd * 5)
                bad = [u for u in todo if u.review.get("verdict") == "mismatch" and u.role != "explain"]
                if rnd == 0:
                    review_stats["mismatch"] = len(bad)
                if not bad or rnd == s["review_rounds"] - 1:
                    break
                # only a wrong speaker or a wrong subject (the sentence says a man, the picture shows a crocodile: the picture
                # is right, the sentence is wrong) is a reason to write a plot line again; "another scene" / "blank" /
                # "other content" is a reason to look for another picture (6a below)
                rewritable = [u for u in bad if u.id not in plot_ids or u.review.get("issue") in ("speaker", "subject")]
                review_stats["plot_kept"] += len(bad) - len(rewritable)
                if not rewritable:
                    break
                ctx.progress(74 + rnd * 5, f"改写 {len(rewritable)} 句与画面对不上的解说…")
                rewrites = await writer.rewrite_mismatches(
                    [{"id": u.id, "text": u.text, "seen": u.review.get("seen", ""), "issue": u.review.get("issue"),
                      "dialogue": _dialogue_at(segs_of(u), u.src_in, u.src_out)} for u in rewritable])
                def fits(u: Unit) -> bool:
                    return (review_guard.rewrite_ok(u.text, rewrites[u.id], u.review.get("issue") != "subject")
                            and keeps_people(u.text, rewrites[u.id]))

                changed = [u for u in rewritable if rewrites.get(u.id) and rewrites[u.id].strip() != u.text and fits(u)]
                review_stats["rewrite_refused"] += sum(
                    1 for u in rewritable if rewrites.get(u.id) and rewrites[u.id].strip() != u.text and not fits(u))
                if not changed:
                    break
                facts = [{"before": u.text, "after": rewrites[u.id].strip(), "seen": u.review.get("seen", "")}
                         for u in changed if u.review.get("issue") == "subject"]
                for u in changed:
                    u.review.setdefault("before", u.text)
                    u.text = rewrites[u.id].strip()
                review_stats["rewritten"] += len(changed)
                if facts:   # the other lines of the same event often name the same wrong thing
                    ev = {e for u in changed if u.review.get("issue") == "subject" for e in (u.review.get("events") or [])}
                    sib = [u for u in units if u.kind == "narr" and u.role != "outro" and u not in changed
                           and ev & set(u.review.get("events") or [])]
                    try:
                        aligned = await writer.align_subject(facts, [{"id": u.id, "text": u.text} for u in sib])
                    except Exception as e:  # noqa: BLE001 - the lines as they are
                        aligned = {}
                        review_stats["subject_error"] = str(e)[:200]
                    fixed = [u for u in sib if aligned.get(u.id) and aligned[u.id].strip() != u.text
                             and review_guard.rewrite_ok(u.text, aligned[u.id], False)
                             and keeps_people(u.text, aligned[u.id])]
                    for u in fixed:
                        u.review.setdefault("before", u.text)
                        u.text = aligned[u.id].strip()
                    review_stats["subject_aligned"] = review_stats.get("subject_aligned", 0) + len(fixed)
                    review_stats["rewritten"] += len(fixed)
                    changed = changed + fixed
                done, narr = 0, changed
                await asyncio.gather(*(synth(u) for u in changed))
                before = {u.id: u.src_in for u in units}
                report["flash_fixed"] = assign()
                moved = {u.id for u in units if abs(u.src_in - before[u.id]) > 0.3} | {u.id for u in changed}
                todo = [u for u in units if u.kind == "narr" and u.role != "outro" and u.id in moved]
        except Exception as e:  # noqa: BLE001 - review is best effort; the timeline still gets built
            review_stats["error"] = str(e)[:200]

        # 6a. Lines that still do not fit the picture: try nearby footage instead -------------
        still = sorted((u for u in units if u.kind == "narr" and u.role != "outro" and not u.source
                        and u.review.get("verdict") == "mismatch"), key=lambda u: u.id not in plot_ids)[:MAX_SWAPS]
        review_stats["swapped"] = 0
        if still:
            ctx.progress(80, f"给 {len(still)} 句仍对不上的解说在附近找更合适的画面…")
            try:
                asks = []
                for u in still:
                    starts = footage_candidates(units, units.index(u), s["start_sec"], cutoff, cuts, s["excluded"])
                    if not starts:
                        continue
                    length = u.src_out - u.src_in
                    imgs = await asyncio.gather(*(strip_jpeg(cfg, src, [t + 0.12, t + length / 2, t + length - GAP - 0.12])
                                                  for t in starts))
                    cands = [{"key": "ABCD"[k], "image": img, "start": t,
                              "dialogue": _dialogue_at(segments, t, t + length)}
                             for k, (t, img) in enumerate(zip(starts, imgs)) if img]
                    if cands:
                        asks.append((u, cands))
                for b0 in range(0, len(asks), 3):
                    chunk = asks[b0:b0 + 3]
                    picks = await writer.pick_footage(
                        [{"id": u.id, "text": u.text, "issue": u.review.get("issue"), "candidates": c} for u, c in chunk],
                        cast)
                    for u, cands in chunk:
                        key = str((picks.get(u.id) or {}).get("pick") or "none").strip().upper()
                        hit = next((c for c in cands if c["key"] == key), None)
                        if hit:
                            u.pin = hit["start"]
                            u.review.update({"verdict": "ok", "issue": "", "swapped_from": round(u.src_in, 2),
                                             "seen": (picks.get(u.id) or {}).get("seen", "")})
                            review_stats["swapped"] += 1
                if review_stats["swapped"]:
                    report["flash_fixed"] = assign()
            except Exception as e:  # noqa: BLE001 - best effort
                review_stats["swap_error"] = str(e)[:200]
        review_stats["unresolved"] = [{"id": u.id, "text": u.text, "issue": u.review.get("issue"),
                                       "seen": u.review.get("seen")}
                                      for u in units if u.review.get("verdict") == "mismatch"]

    stages.mark("配音回听")
    # 6b. Read-back: Whisper listens to every narration line; real misreads are rewritten ------
    asr_stats: dict[str, Any] = {"checked": 0, "flagged": 0, "misread": 0, "fixed": 0, "unresolved": []}
    if s["asr_check"]:
        asr_model = cfg.get("asr", "local_model")
        try:
            todo = [u for u in units if u.kind == "narr"]
            for rnd in range(2):
                ctx.progress(81 + rnd * 2, f"配音回听：用 Whisper 把 {len(todo)} 句配音再听一遍…")
                if vc is not None:
                    await vc.pause()   # Whisper and Seed-VC on one GPU together are far slower than one after the other
                try:
                    results = await narration_asr(cfg, [(u.id, u.audio, u.text) for u in todo], names, asr_model)
                finally:
                    if vc is not None:
                        vc.resume()
                by_id = {r["id"]: r for r in results}
                for u in todo:
                    if u.id in by_id:
                        u.asr.update(by_id[u.id])  # keeps "before" from the previous round
                if rnd == 0:
                    asr_stats["checked"] = len(results)
                    asr_stats["flagged"] = sum(r["flagged"] for r in results)
                flagged = [u for u in todo if u.asr.get("flagged")]
                if not flagged or rnd == 1:
                    break
                fixes = await writer.fix_pronunciation(
                    [{"id": u.id, "text": u.text, "heard": u.asr.get("heard", ""), "why": u.asr.get("why", [])}
                     for u in flagged])
                kept = {u.id: fixes[u.id] for u in flagged if u.id in fixes and keeps_names(u.text, fixes[u.id], names)}
                asr_stats["name_guard"] = asr_stats.get("name_guard", 0) + len(fixes) - len(kept)   # rewrites that changed a name
                fixes = kept
                for u in flagged:
                    if u.id not in fixes:
                        u.asr["flagged"] = False  # the LLM judged it a recognition error, not a misread
                        u.asr["judged"] = "asr_error"
                changed = [u for u in flagged if fixes.get(u.id) and fixes[u.id] != u.text]
                asr_stats["misread"] += len(changed)
                if not changed:
                    break
                for u in changed:
                    u.asr["before"] = u.text
                    u.text = fixes[u.id]
                done, narr = 0, changed
                await asyncio.gather(*(synth(u) for u in changed))
                report["flash_fixed"] = assign()
                todo = changed
            fixed_ids = {u.id for u in units if u.asr.get("before")}
            asr_stats["fixed"] = sum(1 for u in units if u.id in fixed_ids and not u.asr.get("flagged"))
            asr_stats["unresolved"] = [{"id": u.id, "text": u.text, "heard": u.asr.get("heard"),
                                        "why": u.asr.get("why")} for u in units if u.asr.get("flagged")]
        except Exception as e:  # noqa: BLE001 - read-back is advisory
            asr_stats["error"] = str(e)[:200]
    report["asr"] = asr_stats

    if vc is not None:
        # the converted lines are as long as the originals, so nothing above depended on them; the last ones are waited for here
        ctx.progress(84, "换声：等后台把配音换成你的声音…")
        await vc.drain(lambda d, n: ctx.progress(84, f"换声：{d}/{n} 句配音已换成你的声音…"))
        swapped = 0
        for u in units:
            if u.kind == "narr" and u.id in vc_src:
                out = vc.converted(vc_src[u.id])
                if out is not None:
                    u.audio, u.audio_dur = str(out), wav_duration(out)
                    swapped += 1
        report["voice_convert"] = {**vc.stats(), "swapped": swapped,
                                   "narration_lines": sum(1 for u in units if u.kind == "narr")}
        await vc.close()

    if s["stop_before_build"]:
        stages.mark("")
        narr_units = [u for u in units if u.kind == "narr"]
        report.update({"narration_lines": len(narr_units), "review": review_stats, "llm_calls": writer.calls,
                       "tts_chars": sum(len(u.text) for u in narr_units), "elapsed_sec": round(time.time() - t_start),
                       "timings": stages.done(), "stopped_before_build": True, "units": [asdict(u) for u in units]})
        (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"summary": "已在合成时间线之前停止（测试用）。", "work_dir": str(work), "narration_lines": len(narr_units),
                "elapsed_sec": report["elapsed_sec"], "timings": report["timings"]}
    stages.mark("合成时间线")
    # 7. Build the timeline ------------------------------------------------
    ctx.progress(85, "在 AICut 里搭建时间线…")
    # An explicit project profile (no "automatic" video mode): with a 4K / HDR source Shotcut otherwise opens a modal
    # transcode dialog on the first clip, which blocks the remote API until the call times out. At most 1920x1080,
    # in the source's own proportions (a 3840x1600 film must not become 1920x1080, a portrait video not landscape),
    # and the source's own frame rate (23.976 stays 23.976).
    sw, sh = int(meta.get("width") or 1920), int(meta.get("height") or 1080)
    scale = min(1.0, 1920 / sw, 1080 / sh)
    w, h = max(16, int(sw * scale) & ~1), max(16, int(sh * scale) & ~1)
    fps_val = round(float(meta.get("fps") or 25.0), 3)
    if not 1.0 <= fps_val <= 240.0:
        fps_val = 25.0
    # HDR sources (PQ / HLG): MLT reads them as BT.709 and the exported video comes out dim and flat. The footage that is
    # used is converted to 1080p SDR first (ffmpeg tone mapping); other sources are used as they are.
    from . import sdrproxy

    def sdr_progress(done: int, total: int) -> None:
        ctx.progress(84 + done / max(1, total), f"HDR 转 SDR：生成画面副本 {done}/{total}…")
    try:
        sdr = await sdrproxy.remap_hdr(cfg, work / "sdr", [(u.source or str(src), u.src_in, u.src_out) for u in units],
                                       w, h, fps_val, sdr_progress)
    except RuntimeError as e:  # no tone mapping filters in this ffmpeg: the original footage, as before
        sdr = [None] * len(units)
        report["sdr_error"] = str(e)[:200]
    report["sdr_clips"] = sum(1 for x in sdr if x)
    await sc.call("project.new", force=True, profile={"width": w, "height": h, "fps": fps_val})
    first = units[0]
    if sdr[0]:
        first_clip = await sc.call("timeline.insert", path=sdr[0][0], in_sec=0, out_sec=sdr[0][1] / fps_val)
    else:
        first_clip = await sc.call("timeline.insert", path=first.source or str(src),
                                   in_sec=first.src_in, out_sec=first.src_out)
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
    visuals = [({"path": sdr[i][0], "in": 0, "out": min(length, sdr[i][1]), "position": p} if sdr[i] else
                {"path": u.source or str(src), "in": fr(u.src_in), "out": fr(u.src_in) + length, "position": p})
               for i, (u, p, length) in enumerate(layout) if i > 0]
    (work / "timeline-visuals.json").write_text(
        json.dumps({"first": [first.src_in, first.src_out], "visuals": visuals}, ensure_ascii=False),
        encoding="utf-8")
    PLACE_CHUNK = 60
    if visuals:
        for i in range(0, len(visuals), PLACE_CHUNK):
            await sc.call("timeline.place_clips", track=v_track, clips=visuals[i:i + PLACE_CHUNK],
                          label="AI 解说：画面")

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
    for i in range(0, len(narr_clips), PLACE_CHUNK):
        await sc.call("timeline.place_clips", track=a_narr, clips=narr_clips[i:i + PLACE_CHUNK],
                      label="AI 解说：配音")
    quote_clips = []
    # the film's own sound: a surround track is cut out as stereo with its center (the dialogue) kept; the editor's own
    # down-mix drops the center of a file whose channel layout is not named (origaudio.py). The level is measured on what
    # is played
    orig_audio = await origaudio_lib.OrigAudio(cfg, src, work).open()
    quote_sound: dict[str, tuple[Path, float]] = {}
    for (u, p, length) in layout:
        if u.kind == "quote":
            path, st = await orig_audio.clip(u.id, u.src_in, length / fps)
            quote_sound[u.id] = (path, st)
            span = (u.src_out - u.src_in) if path == src else length / fps
            q = await loudness(cfg, path, st, span)
            gain = PS.match_gain(voice_lufs, q, await peak_db(cfg, path, st, span) if q is not None else None,
                                 PS.MAX_GAIN_DB if u.play else 12.0)
            quote_clips.append({"path": str(path), "in": fr(st), "out": fr(st) + length,
                                "position": p, "gain_db": round(gain, 1)})
    report["orig_audio"] = orig_audio.info()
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
            tracks_lib = bgm_lib.library_tracks(cfg, s["bgm_library"])
            moods = [next((a.get("bgm_mood", "") for a in acts if a["act"] == i), "") for i in act_ids]
            picks = bgm_lib.pick_for_acts(tracks_lib, moods, outline.get("genre", [])) if tracks_lib else []
            report["bgm_source"] = {"folder": s["bgm_library"] or str(cfg.get("commentary", "bgm_library") or ""),
                                    "tracks": len(tracks_lib)}
        gap = float(cfg.get("commentary", "bgm_gap_db") or mix_lib.TARGET_GAP)
        quote_spans = [(p, p + length) for (u, p, length) in layout if u.kind == "quote"]
        play_spans = [(p, p + length) for (u, p, length) in layout if u.play]   # the music is off under these
        bgm_clips = []
        mix_report: list[dict[str, Any]] = []
        # what the listener hears from the voice tracks, in 0.5 s slots along the timeline
        ctx.progress(90, "实测混音：测量解说、原声和配乐的电平…")
        voice_tl = mix_lib.Timeline(total_frames / fps)
        sem_env = asyncio.Semaphore(6)

        async def voice_env(u: Unit, p: int, length: int, gain: float) -> None:
            async with sem_env:
                if u.kind == "narr":
                    env = await mix_lib.envelope(cfg, Path(u.audio), 0.0, u.audio_dur)
                else:
                    qp, qs = quote_sound.get(u.id, (src, u.src_in))
                    env = await mix_lib.envelope(cfg, qp, qs, length / fps)
            voice_tl.add_voice(p / fps, env, gain, quote=u.kind == "quote")

        q_gain = {c["position"]: c.get("gain_db", 0.0) for c in quote_clips}
        await asyncio.gather(*(voice_env(u, p, length, q_gain.get(p, 0.0) if u.kind == "quote" else 0.0)
                               for (u, p, length) in layout))
        for act_no, pick in zip(act_ids, picks):
            if not pick:
                continue
            try:
                path = await mix_lib.level_bgm(cfg, Path(pick["path"]), work / "bgm")
            except RuntimeError as e:
                report.setdefault("mix_errors", []).append(str(e)[:160])
                path = Path(pick["path"])
            meta_b = await probe(cfg, path)
            blen = fr(meta_b["duration"])
            if blen < fr(5):
                continue
            span = [(p, length) for (u, p, length) in layout if u.act == act_no]
            a0, a1 = span[0][0], span[-1][0] + span[-1][1]
            # measured gain: BGM laid out like the clips below (looping), against the voice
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
            gain = plan["gain"]
            duck = mix_lib.quote_duck(windows, gain)
            mix_report.append({"act": act_no, "title": pick["title"], "duck_db": duck, **plan})
            # cut points: act boundaries, quote boundaries (ducking), and file loop points
            bpts = {a0, a1}
            for qa, qb in quote_spans:
                if a0 < qa < a1:
                    bpts.add(qa)
                if a0 < qb < a1:
                    bpts.add(qb)
            k = a0 + blen
            while k < a1:
                bpts.add(k)
                k += blen
            pts = sorted(bpts)
            for x, y in zip(pts, pts[1:]):
                off = (x - a0) % blen
                ducked = any(qa <= x < qb for qa, qb in quote_spans)
                off_air = any(qa <= x < qb for qa, qb in play_spans)
                bgm_clips.append({"path": str(path), "in": off, "out": off + (y - x), "position": x,
                                  "gain_db": round(gain - (PS.DUCK_DB if off_air else duck if ducked else 0.0), 1)})
            bgm_used.append(f"第{act_no}幕：{pick['title']}")
        report["mix"] = mix_report
        if bgm_clips:
            await sc.call("timeline.place_clips", track=a_bgm, clips=bgm_clips, label="AI 解说：配乐")

    # fades: video + BGM out at the end, BGM in quickly at the start. Never the narration: its last clip is the last
    # sentence (often the closing line), and a fade over its final 1.5 s made the last words inaudible.
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    by_track = {t["index"]: t["clips"] for t in state["tracks"]}
    for idx in (v_track, a_bgm):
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
        if u.play:   # the dialogue of a scene that plays by itself, at its own times
            cues += PS.timeline_cues(u.src_in, u.src_out, u.subs, t0)
            continue
        clean_text = _vl.strip_tags(u.text) if u.kind == "narr" else u.text
        if u.kind == "narr":
            cues += segments_to_cues([{"start": t0, "end": t0 + u.audio_dur, "text": clean_text}], max_chars)
        else:
            cues.append({"start": t0, "end": t0 + length / fps, "text": clean_text})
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

    # review markers: everything the automatic checks could not resolve, on the timeline
    # (Markers panel lists them; clicking one jumps there)
    if must_show:   # what is still not on the screen after the lines were written, voiced and laid out
        left = coverage_lib.unseen(must_show, coverage_lib.windows([u for (u, _p, _l) in layout]))
        report.setdefault("visual_gaps", {})["uncovered"] = [
            {"id": x["id"], "from": x["from"], "to": x["to"], "events": x["events"]} for x in left]
    marks = _review_markers(layout, fps, report, s, names)
    if marks and s["markers"]:
        await sc.call("markers.add", markers=marks, label="AI 解说：审查标记")
    report["markers"] = [{"text": m["text"], "start_sec": round(m["start"] / fps, 2)} for m in marks]

    title = (outline.get("title") or "").strip()
    if title in storyline_lib.NO_TITLE:  # the outline prompt says "本片" when it cannot tell
        # named from the storyline (the file name "04" made the video, project and poster all "04")
        series_name = re.sub(r"^[A-Za-z]-|【[^】]*】", "", src.parent.name).strip() if s["kind"] == "recap" else ""
        title = await storyline_lib.episode_title(
            writer, str(storyline.get("logline") or outline.get("logline") or ""), str(storyline.get("structure") or ""),
            series_name)
        report["title_from"] = "storyline" if title else "file name"
    if not title:
        title = src.stem
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60] or src.stem
    project = work / f"{safe}-解说.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)

    # viewer comprehension test: report only (commentary/comprehension.py). Questions come from the film's material and
    # are cached, so a later narration of the same film is graded on the same questions.
    if s["comprehension"]:
        from . import comprehension as comp_lib

        ctx.progress(92, "理解测试：让没看过片的“观众”只读解说文字，回答剧情问题…")
        report["comprehension"] = await comp_lib.check_pipeline_run(
            writer, [u.text for (u, _p, _n) in layout if u.text.strip()],
            scene_text(scenes, segments, visuals=vis_by), story_lib.to_text(ledger) if ledger else "", cast_names, work)
    video: str | None = None
    export_job: int | None = None
    export_line = "时间线上可以直接修改；满意后用 AI > 快速导出 MP4。"
    if s["export"] and s["export_async"]:
        try:
            export_job = await start_export(sc, output_video(src), cfg)
            export_line = f"成片正在后台导出：{output_video(src)}"
        except Exception as e:  # noqa: BLE001 - reported in the summary
            export_line = export_failed_line(output_video(src), e)
    elif s["export"]:
        ctx.progress(93, "导出成片 MP4…")
        video, line = await export_result(ctx, sc, output_video(src), 93, 99.5, cfg)
        export_line = line + ("\n改了时间线后要重新导出（AI > 快速导出 MP4）。" if video else "")

    # report
    narr_units = [u for u in units if u.kind == "narr"]
    report.update({
        "title": title, "duration_sec": round(total_frames / fps, 1), "narration_lines": len(narr_units),
        "quotes": sum(1 for u in units if u.kind == "quote" and not u.play), "quote_notes": quote_notes, "unmatched": unmatched,
        "shifted_over_3s": sum(1 for u in narr_units if u.shift > 3 and u.role not in ("hook", "recap", "explain")),
        "explain_lines": sum(1 for u in narr_units if u.role == "explain"),
        **({"video_model": seer.report()} if seer is not None else {}),
        "review": review_stats,
        "bgm": bgm_used, "llm_calls": writer.calls, "tts_chars": sum(len(u.text) for u in narr_units),
        "elapsed_sec": round(time.time() - t_start), "timings": stages.done(), "units": [asdict(u) for u in units],
    })
    report["posters"] = await posters_lib.finish(
        poster_task, src, [title], series=s["kind"] == "recap", cfg=cfg, writer=writer, given=s["title"],
        imdb_id=s["imdb_id"] or str((photos.get("imdb") or {}).get("id") or "")
        or (str(cast_reg.imdb.get("id") or "") if cast_reg is not None else ""))
    report["llm_usage"] = usage_lib.snapshot()      # tokens and cost of this run (usage.py)
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    mins = report["duration_sec"] / 60
    hs = report.get("hardsub") or {}
    if report.get("hardsub_cover"):
        hs_line = (f"原片自带字幕：在画面 {report['hardsub_cover']['from'] * 100:.0f}% 以下检测到，已用黑条遮住，"
                   f"解说字幕放在黑条里（“画面”轨的“裁切: 矩形”滤镜，可调整或删除）。\n")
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
               + (f"换了附近画面 {review_stats['swapped']} 句；" if review_stats.get("swapped") else "") +
               f"最终仍对不上 {len(unresolved)} 句"
               + (f"（{'、'.join(u['id'] for u in unresolved[:8])}）" if unresolved else "") + "。\n"
               + _quote_budget_line(report) +
               f"原声复核：{len(qc)} 条候选，{sum(1 for d in qc if d.get('verdict') == 'ok')} 条通过，"
               f"{sum(1 for d in qc if d.get('extended'))} 条延长到说完。\n"
               f"镜头切点 {report.get('shot_cuts', 0)} 个，为防闪帧微调了 {report.get('flash_fixed', 0)} 段画面。\n"
               f"落后画面 3 秒以上的句子：重新对齐 {report['shift_repair']['repaired']} 句、删掉 "
               f"{report['shift_repair']['dropped']} 句，剩余 {report['shifted_over_3s']} 句。\n"
               f"未能对齐原片台词而删掉的句子：{len(unmatched)}。\n"
               + (f"顺序错乱（锚点跳到了后面的剧情）而删掉的句子：{len(report['out_of_order'])}。\n"
                  if report.get("out_of_order") else "")
               + _short_warning(report, s)
               + _long_warning(report, s)
               + _tail_untold_line(report)
               + _clarity_line(report)
               + _comprehension_line(report)
               + _extra_summary(report) + posters_lib.summary_line(report["posters"]) +
               f"工程已保存：{project}\n"
               f"中间文件（转写、场景、大纲、报告）：{work}\n"
               f"用时 {(time.time() - t_start) // 60:.0f} 分 {(time.time() - t_start) % 60:.0f} 秒，大模型调用 {writer.calls} 次，配音 {report['tts_chars']} 字。\n"
               f"各步骤用时：{Stages.text(report.get('timings') or {})}\n"
               + usage_lib.summary_line(report["llm_usage"])
               + export_line)
    return {"summary": summary, "project": str(project), "work_dir": str(work), "video": video, "llm_usage": report["llm_usage"],
            "export_job": export_job, "export_path": str(output_video(src)), "export_started": time.time(),
            "title": title,
            "duration_sec": report["duration_sec"], "narration_lines": len(narr_units), "quotes": report["quotes"]}
