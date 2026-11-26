"""MCP server that lets an AI agent edit video in AICut (Shotcut) by conversation.

Every tool goes through the editor's remote-control endpoint, so edits appear
live in the Shotcut window and are undoable (Ctrl+Z there, or the undo tool).

Times are in seconds. Clips are addressed by ``clip_uuid`` (stable across
edits) - get them from ``get_timeline``. Track 0 is the TOP of the stack.

Run:  uv run --directory <aicut>/sidecar aicut-mcp
"""

from __future__ import annotations

import json
import time
import logging
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image

from . import logs, pipelines
from .client import ShotcutClient, ShotcutError
from .config import Config
from .tasks import TaskManager

mcp = FastMCP(
    "aicut",
    instructions=(
        "Controls the AICut video editor (a Shotcut fork) running on this PC. "
        "Workflow: get_timeline -> edit with clip_uuid values -> snapshot to look at the "
        "result -> save_project. Times are seconds; track 0 is the top track. "
        "Use batch for multi-step edits so the user can undo them in one step. "
        "Ask the user before remove_clip with ripple or before discarding unsaved work. "
        "Effects: list_effects -> add_effect (presets such as glitch, vintage, ken_burns_in, "
        "slide_in_left, flash) or list_filters -> add_effect(filter_id=...); transitions between "
        "touching clips: add_transition. Check the result with snapshot. "
        "AI tools (auto_subtitle, voiceover, export_video) run as background tasks: if they "
        "return state 'running', poll task_status. AI settings live in config.toml (ai_status)."
    ),
)

_client: ShotcutClient | None = None
log = logging.getLogger("aicut.mcp")
_tasks = TaskManager()
_cfg: Config | None = None


def _config() -> Config:
    global _cfg
    if _cfg is None:
        _cfg = Config()
    return _cfg


async def _run_task(name: str, params: dict[str, Any], wait_sec: float) -> str:
    params = {k: v for k, v in params.items() if v is not None}
    task = _tasks.start(name, pipelines.runner(_config(), name, params))
    await _tasks.wait(task.id, wait_sec)
    return _text(task.to_dict())


async def _call(method: str, params: dict[str, Any] | None = None) -> Any:
    """Calls the editor, reconnecting once if Shotcut was restarted."""
    global _client
    params = {k: v for k, v in (params or {}).items() if v is not None}
    t0 = time.monotonic()
    for attempt in range(2):
        try:
            if _client is None or not _client.connected:
                _client = await ShotcutClient().connect()
            result = await _client.call(method, params)
            log.info("editor %s %s ok %.2fs", method, logs.brief(params, 80), time.monotonic() - t0)
            return result
        except ShotcutError as e:
            if e.code != -1 or attempt == 1:
                log.warning("editor %s %s failed (code %s): %s", method, logs.brief(params, 80), e.code, e)
                raise
            _client = None
        except OSError as e:
            if attempt == 1:
                raise ShotcutError(-1, f"cannot reach AICut/Shotcut: {e}") from e
            _client = None


def _text(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, indent=1)


def _commentary_bgm(no_bgm: bool, files: list[str] | None, library: str | None) -> dict[str, Any]:
    """The 'bgm' parameter of the commentary tasks. library = a music folder chosen for this film: every track comes
    from it (not from the folder of the settings, not from downloaded music)."""
    if no_bgm:
        return {"mode": "none"}
    if files:
        return {"mode": "files", "files": files}
    return {"mode": "auto", **({"library": library} if library else {})}


def _compact_timeline(state: dict) -> dict:
    """Shrinks timeline.state for the model: seconds only, no redundant fields."""
    def sec(t: dict | None) -> float | None:
        return None if t is None else t["sec"]

    tracks = []
    for t in state.get("tracks", []):
        clips = []
        for c in t["clips"]:
            if c.get("blank"):
                continue
            item = {
                "clip_uuid": c.get("uuid"),
                "index": c["clip"],
                "name": c.get("name"),
                "start": sec(c["start"]),
                "end": sec(c["end"]),
                "duration": sec(c["duration"]),
            }
            if "in" in c:
                item["source_in"] = sec(c["in"])
                item["source_out"] = sec(c["out"])
            for key in ("fade_in", "fade_out"):
                if key in c:
                    item[key] = sec(c[key])
            if c.get("transition"):
                item["transition"] = True
            if c.get("filters"):
                item["filters"] = [f.get("text") or f["name"] for f in c["filters"]]
            if c.get("resource"):
                item["file"] = c["resource"]
            clips.append(item)
        tracks.append({"track": t["index"], "name": t["name"], "type": t["type"],
                       "duration": sec(t["duration"]), "clips": clips,
                       **{k: True for k in ("mute", "hidden", "locked") if t.get(k)}})
    return {"fps": state.get("fps"), "duration": sec(state.get("duration")),
            "playhead": sec(state.get("position")), "tracks": tracks}


# --- project ---------------------------------------------------------------

@mcp.tool()
async def get_project_info() -> str:
    """Project file, unsaved flag, resolution/fps, duration and playhead."""
    return _text(await _call("project.info"))


@mcp.tool()
async def new_project(discard_unsaved: bool = False) -> str:
    """Close the current project and start an empty one.
    Fails if there are unsaved changes unless discard_unsaved=True (ask the user first)."""
    return _text(await _call("project.new", {"force": discard_unsaved}))


def check_file(path: str | None, what: str, suffixes: tuple[str, ...]) -> None:
    """Fail early, and tell the model which files really exist nearby (it tends to guess paths)."""
    if not path or not path.strip():
        return
    p = Path(path.strip().strip('"'))
    if p.exists():
        return
    folder = p.parent
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    found = sorted({x.relative_to(folder).as_posix() for pat in ("*", "*/*") for x in folder.glob(pat)
                    if x.is_file() and x.suffix.lower() in suffixes})[:15]
    where = f"离它最近的存在的文件夹是 {folder}，" + (f"里面有 {what} 文件：{'、'.join(found)}" if found
                                                     else f"里面没有 {what} 文件")
    raise ValueError(f"找不到文件 {path}。{where}。路径只能用实际存在的，不要猜。")


@mcp.tool()
async def open_project(path: str, discard_unsaved: bool = False) -> str:
    """Open a Shotcut project (.mlt) file.
    Fails if there are unsaved changes unless discard_unsaved=True (ask the user first)."""
    check_file(path, ".mlt", (".mlt",))
    return _text(await _call("project.open", {"path": path, "force": discard_unsaved}))


@mcp.tool()
async def save_project(path: str | None = None) -> str:
    """Save the project. 'path' (.mlt) is required the first time."""
    return _text(await _call("project.save", {"path": path}))


# --- timeline --------------------------------------------------------------

@mcp.tool()
async def get_timeline() -> str:
    """All tracks and clips with clip_uuid, start/end on the timeline (seconds),
    source in/out, fades, filters/text. Call this before editing."""
    return _text(_compact_timeline(await _call("timeline.state", {"blanks": True})))


@mcp.tool()
async def add_media(
    path: str,
    mode: Literal["append", "insert", "overwrite"] = "append",
    track: int | None = None,
    start_sec: float | None = None,
    source_in_sec: float | None = None,
    source_out_sec: float | None = None,
    duration_sec: float | None = None,
) -> str:
    """Put a video, audio or image file on the timeline.
    append: at the end of the track (default: main video track, or first audio track for audio).
    insert: at start_sec, pushing later clips right. overwrite: at start_sec, replacing content.
    source_in/out_sec pick a sub-range of the file; duration_sec sets image length."""
    params = {"path": path, "mode": mode, "track": track, "position_sec": start_sec,
              "in_sec": source_in_sec, "out_sec": source_out_sec, "duration_sec": duration_sec}
    return _text(await _call("timeline.insert", params))


@mcp.tool()
async def add_text(
    text: str,
    start_sec: float,
    duration_sec: float,
    track: int | None = None,
    font: str = "Microsoft YaHei",
    color: str = "#ffffffff",
    outline_color: str = "#aa000000",
    outline: int = 3,
    background: str = "#00000000",
    size_px: int | None = None,
    halign: Literal["left", "center", "right"] = "center",
    valign: Literal["top", "middle", "bottom"] = "middle",
    box: str = "5%/72%:90%x20%",
) -> str:
    """Add a title/caption clip on an overlay track above the video.
    Colors are #AARRGGBB. 'box' is the text area 'x/y:WxH' in % of the frame
    (default: lower band, subtitle style; use '5%/5%:90%x20%' for a top title,
    '10%/35%:80%x30%' for a centered title). Without size_px the text is scaled to fit the box."""
    params = {"text": text, "position_sec": start_sec, "duration_sec": duration_sec, "track": track,
              "font": font, "color": color, "outline_color": outline_color, "outline": outline,
              "bg_color": background, "size": size_px, "halign": halign, "valign": valign,
              "geometry": box}
    return _text(await _call("timeline.add_text", params))


@mcp.tool()
async def add_track(kind: Literal["video", "audio"] = "video") -> str:
    """Add an empty track. Note: adding a video track shifts track indexes (new one is on top)."""
    return _text(await _call("timeline.add_track", {"type": kind}))


@mcp.tool()
async def split_clip(clip_uuid: str, at_sec: float) -> str:
    """Split a clip at an absolute timeline time (must be inside the clip)."""
    return _text(await _call("timeline.split", {"uuid": clip_uuid, "position_sec": at_sec}))


@mcp.tool()
async def trim_clip(
    clip_uuid: str,
    edge: Literal["in", "out"],
    new_edge_sec: float | None = None,
    shorten_by_sec: float | None = None,
    ripple: bool = False,
) -> str:
    """Trim the start ('in') or end ('out') of a clip, either to an absolute timeline
    time (new_edge_sec) or by an amount (shorten_by_sec; negative extends).
    ripple=True shifts the following clips to close/open the gap."""
    params = {"uuid": clip_uuid, "edge": edge, "position_sec": new_edge_sec,
              "delta_sec": shorten_by_sec, "ripple": ripple}
    return _text(await _call("timeline.trim", params))


@mcp.tool()
async def move_clip(clip_uuid: str, start_sec: float, to_track: int | None = None,
                    ripple: bool = False) -> str:
    """Move a clip so it starts at start_sec, optionally to another track of the same kind."""
    params = {"uuid": clip_uuid, "position_sec": start_sec, "to_track": to_track, "ripple": ripple}
    return _text(await _call("timeline.move", params))


@mcp.tool()
async def remove_clip(clip_uuid: str, ripple: bool = True) -> str:
    """Delete a clip. ripple=True closes the gap (later clips move left); False leaves a gap."""
    return _text(await _call("timeline.remove", {"uuid": clip_uuid, "ripple": ripple}))


@mcp.tool()
async def set_fade(clip_uuid: str, fade_in_sec: float | None = None,
                   fade_out_sec: float | None = None) -> str:
    """Set fade-in and/or fade-out duration of a clip (0 removes the fade)."""
    params = {"uuid": clip_uuid, "in_sec": fade_in_sec, "out_sec": fade_out_sec}
    return _text(await _call("timeline.fade", params))


# --- effects / transitions -------------------------------------------------

def _target(clip_uuid: str | None, track: int | None) -> dict[str, Any]:
    if clip_uuid:
        return {"uuid": clip_uuid}
    if track is not None:
        return {"track": track}
    raise ShotcutError(-32602, "give clip_uuid (one clip) or track (the whole track)")


@mcp.tool()
async def list_effects() -> str:
    """Named effect presets for add_effect - looks (glitch, vintage, cinematic, cyberpunk, dreamy,
    black_white, comic, sketch, ...), motions (ken_burns_in, pan_left, slide_in_left, pop_in, ...)
    and accents (flash, glitch_burst, drop_shadow, circle) - plus the transition types for
    add_transition."""
    from . import effects

    return _text(effects.catalog())


@mcp.tool()
async def list_filters(search: str | None = None) -> str:
    """Every video filter of this build (id, Chinese name, MLT service, keyframable params with
    property names and ranges), for add_effect(filter_id=..., properties=...) when no preset fits.
    'search' matches the name, id or keywords (e.g. '模糊', 'mask', 'text')."""
    res = await _call("filter.catalog", {"search": search})
    return _text(res)


@mcp.tool()
async def add_effect(
    effect: str | None = None,
    clip_uuid: str | None = None,
    clip_uuids: list[str] | None = None,
    track: int | None = None,
    intensity: float = 0.6,
    duration_sec: float | None = None,
    filter_id: str | None = None,
    properties: dict[str, Any] | None = None,
) -> str:
    """Add a visual effect to a clip (clip_uuid), several clips (clip_uuids) or a whole track
    (track). effect = a preset name from list_effects; intensity 0..1; duration_sec = length of
    the entrance/exit/flash for motions and accents. Or pass filter_id (from list_filters) and
    properties for one raw filter; animate a property with an MLT keyframe string such as
    '0=0; :1.0=1; -1=0' (first frame, 1 s in, last frame). One undo step; the filters appear in
    Shotcut's Filters panel where the user can fine-tune them. Check the look with snapshot."""
    from . import effects

    if effect:
        try:
            specs = effects.build(effect, intensity, duration_sec)
        except KeyError:
            raise ShotcutError(-32602, f"unknown effect '{effect}'; see list_effects") from None
        label = f"AI 特效：{effects.PRESETS[effect].label}"
    elif filter_id:
        specs = [{"id": filter_id, "properties": properties or {}}]
        label = f"AI 滤镜：{filter_id}"
    else:
        raise ShotcutError(-32602, "give effect (preset) or filter_id")
    targets = [{"uuid": u} for u in (clip_uuids or [])] or [_target(clip_uuid, track)]
    calls = [{"method": "filter.add", "params": {**t, **spec}} for t in targets for spec in specs]
    res = await _call("edit.batch", {"calls": calls, "label": label})
    last: dict[str, dict] = {}
    for call, r in zip(calls, res.get("results", [])):
        key = call["params"].get("uuid") or f"track {call['params'].get('track')}"
        last[key] = {"filters": [f"{f['index']}:{f['name']}" for f in r.get("filters", [])]}
    return _text({"added": len(calls), "targets": last})


@mcp.tool()
async def get_effects(clip_uuid: str | None = None, track: int | None = None) -> str:
    """The filters on a clip or track in Filters-panel order, with index and current properties
    (for set_effect / remove_effect)."""
    return _text(await _call("filter.list", _target(clip_uuid, track)))


@mcp.tool()
async def set_effect(index: int, properties: dict[str, Any], clip_uuid: str | None = None,
                     track: int | None = None) -> str:
    """Change properties of the filter at 'index' (see get_effects); null unsets a property.
    Values may be MLT keyframe strings. Undoable."""
    return _text(await _call("filter.set", {**_target(clip_uuid, track), "index": index,
                                            "properties": properties}))


@mcp.tool()
async def remove_effect(index: int, clip_uuid: str | None = None, track: int | None = None) -> str:
    """Remove the filter at 'index' (see get_effects). Undoable."""
    return _text(await _call("filter.remove", {**_target(clip_uuid, track), "index": index}))


@mcp.tool()
async def add_transition(clip_uuids: list[str], duration_sec: float = 1.0, type: str = "dissolve",
                         softness: float = 0.2, ripple: bool = True) -> str:
    """Add a transition BEFORE each listed clip, blending it with the previous clip on the same
    track (the clip moves left by duration_sec so the two overlap; ripple=True moves the later
    clips too, so the track gets shorter by duration_sec per transition). type: dissolve or a wipe
    from list_effects ('random' picks a different wipe each time); softness 0..1 softens the
    wipe edge. Both clips must touch and be longer than the transition. One undo step."""
    import random

    from . import effects

    rng = random.Random()
    calls = []
    for uuid in clip_uuids:
        try:
            resource = effects.transition_resource(type, rng)
        except KeyError:
            raise ShotcutError(-32602, f"unknown transition type '{type}'; see list_effects") from None
        params: dict[str, Any] = {"uuid": uuid, "duration_sec": duration_sec, "ripple": ripple,
                                  "resource": resource}
        if resource:
            params["softness"] = softness
        calls.append({"method": "timeline.add_transition", "params": params})
    res = await _call("edit.batch", {"calls": calls, "label": "AI 转场"})
    out = []
    for r in res.get("results", []):
        t = r.get("transition", {})
        out.append({"transition": {"track": t.get("track"), "index": t.get("clip"),
                                   "uuid": t.get("uuid"), "wipe": t.get("resource") or "dissolve",
                                   "start": (t.get("start") or {}).get("sec"),
                                   "duration": (t.get("duration") or {}).get("sec")}})
    return _text({"added": len(out), "transitions": out})


@mcp.tool()
async def set_transition(type: str | None = None, transition_uuid: str | None = None,
                         track: int | None = None, index: int | None = None,
                         softness: float | None = None, invert: bool | None = None) -> str:
    """Change an existing transition (get_timeline lists them with transition=true): its wipe
    type, edge softness or direction (invert). Address it by transition_uuid or track + index."""
    from . import effects

    params: dict[str, Any] = {"uuid": transition_uuid} if transition_uuid else {"track": track, "clip": index}
    if type:
        try:
            params["resource"] = effects.transition_resource(type)
        except KeyError:
            raise ShotcutError(-32602, f"unknown transition type '{type}'; see list_effects") from None
    if softness is not None:
        params["softness"] = softness
    if invert is not None:
        params["invert"] = invert
    return _text(await _call("timeline.set_transition", params))


# --- viewing ---------------------------------------------------------------

@mcp.tool()
async def snapshot(at_sec: float | None = None, width: int = 640) -> list:
    """Render the composited timeline frame at at_sec (default: playhead) and return the image,
    so you can check framing, text placement and content."""
    result = await _call("preview.snapshot", {"position_sec": at_sec, "width": width})
    return [Image(path=result["path"]), _text(result)]


@mcp.tool()
async def export_frame(path: str, at_sec: float | None = None) -> str:
    """Save one frame of the timeline at full project resolution as an image (.png / .jpg / .webp),
    e.g. a single photo with effects applied. Default time: the playhead."""
    info = await _call("project.info")
    width = (info.get("profile") or {}).get("width") or 1920
    return _text(await _call("preview.snapshot", {"position_sec": at_sec, "width": width, "path": path}))


@mcp.tool()
async def seek(at_sec: float) -> str:
    """Move the playhead in the editor window."""
    return _text(await _call("player.seek", {"position_sec": at_sec}))


@mcp.tool()
async def play() -> str:
    """Start playback in the editor window."""
    return _text(await _call("player.play"))


@mcp.tool()
async def pause() -> str:
    """Pause playback."""
    return _text(await _call("player.pause"))


# --- undo / batch ----------------------------------------------------------

@mcp.tool()
async def undo(steps: int = 1) -> str:
    """Undo the last edit(s)."""
    return _text(await _call("edit.undo", {"steps": steps}))


@mcp.tool()
async def redo(steps: int = 1) -> str:
    """Redo previously undone edit(s)."""
    return _text(await _call("edit.redo", {"steps": steps}))


@mcp.tool()
async def edit_history() -> str:
    """The undo history and current position."""
    return _text(await _call("edit.history"))


@mcp.tool()
async def batch(calls: list[dict[str, Any]], label: str = "AI edit") -> str:
    """Run several low-level editor calls as ONE undo step; everything is rolled back on the
    first failure. Each call is {"method": "...", "params": {...}} using raw method names
    (timeline.insert, timeline.split, timeline.trim, timeline.move, timeline.remove,
    timeline.fade, timeline.add_text). Raw params use 'uuid', and times as '<name>_sec'
    (e.g. position_sec, delta_sec, in_sec). See call_method('system.methods')."""
    return _text(await _call("edit.batch", {"calls": calls, "label": label}))


@mcp.tool()
async def call_method(method: str, params: dict[str, Any] | None = None) -> str:
    """Escape hatch: call any raw editor method (list them with method='system.methods')."""
    return _text(await _call(method, params or {}))


# --- subtitles / AI ----------------------------------------------------------

@mcp.tool()
async def list_subtitles(with_items: bool = False, track_name: str | None = None) -> str:
    """Subtitle tracks of the project; with_items=True includes every cue (start/end sec, text)."""
    return _text(await _call("subtitles.list", {"items": with_items, "name": track_name}))


@mcp.tool()
async def import_subtitles(srt_path: str | None = None, srt_text: str | None = None,
                           track_name: str = "字幕", offset_sec: float | None = None,
                           show_on_video: bool = True) -> str:
    """Import an SRT (file or text) as a new subtitle track, optionally burned onto the video
    with the configured subtitle style. Use this for subtitles you wrote or translated yourself."""
    check_file(srt_path, "字幕", (".srt", ".vtt"))
    res = await _call("subtitles.import", {"path": srt_path, "srt": srt_text, "name": track_name,
                                           "offset_sec": offset_sec})
    if show_on_video:
        await _call("subtitles.burn_in", {"name": res["name"], **pipelines.subtitle_style(_config())})
        res["burned_in"] = True
    return _text(res)


@mcp.tool()
async def auto_subtitle(engine: Literal["local", "openai"] | None = None,
                        language: Literal["zh", "yue", "en", "ja", "ko", "auto"] | None = None,
                        track_name: str = "AI 字幕", show_on_video: bool = True,
                        audio_tracks: list[int] | None = None, wait_sec: float = 50) -> str:
    """Speech-to-text subtitles for the whole timeline: exports the audio, transcribes it with
    the local GPU Whisper ('local') or the OpenAI-compatible API ('openai'), and imports the
    result as a new subtitle track (shown on the video by default). Defaults come from the
    AI settings. Returns the task; if still 'running', call task_status."""
    return await _run_task("auto_subtitle", {"engine": engine, "language": language,
                                             "track_name": track_name, "burn_in": show_on_video,
                                             "tracks": audio_tracks}, wait_sec)


@mcp.tool()
async def voiceover(text: str, start_sec: float | None = None,
                    engine: Literal["azure", "openai", "edge"] | None = None,
                    voice: str | None = None, style: str | None = None,
                    rate_percent: float | None = None,
                    with_subtitles: bool = True, show_on_video: bool = True,
                    wait_sec: float = 50) -> str:
    """Narrate a script with TTS (Azure / OpenAI-compatible / Edge) sentence by sentence, put the
    audio on a free audio track at start_sec (default: playhead) and, by default, add matching
    subtitles. Pick voice/style values from list_voices (style is Azure-only, e.g. 'cheerful')."""
    return await _run_task("voiceover", {"text": text, "position_sec": start_sec, "engine": engine,
                                         "voice": voice, "style": style, "rate": rate_percent,
                                         "subtitles": with_subtitles, "burn_in": show_on_video}, wait_sec)


@mcp.tool()
async def list_voices(engine: Literal["azure", "edge", "openai"] = "azure",
                      search: str | None = None, gender: Literal["Female", "Male"] | None = None,
                      locale_prefix: str = "zh") -> str:
    """TTS voices for voiceover: value (pass as 'voice'), Chinese name, gender, locale and the
    Azure emotion styles each voice supports. Filter by text, gender and locale prefix
    (e.g. 'zh', 'zh-CN', 'en', or '' for all)."""
    from .ai.voices import list_voices as catalog

    voices = await catalog(_config(), engine)
    out = []
    for v in voices:
        if locale_prefix and not (v["locale"].startswith(locale_prefix) or v["locale"] == "multi"):
            continue
        if gender and v["gender"] != gender:
            continue
        if search and search.lower() not in (v["label"] + v["value"]).lower():
            continue
        out.append({"voice": v["value"], "name": v["name"], "gender": v["gender"], "locale": v["locale"],
                    "styles": [s["value"] for s in v["styles"]]})
    return _text({"engine": engine, "count": len(out), "voices": out[:150]})


@mcp.tool()
async def export_video(path: str, vcodec: str = "auto", crf: int = 20,
                       width: int | None = None, height: int | None = None,
                       wait_sec: float = 50) -> str:
    """Render the timeline to a video file (e.g. D:\\out\\final.mp4). Runs in Shotcut's Jobs panel.
    vcodec 'auto' (default) renders on the NVIDIA GPU (NVENC) when there is one and on the CPU (x264, crf) otherwise or when
    the GPU encoder cannot be opened; any other value (libx264, h264_nvenc, ...) is used as given."""
    return await _run_task("export", {"path": path, "vcodec": vcodec, "crf": crf,
                                      "width": width, "height": height}, wait_sec)


@mcp.tool()
async def make_commentary(source: str, kind: Literal["film", "recap"] = "film",
                          target_minutes: float | None = None, mode: Literal["story", "essay"] = "story",
                          title: str | None = None, hook_style: str = "auto", hook_note: str = "",
                          ending_style: str = "auto", ending_note: str = "",
                          bgm_files: list[str] | None = None, no_bgm: bool = False, bgm_library: str | None = None,
                          voice: str | None = None, rate_percent: float | None = None,
                          start_sec: float | None = None, credits_start_sec: float | None = None,
                          finale: bool = True, extra: str = "", visual_review: bool | None = None, visual_gaps: bool = True, video_model: bool | None = None, subtitle_ocr: bool | None = None,
                          previous_episode: str | None = None, excluded: str | None = None,
                          story_only: bool = False, story_text: str | None = None,
                          play_scenes: int | None = None, play_max_sec: float | None = None,
                          face_id: bool | None = None, imdb_id: str = "",
                          export: bool = True, wait_sec: float = 50) -> str:
    """One-click commentary video (电影深度解说 / 剧集解说) from a movie or episode file: full-film
    GPU transcription -> LLM dossier and 4-act plan -> Scene-First narration bound to real dialogue
    -> Azure narration at 1.22x -> original-audio quote inserts -> per-act BGM -> AI visual check
    -> a new editable timeline with subtitles, saved as a project -> the finished MP4
    (export=true, default: '<source name>-解说.mp4' next to the source; result 'video'). Takes many
    minutes; poll task_status. For several episodes of a series use make_commentary_series.
    It REPLACES the open project (fails if it has unsaved changes) - ask the user first.
    hook_style: auto|suspense_question|result_first|counter_intuitive|ask_audience|detail_mystery|quote_open.
    ending_style: auto|landing|question|warm|reflect|light|echo. bgm_files: one per act (cycled);
    omit for automatic picks from the BGM library (a different draw each time, among the tracks that fit each
    act's mood). bgm_library: a music folder for this film - every track then comes from that folder only.
    For kind='recap': previous_episode = the
    previous episode's file (its ending opens this commentary as 前情承接, and this episode's
    opening song and "previously on" are found by comparing the sound and skipped); excluded =
    extra ranges never to use, e.g. "0:00-1:30, 2:10-2:40".
    Before the narration is written the whole story is put into an event chain (事件链, one line per event
    "E012 | 34:23 | 3 | what happened"; 3 = must be told), jumps between neighbouring events are looked at again
    in the footage, and the narration is checked against it. story_only=true stops there and returns
    'story_text' (no project is touched, no unsaved-changes check); pass the text back, edited, as
    story_text to write the commentary from it (let the user read it first when asked to).
    subtitle_ocr: true = hard subtitles on the picture are read as text and put next to the transcript (names and
    meaning follow the subtitle; dialogue the transcript missed is recovered); false = transcript only; omit = the setting.
    video_model: true = long wordless sequences, sudden events and claimed deaths are watched as video by the
    video model (AI settings > 一键解说 > 用视频模型看画面); false = stills only; omit = the setting.
    The film's own voice is used wherever a quoted line can be heard clearly (quotes of up to 14 s, about one for every
    30 s of commentary at most). play_scenes (高潮留白段): the few most intense scenes of the film (15~40 s each) are
    not narrated at all - the narrator stops, the film plays by itself with its own sound, the dialogue is shown as
    Chinese subtitles and the music is off; the line before sets it up, the line after takes it up. None = automatic
    (about one for every 7 minutes of commentary, none under 5 minutes), 0 = off, n = at most n. play_max_sec: the
    longest scene (default 40).
    face_id (人脸识别认人): the faces of the film are found locally and grouped, so the picture descriptions name who is
    on screen instead of "the man in black"; series: the named faces are kept next to the episodes (aicut-faces.json) for
    the next episode. None = the setting. imdb_id: the IMDb title (e.g. tt1234567) for the cast portraits, when the
    search by name cannot find it (a Chinese file or folder name)."""
    params = {"source": source, "kind": kind, "face_id": face_id, "imdb_id": imdb_id, "target_minutes": target_minutes, "mode": mode,
              "play_scenes": play_scenes, "play_max_sec": play_max_sec,
              "story_only": story_only, "story_text": story_text or "",
              "title": title, "hook_style": hook_style, "hook_note": hook_note, "ending_style": ending_style,
              "ending_note": ending_note, "voice": voice, "rate": rate_percent, "start_sec": start_sec,
              "cutoff_sec": credits_start_sec, "finale": finale, "extra": extra,
              "visual_review": visual_review, "visual_gaps": visual_gaps, "video_model": video_model, "subtitle_ocr": subtitle_ocr, "prev_source": previous_episode, "excluded": excluded,
              "export": export,
              "bgm": _commentary_bgm(no_bgm, bgm_files, bgm_library)}
    return await _run_task("commentary", params, wait_sec)


@mcp.tool()
async def make_theme_commentary(source: str, target_minutes: float | None = None, title: str | None = None,
                                themes_only: bool = False, theme_index: int | None = None, theme_text: str | None = None,
                                theme_hint: str = "", script_only: bool = False, script_text: str | None = None,
                                story_text: str | None = None, humor: Literal["none", "light", "more"] = "light",
                                quotes: bool = True, original_sound: bool = True, hook_note: str = "",
                                ending_note: str = "", extra: str = "", fill: bool = True, fast_cut: bool = True,
                                bgm_files: list[str] | None = None, no_bgm: bool = False, bgm_library: str | None = None,
                                voice: str | None = None, rate_percent: float | None = None,
                                start_sec: float | None = None, credits_start_sec: float | None = None,
                                visual_review: bool | None = None, visual_gaps: bool = True, video_model: bool | None = None, subtitle_ocr: bool | None = None,
                                play_scenes: int | None = None, play_max_sec: float | None = None,
                                face_id: bool | None = None, imdb_id: str = "",
                                discard_unsaved: bool = False, export: bool = True, wait_sec: float = 50) -> str:
    """主题解说 (theme-style commentary) of ONE film: a commentary that makes a point, not a retelling. Separate from
    make_commentary (that one keeps the film's time line and tells the story event by event; this one is left alone).
    The film is read once (transcript, silent stretches, event chain: shared cache with make_commentary), then:
    1. THEMES: the model proposes 3 themes (title, one-sentence thesis, angle, the event it turns on, the cold-open event,
       main-line events to keep and side events to drop, where the closing words land, music mood). For a film with
       flashbacks, backstory or stories the characters tell, the events are first sorted into three time lines (present /
       past / imagined; the theme text shows them as '时间线：过去 E004-E012；想象 E040-E050') and the theme has a
       '结构': 原片顺序 (the film's order), 过去在前 (the past first, then the present), or 现在-过去-现在 (the present's
       opening, the past, the rest of the present). Every beat tells one time line, the narrator says when the time line
       changes, and a told story is not narrated as if it had happened. Both lines can be corrected in theme_text.
    2. STRUCTURE + LINES: a cold open taken from the middle of the film, the story told on the main line with the comments of a
       narrator who has a view (warm, thoughtful; quotes of the characters; no stock intensifiers; a light touch of humour),
       and closing words in the first person. The time line of the film is NOT kept. Facts are checked against the event chain.
    3. PICTURE: every line gets its own stretch of the film, never shown twice, cut into shots of 2~3 s where the film cuts;
       HDR (PQ/HLG) is tone-mapped to SDR, black bars are cut and the picture is cropped around its centre to 16:9
       (fill=true). Horizontal output only.
    Steps for the user to choose from: call with themes_only=true -> 'themes_text' (3 themes + the event chain in
    'event_chain'); show them, let the user pick (theme_index=1..3) or edit one (pass the edited block as theme_text).
    script_only=true stops after the lines are written and returns 'script_text' (one line per sentence:
    "L012 | B3 | 34:23 | fact | E031 | text"; the time is where in the film its picture starts); pass it back, edited, as
    script_text to voice and build exactly that. Without these the first (recommended) theme is used and everything is made
    in one go: new project, saved next to the work files, MP4 '<source name>-主题解说.mp4' (result 'video').
    target_minutes defaults to 20; rate_percent is the speech speed. humor: none|light|more. quotes=false: no verbatim lines of
    the characters. original_sound (default true): the film's own sound is otherwise muted; with it, the quote lines play the
    character's own voice wherever it can be heard (up to 14 s each, about 2 per minute of commentary at most): the spoken
    line is found in the transcript near the quote's time, re-listened to, shown with the narrator's Chinese wording as the
    subtitle, the music is ducked under it. A quote whose original is not found stays with the narrator.
    play_scenes (高潮留白段): the few most intense scenes of the film (15~40 s each, chosen before the lines are written,
    usually the core reveal) are not narrated at all: the narrator stops, the film plays by itself with its own sound, its
    dialogue is shown as Chinese subtitles and the music is off. The script has them as 'scene' rows with the range
    ('[原声播放 34:23.0-35:01.5]'), which can be edited or deleted in script_text. None = automatic (about one for every
    7 minutes of commentary, none under 5 minutes), 0 = off, n = at most n. play_max_sec: the longest scene (default 40).
    hook_note / ending_note / extra: wishes for the opening, the closing words, or anything else.
    It REPLACES the open project (fails if it has unsaved changes) - ask the user first. Takes about as long as make_commentary
    (HDR films: add about the length of the finished video for converting the footage); poll task_status.
    face_id / imdb_id: as for make_commentary (人脸识别认人 and the IMDb cast portraits; the same cache files)."""
    params = {"source": source, "target_minutes": target_minutes, "face_id": face_id, "imdb_id": imdb_id, "title": title, "themes_only": themes_only,
              "theme_index": theme_index, "theme_text": theme_text or "", "theme_hint": theme_hint,
              "script_only": script_only, "script_text": script_text or "", "story_text": story_text or "",
              "play_scenes": play_scenes, "play_max_sec": play_max_sec,
              "humor": humor, "quotes": quotes, "orig_quotes": original_sound, "hook_note": hook_note,
              "ending_note": ending_note, "extra": extra, "fill": fill, "fast_cut": fast_cut, "voice": voice, "rate": rate_percent, "start_sec": start_sec,
              "cutoff_sec": credits_start_sec, "visual_review": visual_review, "visual_gaps": visual_gaps, "video_model": video_model, "subtitle_ocr": subtitle_ocr,
              "force": discard_unsaved, "export": export,
              "bgm": _commentary_bgm(no_bgm, bgm_files, bgm_library)}
    return await _run_task("commentary_theme", params, wait_sec)


@mcp.tool()
async def make_commentary_series(episodes: list[str], previous_episode: str | None = None,
                                 finale_last: bool = True, skip_done: bool = True,
                                 target_minutes: float | None = None, mode: Literal["story", "essay"] = "story",
                                 title: str | None = None, hook_style: str = "auto", hook_note: str = "",
                                 ending_style: str = "auto", ending_note: str = "",
                                 bgm_files: list[str] | None = None, no_bgm: bool = False, bgm_library: str | None = None,
                                 voice: str | None = None, rate_percent: float | None = None,
                                 extra: str = "", visual_review: bool | None = None, visual_gaps: bool = True, video_model: bool | None = None, subtitle_ocr: bool | None = None,
                                 play_scenes: int | None = None, play_max_sec: float | None = None,
                                 face_id: bool | None = None, imdb_id: str = "",
                                 discard_unsaved: bool = False, wait_sec: float = 50) -> str:
    """剧集解说 for several episodes (or a whole season) in ONE background task: 'episodes' = episode
    files and/or folders (all video files inside), put in episode order (S01E03 / 第3集 / natural
    order). Each episode is a complete, independent make_commentary run that ends with its MP4
    ('<episode name>-解说.mp4' next to the episode); episode N automatically uses episode N-1 as
    previous_episode (前情承接 + skipping its opening song / "previously on"), and the character
    names found so far are passed on so they stay the same. previous_episode = the episode before
    the first one (when starting in the middle of a season). finale_last: the last listed episode
    is the series finale (ending with 全剧终; the others end on a cliffhanger). skip_done: episodes
    that already have their '-解说.mp4' are skipped, so running it again only does the missing ones.
    title = the series name (each episode becomes "<title> 第N集"). A failed episode is reported
    and the next one goes on. The MP4 of an episode is rendered in the background while the next episode is being
    made (only the last one is waited for), so a series takes about the sum of the episodes minus their exports.
    Takes about as long as one make_commentary per episode: poll
    task_status. Replaces the open project (fails on unsaved changes unless discard_unsaved).
    face_id / imdb_id: as for make_commentary (the IMDb title is kept in aicut-cast.json for the later episodes)."""
    params = {"episodes": episodes, "face_id": face_id, "imdb_id": imdb_id, "prev_source": previous_episode or "", "finale_last": finale_last,
              "skip_done": skip_done, "target_minutes": target_minutes, "mode": mode, "title": title or "",
              "hook_style": hook_style, "hook_note": hook_note, "ending_style": ending_style,
              "ending_note": ending_note, "voice": voice, "rate": rate_percent, "extra": extra,
              "visual_review": visual_review, "visual_gaps": visual_gaps, "video_model": video_model, "subtitle_ocr": subtitle_ocr, "force": discard_unsaved,
              "play_scenes": play_scenes, "play_max_sec": play_max_sec,
              "bgm": _commentary_bgm(no_bgm, bgm_files, bgm_library)}
    return await _run_task("commentary_series", params, wait_sec)


@mcp.tool()
async def merge_commentary_series(videos: list[str], title: str = "", output: str | None = None,
                                  drop_intro: bool = True, drop_finale: bool = True, drop_tail_lines: int = 0,
                                  fade_sec: float = 0.4, chapters: bool = True, episode_label: bool = True,
                                  wait_sec: float = 50) -> str:
    """合并剧集解说: join the finished per-episode commentary videos ('<episode>-解说.mp4', from
    make_commentary / make_commentary_series) into ONE complete-season video. 'videos' = the mp4 files
    and/or folders holding them (episode order from the file names). It does not just concatenate:
    using each episode's saved generation report it cuts, from every episode but the first, the
    前情承接 (previous episode replayed) and the opening hook teaser (drop_intro), and from every
    episode but the last the 终章/全剧终 closing lines (drop_finale) and optionally the last
    drop_tail_lines narration lines (the cliff-hanger sentences). An episode whose report does not
    match its video is joined whole (with a note). fade_sec = extra fade out/in at each join (0 = none);
    chapters = chapter markers in the mp4 plus '<name>-分集时间.txt'. episode_label = show the episode
    being introduced ('第N集', from the file name) as a text in the top right corner of every episode (needs a CJK
    font; config [merge] font names one). output = the mp4 path (default:
    '<title>-全集解说.mp4' next to the first episode). Works on the files with ffmpeg, the open
    project is untouched. Result 'video'. Long (re-encodes everything): poll task_status."""
    params = {"videos": videos, "title": title, "output": output or "", "drop_intro": drop_intro,
              "drop_finale": drop_finale, "drop_tail": drop_tail_lines, "fade_sec": fade_sec, "chapters": chapters,
              "episode_label": episode_label}
    return await _run_task("merge_series", params, wait_sec)


@mcp.tool()
async def make_photo_video(images: list[str], orientation: Literal["landscape", "portrait", "square"] = "landscape",
                           seconds_per_photo: float = 3.0, order: Literal["given", "time", "ai"] = "given",
                           fit: Literal["blur", "crop", "fit"] = "blur", look: str = "auto",
                           motion: str = "auto", transition: str = "random", transition_sec: float = 0.8,
                           music: str | None = None, no_music: bool = False, beat_sync: bool = True,
                           title: str = "", no_title: bool = False, captions: bool = False,
                           narration: bool = False, voice: str | None = None, extra: str = "",
                           discard_unsaved: bool = False, export: bool = True, wait_sec: float = 50) -> str:
    """One-click photo video (一键图片成片): photo files and/or folders -> a NEW editable project
    with every photo fitted to the frame (fit: blur = blurred background, crop, fit = black bars),
    alternating motion (or one motion preset / 'none'), transitions between photos ('random'
    wipes, 'dissolve', any type from list_effects, or 'none'), a colour look on the whole track
    ('auto' = AI picks, 'none', or a look preset), music from the BGM library picked by the
    photos' mood (or music=<file>, or no_music) with transitions cut on the beat, an AI title
    (or title=..., or no_title), optional AI captions per photo, or AI narration (TTS) with
    subtitles. order: given | time (EXIF capture time) | ai (story order). Ends with the finished
    MP4 next to the project (export=true, default; result 'video'). REPLACES the open
    project (fails on unsaved changes) - ask the user first. Background task: poll task_status."""
    bgm = {"mode": "none"} if no_music else ({"mode": "files", "files": [music]} if music else {"mode": "auto"})
    params = {"images": images, "orientation": orientation, "seconds": seconds_per_photo, "order": order,
              "fit": fit, "look": look, "motion": motion, "transition": transition,
              "transition_sec": transition_sec, "bgm": bgm, "beat_sync": beat_sync, "title": title,
              "title_mode": "none" if no_title else ("text" if title else "auto"), "captions": captions,
              "narration": narration, "voice": voice, "extra": extra, "force": discard_unsaved,
              "export": export}
    return await _run_task("photo_video", params, wait_sec)


@mcp.tool()
async def make_photo_effect(image: str, presets: list[str], intensity: float = 0.6,
                            output: Literal["preview", "image", "gif", "mp4"] = "image",
                            path: str | None = None, duration_sec: float = 5.0,
                            discard_unsaved: bool = False, wait_sec: float = 50) -> str:
    """One photo + effect presets (names from list_effects, e.g. ["vintage", "ken_burns_in"])
    -> output: 'preview' (a snapshot path to show), 'image' (full resolution JPG/PNG), 'gif' or
    'mp4' (duration_sec long, for motion/animated presets). path defaults to '<photo>-特效.<ext>'
    next to the photo. Makes a NEW project at the photo's resolution (fails on unsaved changes
    unless discard_unsaved - ask the user first). For step-by-step work on the open project use
    add_effect + export_frame instead."""
    params = {"image": image, "presets": presets, "intensity": intensity, "output": output, "path": path,
              "duration": duration_sec, "force": discard_unsaved}
    return await _run_task("photo_effect", params, wait_sec)


@mcp.tool()
async def check_video(path: str | None = None, target: Literal["web", "broadcast"] = "web",
                      fix_loudness: bool = False, wait_sec: float = 50) -> str:
    """Quality check (成片质检): renders the timeline (or measures a finished file at 'path') and
    reports overall loudness vs the target (web -14 LUFS / broadcast -23), true peak / clipping,
    sudden loud passages, silent gaps, black frames and long frozen pictures, with times; for the
    timeline, problems are added as markers ("AI质检..."). fix_loudness adds an undoable Gain
    filter on every audio track so the whole mix meets the target without clipping."""
    return await _run_task("qc", {"path": path, "target": target, "fix": fix_loudness}, wait_sec)


@mcp.tool()
async def rough_cut(mode: Literal["silence", "retakes", "script"] = "silence", script: str = "",
                    min_silence_sec: float = 0.6, threshold_db: float = -35.0, pad_sec: float = 0.12,
                    remove_fillers: bool = True, speech_tracks: list[int] | None = None,
                    dry_run: bool = False, wait_sec: float = 50) -> str:
    """智能粗剪 for talking-head / voice footage on the timeline. Cuts the same time ranges out of
    ALL tracks (ripple, one undo step). mode: silence = pauses longer than min_silence_sec;
    retakes = also drop earlier takes of a repeated sentence and false starts (keeps the last
    take; uses speech recognition); script = keep only speech matching 'script' (the user's
    文稿), last take per line. remove_fillers cuts 嗯/呃. speech_tracks: timeline track indexes
    with the voice (leave out a music track so it does not hide pauses). dry_run marks the cuts
    as red timeline markers instead of cutting (good for a first look)."""
    return await _run_task("rough_cut", {"mode": mode, "script": script, "min_silence": min_silence_sec,
                                         "threshold_db": threshold_db, "pad": pad_sec, "fillers": remove_fillers,
                                         "speech_tracks": speech_tracks, "dry_run": dry_run}, wait_sec)


@mcp.tool()
async def remove_ranges(ranges: list[dict[str, float]], tracks: list[int] | None = None) -> str:
    """Cut time ranges [{start_sec, end_sec}] out of the timeline (all tracks unless 'tracks')
    and close the gaps; markers move along; one undo step."""
    return _text(await _call("timeline.remove_ranges", {"ranges": ranges, "tracks": tracks, "label": "AI 剪掉片段"}))


@mcp.tool()
async def make_short_video(videos: list[str] | None = None, stock_query: str = "", theme: str = "人生感悟",
                           topic: str = "", text: str = "", lines: int = 6,
                           orientation: Literal["portrait", "landscape", "square"] = "portrait",
                           original_audio: Literal["mute", "low", "keep"] = "mute",
                           voice: Literal["none", "deep_male", "calm_male", "sunny_male", "news_male", "warm_female",
                                          "intellectual_female", "lively_female"] = "deep_male",
                           voice_name: str | None = None,
                           bgm_mode: Literal["auto", "library", "online", "file", "none"] = "auto",
                           bgm_mood: str | None = None, bgm_file: str | None = None, bgm_query: str | None = None,
                           subtitle_template: str = "", look: str = "auto", title: str = "",
                           no_title: bool = False, discard_unsaved: bool = False, export: bool = True,
                           visual: Literal["footage", "muse"] = "footage", wait_sec: float = 50) -> str:
    """一键生成小视频 (文案短视频): background footage + one line of text at a time as subtitles +
    voice-over + matching music, as a NEW editable project. Footage: 'videos' (files / folders)
    or stock_query to find it online (Chinese ok). Words: 'text' = the user's own lines (one
    subtitle per line), otherwise the AI writes 'lines' sentences for 'theme' (人生感悟, 职场, 励志,
    爱国, 爱情, 亲情, 治愈, 读书, 旅行, ... or anything) and 'topic' (more detail), matching a frame
    of the footage. original_audio: mute / low / keep. voice: a preset (deep_male = 浑厚男声 ...) or
    'none'; voice_name forces a TTS voice. bgm_mode: auto (library by mood, else online) / library /
    online (Jamendo, Freesound) / file (bgm_file) / none; bgm_mood e.g. 温情 激昂 忧伤 治愈.
    subtitle_template: a subtitle_style template name (抖音黄字, 电影白字, 综艺花字 or the user's).
    look: auto or a look preset. Ends with the finished MP4 next to the project (export=true,
    default; result 'video'). Fails on unsaved changes unless discard_unsaved (ask first).
    visual=muse: the background is generated by Muse AI instead (one 10-second clip per 10 s of
    video, matching those lines; costs one Muse generation per clip, tell the user first)."""
    bgm: dict[str, Any] = {"mode": {"online": "online", "file": "files"}.get(bgm_mode, bgm_mode)}
    if bgm_mood:
        bgm["mood"] = bgm_mood
    if bgm_file:
        bgm["files"] = [bgm_file]
    if bgm_query:
        bgm["query"] = bgm_query
    params = {"videos": videos, "stock_query": stock_query, "theme": theme, "topic": topic, "text": text,
              "lines": lines, "orientation": orientation, "original_audio": original_audio, "voice": voice,
              "voice_name": voice_name, "bgm": bgm, "subtitle_template": subtitle_template, "look": look,
              "title": title, "title_mode": "none" if no_title else ("text" if title else "auto"),
              "force": discard_unsaved, "export": export, "visual": visual}
    return await _run_task("short_video", params, wait_sec)


# --- 一键生成动画视频 -------------------------------------------------------------------------

@mcp.tool()
async def make_animation_video(topic: str, kind: Literal["explainer", "promo"] = "explainer", duration_sec: int = 60,
                               orientation: Literal["landscape", "portrait", "square"] = "landscape",
                               style: Literal["tech", "neon", "circuit", "blueprint", "swiss", "flat", "aurora", "minimal",
                                              "chalk", "terminal", "memphis", "ink"] = "tech",
                               script_mode: Literal["ai", "verbatim"] = "ai", files: list[str] | None = None,
                               product_name: str = "", product_slogan: str = "", product_url: str = "",
                               accent: str = "", energy: Literal["calm", "normal", "intense"] = "normal",
                               pace: Literal["slow", "normal", "fast"] = "normal", transition: str = "auto",
                               narration: bool = True,
                               voice: Literal["news_male", "calm_male", "deep_male", "sunny_male", "warm_female",
                                              "intellectual_female", "lively_female"] = "sunny_male",
                               voice_convert: Literal["settings", "on", "off"] = "settings",
                               bgm_mode: Literal["auto", "library", "online", "file", "none"] = "auto",
                               bgm_file: str | None = None, beat_sync: bool = True, sfx: bool = True,
                               subtitles: bool = True, gen: Literal["hybrid", "ai", "template"] = "hybrid",
                               ai_max: int = 4, render: Literal["shots", "film"] = "shots", extra: str = "",
                               plan_only: bool = False, plan_text: str | None = None, folder: str | None = None,
                               discard_unsaved: bool = False, export: bool = True, wait_sec: float = 50) -> str:
    """一键生成动画视频: a topic (or a full script with script_mode=verbatim) -> a motion-graphics video drawn
    entirely in code (HyperFrames): the LLM writes the narration and a storyboard of shots (kinetic titles,
    number count-ups, flows, hubs, comparisons, 3D cards, timelines, a product UI drawn in code, logo
    lockups), voice-over, music with cuts on the beat, sound effects and subtitles, as a NEW editable
    project + MP4 (in Videos\\AICut动画视频). kind: explainer (知识科普) or promo (产品宣传: give product_name).
    style: tech 暗夜科技 / neon 霓虹 / circuit 电路板 / blueprint 蓝图 / swiss 瑞士网格 / flat 扁平 / aurora 极光玻璃 /
    minimal 极简 / chalk 黑板 / terminal 故障终端 / memphis 孟菲斯 / ink 水墨. gen: hybrid (the model designs the
    opening, key and closing shots itself, checked and reviewed, the rest from templates) / ai (every shot) /
    template. render: shots (one clip per shot) / film (one render, overlapping transitions).
    files: reference material for the facts and numbers - any number of files and/or whole folders (every Word / PDF /
    PPT / Excel / md / txt inside, subfolders included, at most 60 files).
    duration_sec: 0 = no limit: the material (an outline, documents, a folder) decides the length, which can be tens of
    minutes - it is cut into parts at its headings, every part is storyboarded by itself, and a stopped run goes on when
    called again with the same arguments (use plan_only first to see the length). Over 240 counts as 0.
    voice_convert: settings = follow AI 设置 > 配音 > 本地声纹换声, on = turn the narration into the user's own voice
    (local Seed-VC, needs the 声纹录音 setting), off. The music is mixed like 一键解说 (measured, 17 dB under the voice).
    plan_only: only the storyboard text (result 'text' and 'folder'); pass it back edited as plan_text with
    the same folder. Takes 10-30 minutes; REPLACES the open project (fails on unsaved changes unless
    discard_unsaved - ask first). Background task: poll task_status."""
    params = {"topic": topic, "kind": kind, "duration": duration_sec, "orientation": orientation, "style": style,
              "script_mode": script_mode, "files": files or [],
              "product": {"name": product_name, "slogan": product_slogan, "url": product_url}, "accent": accent,
              "energy": energy, "pace": pace, "transition": transition, "narration": narration, "voice": voice,
              "voice_convert": voice_convert,
              "bgm": {"mode": {"online": "online", "file": "files"}.get(bgm_mode, bgm_mode),
                      **({"files": [bgm_file]} if bgm_file else {})},
              "beat_sync": beat_sync, "sfx": sfx, "subtitles": subtitles, "gen": gen, "ai_max": ai_max,
              "render": render, "extra": extra, "force": discard_unsaved, "export": export}
    if plan_text:
        params["plan_text"] = plan_text
    if folder:
        params["folder"] = folder
    return await _run_task("anim_plan" if plan_only else "anim_video", params, wait_sec)


# --- 调研视频 -------------------------------------------------------------------------------

@mcp.tool()
async def make_research_video(topic: str = "", directions: str = "", extra: str = "", minutes: float = 5,
                              style: Literal["documentary", "opinion", "news", "science"] = "documentary",
                              research: Literal["auto", "off"] = "auto", script_only: bool = False,
                              script_text: str | None = None, feedback: str = "", previous: str = "",
                              voice: Literal["news_male", "calm_male", "deep_male", "sunny_male", "warm_female",
                                             "intellectual_female", "lively_female"] = "news_male",
                              voice_name: str | None = None, rate: float | None = None,
                              bgm_mode: Literal["auto", "library", "online", "none"] = "auto",
                              bgm_library: str | None = None, subtitles: bool = True,
                              strict_vetting: bool = False,
                              vetting: Literal["strict_crop", "strict", "crop_corner"] = "strict_crop",
                              title: str = "", discard_unsaved: bool = False, export: bool = True,
                              wait_sec: float = 60) -> str:
    """调研视频: the author's viewpoint (topic) and research directions -> Tavily research (research auto,
    when a key is set) -> a narration script in segments, each with a concrete visual and YouTube
    queries -> voice-over -> YouTube footage vetted shot by shot: several candidates per segment,
    commentary / review / podcast videos pushed down, a 360p preview of each, every shot labelled
    by the vision model (host on camera, subtitles, news ticker, watermark, slide, picture-in-picture,
    screen recording, title / black). strict_vetting=false (default): only black / title cards and blurry
    shots are dropped, broadcast graphics (scoreboard, player cameras, logos, caster overlays) stay, which
    is what sports / esports match footage needs. strict_vetting=true: only clean shots are used, and
    vetting strict_crop (default) = subtitles only at the bottom are cropped away, strict = no crop,
    crop_corner = also crop away a small logo in one corner -> shots assigned to segments, gaps searched again, then
    Pexels / Pixabay -> clips re-checked -> NEW project: footage, voice, subtitles, title, music ->
    the MP4 (result 'video'), 素材来源.txt (video + seconds per segment) and 素材报告.json.
    script_only=true returns the editable script (script_text: '=== 第 N 段', 画面：, 搜索：q1 | q2,
    then the narration); pass it back as script_text. To rewrite a script the author is not happy
    with (stale facts, wrong angle), call script_only again with feedback = the author's comment and
    previous = the old script_text: it searches again with today's date and writes a different version.
    Research uses the latest-30-days news index for anything time-sensitive. A 5-minute video takes about 20-40 minutes.
    Replaces the open project: fails on unsaved changes unless discard_unsaved (ask first)."""
    base = {"topic": topic, "directions": directions, "extra": extra, "minutes": minutes, "style": style,
            "research": research}
    if script_only:
        return await _run_task("research_script", {**base, "feedback": feedback, "previous": previous},
                               max(wait_sec, 300))
    bgm: dict[str, Any] = {"mode": bgm_mode}
    if bgm_library:
        bgm["library"] = bgm_library
    params = {**base, "script_text": script_text, "voice": voice, "voice_name": voice_name, "rate": rate,
              "bgm": bgm, "subtitles": subtitles, "vetting": vetting, "strict_vetting": strict_vetting,
              "title": title, "force": discard_unsaved, "export": export}
    return await _run_task("research_video", params, wait_sec)


# --- 创建 PPT -------------------------------------------------------------------------------

@mcp.tool()
async def make_ppt(text: str = "", files: list[str] | None = None,
                   input_kind: Literal["auto", "outline", "material"] = "auto",
                   expand: Literal["strict", "moderate", "full"] = "moderate", pages: int = 0,
                   scene: Literal["executive", "technical", "training", "product"] = "executive",
                   language: Literal["auto", "zh", "en"] = "auto", extra: str = "",
                   research: Literal["auto", "off"] = "auto", layout_source: Literal["gallery", "free"] = "gallery",
                   mode: Literal["quick", "fine"] = "quick", review: bool = True,
                   notes_length: Literal["short", "medium", "long"] = "medium", humanize: bool = True,
                   logo: str = "ibm", transition: Literal["fade", "push", "wipe", "none"] = "fade",
                   output_dir: str = "", plan_only: bool = False, plan_text: str | None = None,
                   wait_sec: float = 60) -> str:
    """创建 PPT: research text or an outline (text, and/or files = docx / pdf / pptx / xlsx / md / txt, or whole
    folders (searched recursively, up to 60 files, long ones summarised); converted by ppt-master) -> a customer-facing, editable IBM Carbon-style PPTX with speaker notes on every page,
    built with the ppt-master 4.x Quick flow. Does not touch the editor. The AI expands the input
    (expand strict = keep to the outline / moderate / full), plans every page (conclusion titles, one
    layout per page from the layout gallery: icon cards, KPI cards, numbered steps, pillars, consulting
    tables, layered architecture, client-server flow, hub & spoke, timeline, SWOT, pyramid, ...; or
    layout_source=free = the model composes freely), writes each page as SVG, then the ppt-master checker,
    a visual check of page screenshots (review) and a check that no author-facing text is left; notes
    are written from the final pages and de-AI'd with humanizer-zh. research auto = Tavily web search
    when a key is set (facts go to 作者核对清单.md). pages 0 = auto. logo: ibm / none / a PNG path, put in
    the slide master. mode fine = more repair rounds. plan_only=true returns the editable outline
    (plan_text); pass the edited outline back as plan_text to build. Takes 5-20 minutes; result 'pptx',
    'folder', 'checklist'."""
    params = {"text": text, "files": files or [], "input_kind": input_kind, "expand": expand, "pages": pages,
              "scene": scene, "language": language, "extra": extra, "research": research,
              "layout_source": layout_source, "mode": mode, "review": review, "notes_length": notes_length,
              "humanize": humanize, "logo": logo, "transition": transition, "output_dir": output_dir,
              "plan_only": plan_only, "plan_text": plan_text}
    return await _run_task("ppt_make", params, max(wait_sec, 300) if plan_only else wait_sec)


# --- PPT 转解说视频 ---------------------------------------------------------------------------

@mcp.tool()
async def make_ppt_video(pptx: str, slides: str = "", engine: Literal["powerpoint", "aicut"] = "powerpoint",
                         source: Literal["auto", "ai", "notes", "none"] = "auto",
                         style: Literal["formal", "casual", "launch", "story", "training"] = "formal",
                         length: Literal["short", "medium", "long"] = "medium", extra: str = "",
                         script_text: str | None = None, script_only: bool = False,
                         voice: Literal["news_male", "calm_male", "deep_male", "sunny_male", "warm_female",
                                        "intellectual_female", "lively_female"] = "news_male",
                         voice_name: str | None = None, rate: float | None = None,
                         camera: Literal["off", "gentle", "medium", "strong"] = "medium",
                         anim: Literal["varied", "fade", "fly", "zoom", "wipe"] = "varied",
                         transition: Literal["varied", "fade", "push", "wipe", "zoom", "none"] = "varied",
                         emphasis: bool = True, accents: bool = True,
                         look: Literal["none", "vibrant", "cinematic", "warm", "cool", "dreamy", "cyberpunk", "vintage",
                                       "black_white"] = "vibrant",
                         intro: Literal["ai", "none"] = "ai", intro_title: str = "", outro: str = "谢谢观看",
                         subtitles: bool = True, subtitle_template: str = "",
                         bgm_mode: Literal["auto", "library", "online", "file", "none"] = "auto",
                         bgm_mood: str = "科技", bgm_file: str | None = None, bgm_library: str | None = None,
                         resolution: Literal[1080, 720] = 1080,
                         hyperframes: Literal["auto", "opener", "off"] = "auto", hyperframes_max: int = 6,
                         hyperframes_style: Literal["ppt", "dark"] = "ppt",
                         hyperframes_mode: Literal["ai", "template"] = "ai",
                         discard_unsaved: bool = False, export: bool = True, wait_sec: float = 60) -> str:
    """PPT 转解说视频: any .pptx (needs Microsoft PowerPoint) -> a narrated video with motion, as a NEW
    project, ending with the MP4. The AI looks at every slide and writes the narration per element
    (source auto = speaker notes when a slide has them, else AI; notes; ai; none = music only) in a
    style (formal 正式汇报 / casual 轻松讲解 / launch 发布会 / story 讲故事 / training 培训), length per
    slide short / medium / long, extra = audience, emphasis, terms. Elements appear when the narration
    reaches them: engine powerpoint = native PowerPoint entrance effects (anim varied / fade / fly /
    zoom / wipe) + emphasis on key numbers + varied 3D transitions, exported by PowerPoint (takes about
    the video's length); engine aicut = the elements fade in one by one on the timeline (fast). Both
    add a camera that zooms to the element being explained (camera off / gentle / medium / strong),
    a colour look, flash accents on chapter slides, an intro title card (intro_title or AI) and an outro
    text, subtitles, music under the voice. slides: '1-5,8' (default: all not hidden). script_only=true
    only writes the narration and returns it as editable text (one block per slide, one line per
    element group); pass the edited text back as script_text. hyperframes (needs Node.js): pages
    whose content has an order, a flow or numbers (流程/链路/架构, 对比, 数字指标) and the cover /
    chapter / ending pages are re-drawn as HyperFrames motion graphics synced to the narration (auto,
    at most hyperframes_max pages; opener = only cover / chapter / ending; off); text-heavy pages,
    long tables and plain lists stay PowerPoint pages (the model decides from the slide picture).
    hyperframes_mode ai = the model designs each page itself (best, slower, more LLM tokens; falls
    back to the template), template = fixed layouts. In script_text a slide header carries
    '[动效：流程|对比|数字|开场]' to force it, no mark = no motion graphics. hyperframes_style: ppt (the
    deck's colours) or dark. Fails on unsaved changes unless discard_unsaved (ask first)."""
    if script_only:
        return await _run_task("ppt_script", {"pptx": pptx, "slides": slides, "source": source, "style": style,
                                              "length": length, "extra": extra}, max(wait_sec, 600))
    bgm: dict[str, Any] = {"mode": {"online": "online", "file": "files"}.get(bgm_mode, bgm_mode), "mood": bgm_mood}
    if bgm_file:
        bgm["files"] = [bgm_file]
    if bgm_library:  # music folder to pick from (bgm_mode auto / library)
        bgm["library"] = bgm_library
    params = {"pptx": pptx, "slides": slides, "engine": engine, "source": source, "style": style, "length": length,
              "extra": extra, "script_text": script_text, "voice": voice, "voice_name": voice_name, "rate": rate,
              "camera": camera, "anim": anim, "transition": transition, "emphasis": emphasis, "accents": accents,
              "look": look, "intro": intro, "intro_title": intro_title, "outro": outro, "subtitles": subtitles,
              "subtitle_template": subtitle_template, "bgm": bgm, "resolution": resolution,
              "force": discard_unsaved, "export": export, "hf": hyperframes, "hf_max": hyperframes_max,
              "hf_style": hyperframes_style, "hf_mode": hyperframes_mode}
    return await _run_task("ppt_video", params, wait_sec)


# --- Muse (muse.ai) AI 视频生成 ------------------------------------------------------------

@mcp.tool()
async def muse_status(login: bool = False, wait_sec: float = 60) -> str:
    """Muse (Meta's muse.ai, 10-second video clips WITH sound) login state. login=true opens a
    browser window where the user signs in (Meta account; Muse is only available in the US and
    Canada) and waits up to 10 minutes."""
    return await _run_task("muse_login" if login else "muse_check", {}, 620 if login else wait_sec)


@mcp.tool()
async def muse_generate_clip(prompt: str = "", mode: Literal["text", "refs", "animate"] = "text",
                             images: list[str] | None = None,
                             ref_kind: Literal["character", "product"] = "character", dialogue: str = "",
                             polish: bool = True, style: str = "写实电影",
                             orientation: Literal["auto", "landscape", "portrait"] = "auto",
                             place: Literal["overlay", "insert", "end", "none"] = "overlay",
                             keep_audio: bool = True, track: int | None = None, dry_run: bool = False,
                             force_resend: list[int] | None = None, wait_sec: float = 60) -> str:
    """Generate 10-second video clips WITH sound on Muse (muse.ai) and put them on the timeline.
    mode: text (from a description: B-roll, establishing shots, intro / outro, a missing shot),
    refs (prompt + up to 3 reference images; ref_kind character = keep that person's look,
    product = an ad shot of that product), animate (每张照片一段: each image in 'images' comes to
    life; 'prompt' optionally says how; 'dialogue' makes the person in the photo speak).
    dialogue: words spoken in the clip (Muse makes voice and lip sync). polish: the AI rewrites the
    idea with the 5-aspect cinema standard. style: 写实电影 / 吉卜力手绘 / 皮克斯3D / 科幻IMAX / 国风水墨 /
    广告大片 or your own words. orientation auto = the project's. place: overlay (new track above
    at the playhead, nothing moves; keep_audio=false mutes it), insert (at the playhead, later
    content moves right), end, none (files only). EVERY CLIP COSTS ONE MUSE GENERATION: run with
    dry_run=true first and tell the user how many will be sent. Takes 1-3 minutes per clip; a
    failed / timed-out run can be repeated with the same arguments (never sent twice);
    force_resend=[n] regenerates clip n (costs one more)."""
    params = {"prompt": prompt, "mode": mode, "images": images, "ref_kind": ref_kind, "dialogue": dialogue,
              "polish": polish, "style": style, "orientation": orientation, "place": place,
              "keep_audio": keep_audio, "track": track, "dry_run": dry_run, "force_resend": force_resend}
    return await _run_task("muse_clip", params, wait_sec)


@mcp.tool()
async def muse_story_plan(brief: str, genre: Literal["story", "ad"] = "story", scenes: int = 6,
                          orientation: Literal["landscape", "portrait"] = "landscape", style: str = "写实电影",
                          title: str = "", product_images: list[str] | None = None, wait_sec: float = 240) -> str:
    """AI 短剧 / 产品广告 with Muse, step 1 (no Muse quota used): the language model writes the
    storyboard - characters with a fixed look card, 'scenes' 10-second shots (5-aspect cinema
    prompts) and dialogue - into a new folder (story.json). genre story = a short drama, ad = a
    product commercial (product_images are attached to every shot). Show the user the scenes and
    dialogue, then call muse_story_make(folder). To change something, edit with muse_story_make's
    'story' argument (the edited {title, characters, scenes})."""
    params = {"brief": brief, "genre": genre, "scenes": scenes, "orientation": orientation, "style": style,
              "title": title, "product_images": product_images}
    return await _run_task("muse_story_plan", params, wait_sec)


@mcp.tool()
async def muse_story_make(folder: str, story: dict[str, Any] | None = None, test_first: bool = False,
                          voice_unify: bool = False, subtitles: bool = True, discard_unsaved: bool = False,
                          export: bool = True, dry_run: bool = False, force_resend: list[int] | None = None,
                          wait_sec: float = 60) -> str:
    """AI 短剧 / 广告 step 2: one Muse Image portrait per character (reused by every shot), the
    10-second clips in order, then a NEW project: clips on the timeline, dialogue subtitles
    (script text, timed with local Whisper), export MP4. test_first=true only makes the portraits
    and the FIRST clip (check look and aspect ratio before spending the rest). voice_unify: make
    each character's voice the same in every clip (Demucs + Seed-VC, slow, optional). Costs one
    Muse generation per portrait and per clip: run dry_run=true first and tell the user the count.
    Replaces the open project: fails on unsaved changes unless discard_unsaved (ask first).
    Repeating the call after a failure never sends a prompt twice; force_resend=[n] redoes clip n."""
    if test_first and not dry_run:
        t = _tasks.start("muse_portraits", pipelines.runner(
            _config(), "muse_portraits", {k: v for k, v in {"folder": folder, "story": story}.items() if v}))
        await _tasks.wait(t.id, 1800)
        if t.state != "done":
            return _text(t.to_dict())
        return await _run_task("muse_story_clips", {"folder": folder, "count": 1}, wait_sec)
    params = {"folder": folder, "story": story, "voice_unify": voice_unify, "subtitles": subtitles,
              "discard_unsaved": discard_unsaved, "export": export, "dry_run": dry_run,
              "force_resend": force_resend}
    return await _run_task("muse_story_make", params, wait_sec)


# --- 录音 / 录屏 / 转写 / 会议纪要 ----------------------------------------------------------

@mcp.tool()
async def list_record_devices() -> str:
    """Microphones, the system-sound (loopback) device and monitors available for recording."""
    import asyncio

    from . import recorder

    data = await asyncio.to_thread(recorder.list_audio_devices)
    data["monitors"] = await asyncio.to_thread(recorder.list_monitors)
    return _text(data)


@mcp.tool()
async def start_recording(mode: Literal["audio", "screen"] = "audio", mic: str | None = "default",
                          system_sound: bool = True, monitor: int = 0, title: str = "") -> str:
    """Start 录音 (audio) or 录屏 (screen, with sound) on this PC. mic: 'default', a device name
    from list_record_devices, or null for no microphone. system_sound: also record what the speakers
    play (the other people in an online meeting). Recording is private: ALWAYS confirm with the
    user first. The recording runs in its own process; stop it with stop_recording."""
    import asyncio

    from . import recorder

    try:
        st = await asyncio.to_thread(lambda: recorder.start(_config(), mode=mode, mic=mic, system=system_sound,
                                                             monitor=monitor, title=title))
    except recorder.RecorderError as e:
        raise RuntimeError(str(e)) from e
    return _text({k: st.get(k) for k in ("state", "mode", "folder", "sources", "warnings")})


@mcp.tool()
async def recording_status() -> str:
    """State of the current recording: recording / paused / finalizing / done, elapsed seconds, input
    levels (dB), warnings, and the output files when done (the last finished one otherwise)."""
    import asyncio

    from . import recorder

    return _text(await asyncio.to_thread(recorder.status))


@mcp.tool()
async def pause_recording(resume: bool = False) -> str:
    """Pause the recording (the paused part is cut out of the result); resume=True continues it."""
    import asyncio

    from . import recorder

    try:
        await asyncio.to_thread(recorder.command, "resume" if resume else "pause")
    except recorder.RecorderError as e:
        raise RuntimeError(str(e)) from e
    return "ok"


@mcp.tool()
async def stop_recording(wait_sec: float = 120) -> str:
    """Stop the recording and wait (up to wait_sec) until the files are built. Returns the output files
    (mp4 / m4a, per-source WAVs for transcription). Then use transcribe_recording."""
    import asyncio
    import time as _t

    from . import recorder

    try:
        await asyncio.to_thread(recorder.command, "stop")
    except recorder.RecorderError as e:
        raise RuntimeError(str(e)) from e
    deadline = _t.monotonic() + wait_sec
    st: dict[str, Any] = {}
    while _t.monotonic() < deadline:
        st = await asyncio.to_thread(recorder.status)
        if st["state"] in ("done", "error", "idle"):
            break
        await asyncio.sleep(1)
    if st.get("state") == "idle":
        st = st.get("last") or st
    return _text({k: st.get(k) for k in ("state", "outputs", "warnings", "error")})


@mcp.tool()
async def transcribe_recording(source: str, language: Literal["zh_en", "zh", "en", "auto"] = "zh_en",
                               summarize: bool = True,
                               templates: list[Literal["minutes", "summary", "todo", "interview", "lecture"]] | None = None,
                               context: str = "", wait_sec: float = 50) -> str:
    """转写 (local GPU Whisper) a recording folder, a recorded file or ANY audio / video file, and
    optionally write 总结 / 会议纪要 with the LLM. source: path of the recording folder or media file.
    language: zh_en = Chinese with some English (default), zh, en, auto. templates: minutes (会议纪要,
    default), summary (摘要), todo (待办), interview (访谈整理), lecture (课程笔记). context: topic,
    participants, project names and terms (improves names / terms). A recording of the user's
    microphone is labelled 我, the speakers' sound 对方. Files are written next to the recording.
    Long: poll task_status."""
    params = {"source": source, "language": language, "summarize": summarize, "templates": templates,
              "context": context}
    return await _run_task("meeting_notes", params, wait_sec)


# --- YouTube 中文配音 ---------------------------------------------------------------------

@mcp.tool()
async def youtube_dub(url: str, cookies: Literal["auto", "none", "firefox", "chrome", "edge"] = "auto",
                      language: str = "en", voice: str = "zh-CN-YunjianNeural", rate_percent: float = 22,
                      intro: bool = True, keep_intro_sound: bool = True,
                      bgm_mode: Literal["auto", "library", "online", "file", "none"] = "auto",
                      bgm_file: str | None = None, style_note: str = "", delogo: str = "",
                      open_project: bool = False, discard_unsaved: bool = False, wait_sec: float = 50) -> str:
    """YouTube 视频中文配音: download a YouTube video (or take a local video path) whose narration is
    in another language (usually an English movie recap), and make the same video with a Chinese
    narration (Azure 云健 by default, +22 %), burned-in Chinese subtitles and background music,
    saved as a local MP4 under ~/Videos/AICut中文配音/<title>/. The Chinese lines follow the original
    narration's own timing (Whisper word timestamps), each one fitted to its time slot; the original
    sound plays only before the first narration line (keep_intro_sound), then it is muted. intro:
    a Chinese hook over a silent opening. cookies: 'chrome' = AICut's own Chrome profile for YouTube (the first time a
    Chrome window opens for the user to sign in, then it is reused); 'auto' signs in only when YouTube asks. delogo 'x=..:y=..:w=..:h=..' removes a watermark. style_note: extra wishes
    for the Chinese text. open_project builds an editable AICut project too (replaces the open
    project: ask first, discard_unsaved). Takes many minutes; poll task_status."""
    bgm: dict[str, Any] = {"mode": {"online": "online", "file": "files"}.get(bgm_mode, bgm_mode)}
    if bgm_file:
        bgm["files"] = [bgm_file]
    params = {"url": url, "cookies": cookies, "language": language, "voice": voice, "rate": rate_percent,
              "intro": intro, "keep_intro_sound": keep_intro_sound, "bgm": bgm, "style_note": style_note,
              "delogo": delogo, "open_project": open_project, "force": discard_unsaved}
    return await _run_task("youtube_dub", params, wait_sec)


# --- 一键发布 ------------------------------------------------------------------------------

@mcp.tool()
async def publish_status(check: bool = False) -> str:
    """Login state for publishing to 抖音 (douyin) and 微信视频号 (channels). check=True opens each
    platform in a hidden browser to confirm the saved login still works (slower)."""
    from . import publish

    items = []
    for k in publish.PLATFORMS:
        try:
            items.append(await publish.check(k) if check else publish.status(k))
        except Exception as e:
            items.append({**publish.status(k), "error": str(e)})
    return _text({"platforms": items})


@mcp.tool()
async def publish_video(platforms: list[Literal["douyin", "channels", "bilibili", "xiaohongshu"]] | None = None, file: str = "",
                        title: str = "", description: str = "", tags: list[str] | None = None,
                        export_first: bool = False, declaration: str = "内容为个人观点或见解", auto_submit: bool = True,
                        wait_sec: float = 50) -> str:
    """PUBLICLY post a finished video to 抖音 (douyin), 微信视频号 (channels) and/or B站 (bilibili) and/or 小红书 (xiaohongshu) - default douyin + channels; bilibili and xiaohongshu only when asked - by
    filling the creator website in a browser window. ALWAYS confirm platforms, file and title with
    the user first. file: the exported MP4; export_first=True renders the timeline to 'file' (or
    next to the project) first. title empty = AI writes title, description and topics from the
    subtitles. tags: topics without '#'. declaration: the 自主声明 / 视频标注 type, default
    内容为个人观点或见解 (others: 内容由AI生成, 内容为转载信息, '' = none). auto_submit=False fills the form and lets the user click 发布. Not
    logged in yet: a window with the platform's QR code opens and waits up to 5 minutes for the
    user to scan it; the login is kept for next time. Long-running: poll task_status."""
    params = {"platforms": platforms, "file": file, "title": title, "description": description, "tags": tags,
              "export_first": export_first, "declaration": declaration, "auto_submit": auto_submit}
    return await _run_task("publish", params, wait_sec)


@mcp.tool()
async def publish_login(platform: Literal["douyin", "channels", "bilibili", "xiaohongshu"], wait_sec: float = 50) -> str:
    """Open the login page of 抖音 / 微信视频号 in a browser window so the user can scan the QR code
    (or switch account); the login is saved for later publish_video calls."""
    return await _run_task("publish_login", {"platform": platform}, wait_sec)


# --- templates (模板) ---------------------------------------------------------------------

def _template_error(fn):
    import functools

    @functools.wraps(fn)
    async def wrapper(*a, **kw):
        from .templates import TemplateError

        try:
            return await fn(*a, **kw)
        except TemplateError as e:
            raise RuntimeError(str(e)) from e
    return wrapper


@mcp.tool()
async def list_templates(kind: Literal["effects", "title", "subtitle_style"] | None = None) -> str:
    """Saved templates (模板): effects = effect combos for clips, title = 片头/片尾 cards,
    subtitle_style = subtitle looks. Built-in ones plus those the user saved."""
    from . import templates

    return _text({"templates": [{"name": t["name"], "kind": t["kind"], "description": t.get("description", ""),
                                 "builtin": t["builtin"]} for t in templates.list_templates(kind)]})


@mcp.tool()
@_template_error
async def save_template(name: str, kind: Literal["effects", "title", "subtitle_style"] = "effects",
                        from_clip_uuid: str | None = None, from_track: int | None = None,
                        presets: list[dict[str, Any]] | None = None, text: str | None = None,
                        where: Literal["start", "end", "playhead"] = "start", duration_sec: float = 3.0,
                        style: dict[str, Any] | None = None, description: str = "") -> str:
    """Save a template. effects: from_clip_uuid / from_track copies the filters the user put on
    that clip (exact look, incl. their tweaks), or presets=[{preset, intensity, duration_sec?}].
    title: text ('{title}' = filled in when applied), where, duration_sec, style (font, size,
    color #AARRGGBB, outline_color, outline, geometry 'x/y:WxH' %, halign, valign) and
    presets for its animation. subtitle_style: style = {font, size?, color, outline_color,
    outline, bg_color, geometry}. Same name replaces."""
    from . import templates

    if kind == "effects" and (from_clip_uuid or from_track is not None):
        t = await templates.save_from_clip(_call, name, uuid=from_clip_uuid, track=from_track, description=description)
    elif kind == "effects":
        t = templates.save(name, kind, {"presets": presets or []}, description)
    elif kind == "title":
        t = templates.save(name, kind, {"text": text or "{title}", "where": where, "duration_sec": duration_sec,
                                        "style": style or {}, "presets": presets or []}, description)
    else:
        t = templates.save(name, kind, style or {}, description)
    return _text({"saved": t["name"], "kind": t["kind"], "file": str(templates._file(t["name"]))})


@mcp.tool()
@_template_error
async def apply_template(name: str, clip_uuids: list[str] | None = None, track: int | None = None,
                         title: str = "", start_sec: float | None = None, subtitle_track: str | None = None) -> str:
    """Apply a template. effects -> clip_uuids or track; title -> adds the card at the start /
    end / playhead (or start_sec), '{title}' becomes 'title'; subtitle_style -> restyles the
    burned-in subtitles of subtitle_track (default: the last subtitle track). Check with snapshot."""
    from . import templates

    return _text(await templates.apply(_call, name, uuids=clip_uuids, track=track, title=title,
                                       position_sec=start_sec, subtitle_track=subtitle_track))


@mcp.tool()
@_template_error
async def delete_template(name: str) -> str:
    """Delete a user template (built-ins cannot be deleted)."""
    from . import templates

    templates.delete(name)
    return _text({"deleted": name})


# --- online stock media (在线素材) ----------------------------------------------------------

def _stock_brief(n: int, it: dict[str, Any]) -> dict[str, Any]:
    out = {"n": n, "id": it["id"], "title": it["title"], "provider": it["provider"],
           "author": it["author"], "license": it["license"], "page_url": it["page_url"],
           "preview_url": it["preview"]}
    if it.get("duration"):
        out["duration_sec"] = round(float(it["duration"]), 1)
    if it.get("width"):
        out["size"] = f"{it['width']}x{it['height']}"
    if it.get("tags"):
        out["tags"] = it["tags"][:8]
    return out


@mcp.tool()
async def search_stock(query: str, kind: Literal["video", "image", "music", "sfx"] = "video",
                       provider: Literal["pexels", "pixabay", "freesound"] | None = None,
                       orientation: Literal["landscape", "portrait", "square"] | None = None,
                       min_duration_sec: float | None = None, max_duration_sec: float | None = None,
                       page: int = 1, count: int = 8, commercial_ok: bool = False):
    """Search free online stock media (在线素材): video / image (Pexels, Pixabay), music / sfx sound
    effects (Freesound). Write 'query' as short ENGLISH keywords (the sites are English), e.g.
    "sunset beach drone", "city night rain", "calm piano", "whoosh". Returns a numbered contact sheet
    (thumbnails; waveforms for audio) and the items with their 'id'. Show the sheet to the user and
    let them choose; then add_stock(id). preview_stock(id) opens one in the Source player to watch /
    listen. page=2.. for more. All results are free to use; check 'license' (CC BY needs credit,
    CC BY-NC forbids commercial use). commercial_ok=true leaves out non-commercial licenses (use it
    when the user will monetize the video)."""
    from . import stock

    _config().reload()  # keys may have been added in AI 设置 since this process started
    try:
        res = await stock.search(_config(), query, kind, provider=provider, orientation=orientation,
                                 min_sec=min_duration_sec, max_sec=max_duration_sec, page=page, count=count,
                                 commercial_ok=commercial_ok)
    except stock.StockError as e:
        raise RuntimeError(str(e)) from e
    items = res["items"]
    data: dict[str, Any] = {"query": query, "kind": kind, "page": page, "providers": res["providers"],
                            "items": [_stock_brief(i + 1, it) for i, it in enumerate(items)]}
    if res["notes"]:
        data["notes"] = res["notes"]
    sheet = None
    try:
        sheet = await stock.contact_sheet(_config(), items)
    except stock.StockError as e:
        data.setdefault("notes", []).append(str(e))
    if sheet:
        data["path"] = str(sheet)
        return [Image(path=str(sheet)), _text(data)]
    return _text(data)


@mcp.tool()
async def preview_stock(item_id: str) -> str:
    """Open a small preview of a search_stock result in the Source player (视频 / 图片 / 声音) so the
    user can watch or listen before choosing. The timeline is not changed."""
    from . import stock

    try:
        item = await stock.get_item(_config(), item_id)
    except stock.StockError as e:
        raise RuntimeError(str(e)) from e
    info = await _call("project.info")
    if item["kind"] in ("video", "image") and not info.get("tracks"):
        # With an empty timeline the first opened file sets the video mode, and the preview is
        # low resolution (measured: a 1080p project became 1282x720 25 fps).
        return _text({"opened": None, "preview_url": item["preview"], "page_url": item["page_url"],
                      "note": "时间线还是空的：在源播放器打开低清预览会把工程的视频模式变成预览的尺寸。"
                              "可以直接 add_stock 放高清版，或让用户在浏览器打开 page_url 看。"})
    try:
        path = await stock.preview_file(_config(), item)
    except stock.StockError as e:
        raise RuntimeError(str(e)) from e
    await _call("project.open", {"path": str(path)})
    return _text({"opened": str(path), "title": item["title"], "credit": stock.credit(item),
                  "note": "已在“源”播放器打开预览（低清），按空格播放；满意就用 add_stock 下载高清版。"})


@mcp.tool()
async def add_stock(item_id: str, quality: Literal["sd", "hd", "best"] = "hd", to_timeline: bool = True,
                    mode: Literal["append", "insert", "overwrite"] = "append", track: int | None = None,
                    start_sec: float | None = None, source_in_sec: float | None = None,
                    source_out_sec: float | None = None, duration_sec: float | None = None) -> str:
    """Download a search_stock result (id) into the local stock library (高清：hd ≈ 1080p video /
    2560px image; sd ≈ 720p; best = largest) and, unless to_timeline=false, put it on the timeline
    exactly like add_media (audio goes to an audio track; duration_sec for images). Already
    downloaded items are reused. Returns the file path and the credit line (author / source / license)."""
    from . import stock

    _config().reload()
    try:
        got = await stock.download(_config(), item_id, quality)
    except stock.StockError as e:
        raise RuntimeError(str(e)) from e
    out: dict[str, Any] = {"path": got["path"], "credit": got["credit"], "reused": got["cached"]}
    f = got["file"]
    if f.get("width"):
        out["size"] = f"{f['width']}x{f['height']}"
    if to_timeline:
        params = {"path": got["path"], "mode": mode, "track": track, "position_sec": start_sec,
                  "in_sec": source_in_sec, "out_sec": source_out_sec, "duration_sec": duration_sec}
        out["clip"] = await _call("timeline.insert", params)
    if "BY" in (got["item"].get("license") or ""):
        out["note"] = "这个素材要求署名：把 credit 写进片尾或简介"
    return _text(out)


@mcp.tool()
async def list_stock_library(kind: Literal["video", "image", "music", "sfx"] | None = None, limit: int = 30) -> str:
    """Stock media already downloaded (newest first) with path, title and credit; use add_media(path)."""
    from . import stock

    items = stock.library_items(_config(), kind)[:max(1, limit)]
    return _text({"library": str(stock.library_dir(_config())),
                  "items": [{"path": it["path"], "kind": Path(it["path"]).parent.name, "title": it.get("title"),
                             "duration_sec": it.get("duration"), "credit": it.get("credit")} for it in items]})


@mcp.tool()
async def revoice_commentary(changes: list[dict[str, Any]] | None = None, wait_sec: float = 50) -> str:
    """For a project made by make_commentary: synthesize changed narration lines again and swap
    them into the timeline (one undo step), updating the 解说字幕 subtitles. changes =
    [{"line": n (1-based narration line) or "at_sec": timeline time, "text": "new line"}]; omit
    to redo every line the user edited in the 解说字幕 subtitle track. Lines are sped up a little
    to fit their slot; ones that still do not fit are skipped (shorten the text). When 声纹换声
    is on in the AI settings, every new line is converted to the user's voice before it is placed
    (a line that cannot be converted is skipped, never placed in the plain voice); export after."""
    return await _run_task("commentary_revoice", {"changes": changes}, wait_sec)


@mcp.tool()
async def change_commentary_voice(export: bool = True, voice_reference: str | None = None,
                                  steps: int | None = None, ref_sec: float | None = None,
                                  max_shift: float | None = None, output: str | None = None,
                                  wait_sec: float = 50) -> str:
    """Change the narration of a commentary that is already made (project from make_commentary /
    make_theme_commentary, open in AICut: open_project first) into the user's own voice, with the local
    Seed-VC (the narration is converted, not read again: wording, speed and pauses stay, so nothing
    else moves). Works whatever the switch AI 设置 > 配音 > 配音后用本地声纹换声 says; the reference
    recording and the other values come from those settings unless given here: voice_reference = a
    recording of the user's voice (wav / m4a / mp3, 20-25 s, only the user, quiet), steps = diffusion steps
    (8 fastest, 10 default, 15 better; measured GPU time as a multiple of the narration's length: 1.4x at 8 steps,
    1.7x at 10, 2.2x at 15, 3.8x at 30),
    ref_sec = seconds of the recording used (default 8; longer is MUCH slower), max_shift = most semitones the pitch
    may move. The original project is not changed: it is saved again as '<name>-换声.mlt' and (export=true) the
    video is exported as '<source>-解说-换声.mp4' next to the source (or 'output'). Takes about 1.5-2x the
    narration length (a 17-minute commentary at 10 steps: about 30 minutes) plus the export; poll task_status. Converted lines are
    cached in the project's tts_vc folder, so asking again with the same settings is fast. A line that fails keeps
    its original voice. Tell the user the wait before starting."""
    return await _run_task("commentary_voice", {"export": export, "voice_reference": voice_reference, "steps": steps,
                                                  "ref_sec": ref_sec, "max_shift": max_shift, "output": output},
                           wait_sec)


@mcp.tool()
async def detect_intro(episode: str, previous_episode: str) -> str:
    """Finds the opening song and the "previously on" recap in the first 8 minutes of an episode by
    comparing its sound with the previous episode. Returns time ranges (seconds) - e.g. to skip them
    or to pass as make_commentary(excluded=...)."""
    from .commentary import intro

    res = await intro.detect_repeats(_config(), Path(episode), Path(previous_episode))
    return _text({"ranges": [{"start": a, "end": b, "kind": k} for a, b, k in res["ranges"]],
                  "summary": intro.describe(res["ranges"]) or "没有找到和上一集重复的片头曲或前情提要"})


@mcp.tool()
async def analyze_music(path: str) -> str:
    """Tempo and beats of a music file (卡点), for timing cuts to the music yourself: returns BPM,
    duration, the beat times and the strongest beats (good cut points)."""
    from . import beats

    info = await beats.analyze(_config(), Path(path))
    strong = [t for t, s in zip(info["beats"], info["strength"]) if s >= 0.5]
    return _text({"tempo": info["tempo"], "duration": info["duration"], "beats": len(info["beats"]),
                  "beat_times": info["beats"][:400], "strong_beats": strong[:200]})


@mcp.tool()
async def add_beat_markers(path: str, start_sec: float = 0.0, every: int = 1, strong_only: bool = False,
                           music_offset_sec: float = 0.0) -> str:
    """Put timeline markers on the beats of a music file (shown in the Markers panel, snap target
    when trimming): the music starts at start_sec on the timeline, from music_offset_sec into the
    file; every=N keeps every Nth beat; strong_only keeps the strong beats. Undoable."""
    from . import beats

    info = await beats.analyze(_config(), Path(path))
    times = [(t, s) for t, s in zip(info["beats"], info["strength"]) if t >= music_offset_sec]
    if strong_only:
        times = [(t, s) for t, s in times if s >= 0.5]
    times = times[::max(1, every)]
    markers = [{"start_sec": round(start_sec + t - music_offset_sec, 3), "text": f"♪{k + 1}",
                "color": "#ffb300" if s >= 0.5 else "#8d6e63"} for k, (t, s) in enumerate(times)][:600]
    res = await _call("markers.add", {"markers": markers})
    return _text({"tempo": info["tempo"], "added": res.get("added"), "first": markers[:3]})


@mcp.tool()
async def task_status(task_id: str, wait_sec: float = 30) -> str:
    """Status of a background AI task; waits up to wait_sec for it to finish."""
    return _text((await _tasks.wait(task_id, wait_sec)).to_dict())


@mcp.tool()
async def cancel_task(task_id: str) -> str:
    """Cancel a running background AI task."""
    return _text(_tasks.cancel(task_id).to_dict())


@mcp.tool()
async def ai_status() -> str:
    """Check which AI services are configured and reachable (Shotcut, ffmpeg, local Whisper,
    LLM API, Azure TTS, Edge TTS) and where the config file is."""
    return await _run_task("test", {}, 60)


def main() -> None:
    logs.setup("aicut-mcp")
    log.info("MCP server starting")
    mcp.run()


if __name__ == "__main__":
    main()
