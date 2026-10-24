"""MCP server that lets an AI agent edit video in AICut (Shotcut) by conversation.

Every tool goes through the editor's remote-control endpoint, so edits appear
live in the Shotcut window and are undoable (Ctrl+Z there, or the undo tool).

Times are in seconds. Clips are addressed by ``clip_uuid`` (stable across
edits) - get them from ``get_timeline``. Track 0 is the TOP of the stack.

Run:  uv run --directory <aicut>/sidecar aicut-mcp
"""

from __future__ import annotations

import json
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image

from . import pipelines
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
        "AI tools (auto_subtitle, voiceover, export_video) run as background tasks: if they "
        "return state 'running', poll task_status. AI settings live in config.toml (ai_status)."
    ),
)

_client: ShotcutClient | None = None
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
    for attempt in range(2):
        try:
            if _client is None or not _client.connected:
                _client = await ShotcutClient().connect()
            return await _client.call(method, params)
        except ShotcutError as e:
            if e.code != -1 or attempt == 1:
                raise
            _client = None
        except OSError as e:
            if attempt == 1:
                raise ShotcutError(-1, f"cannot reach AICut/Shotcut: {e}") from e
            _client = None


def _text(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, indent=1)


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


@mcp.tool()
async def open_project(path: str) -> str:
    """Open a Shotcut project (.mlt) file."""
    return _text(await _call("project.open", {"path": path}))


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


# --- viewing ---------------------------------------------------------------

@mcp.tool()
async def snapshot(at_sec: float | None = None, width: int = 640) -> list:
    """Render the composited timeline frame at at_sec (default: playhead) and return the image,
    so you can check framing, text placement and content."""
    result = await _call("preview.snapshot", {"position_sec": at_sec, "width": width})
    return [Image(path=result["path"]), _text(result)]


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
async def export_video(path: str, vcodec: str = "libx264", crf: int = 20,
                       width: int | None = None, height: int | None = None,
                       wait_sec: float = 50) -> str:
    """Render the timeline to a video file (e.g. D:\\out\\final.mp4). Runs in Shotcut's Jobs panel.
    vcodec 'h264_nvenc' uses the NVIDIA encoder if the ffmpeg build supports it."""
    return await _run_task("export", {"path": path, "vcodec": vcodec, "crf": crf,
                                      "width": width, "height": height}, wait_sec)


@mcp.tool()
async def make_commentary(source: str, kind: Literal["film", "recap"] = "film",
                          target_minutes: float | None = None, mode: Literal["story", "essay"] = "story",
                          title: str | None = None, hook_style: str = "auto", hook_note: str = "",
                          ending_style: str = "auto", ending_note: str = "",
                          bgm_files: list[str] | None = None, no_bgm: bool = False,
                          voice: str | None = None, rate_percent: float | None = None,
                          start_sec: float | None = None, credits_start_sec: float | None = None,
                          finale: bool = True, extra: str = "", visual_review: bool | None = None,
                          wait_sec: float = 50) -> str:
    """One-click commentary video (电影深度解说 / 剧集解说) from a movie or episode file: full-film
    GPU transcription -> LLM dossier and 4-act plan -> Scene-First narration bound to real dialogue
    -> Azure narration at 1.22x -> original-audio quote inserts -> per-act BGM -> AI visual check
    -> a new editable timeline with subtitles, saved as a project. Takes many minutes; poll task_status.
    It REPLACES the open project (fails if it has unsaved changes) - ask the user first.
    hook_style: auto|suspense_question|result_first|counter_intuitive|ask_audience|detail_mystery|quote_open.
    ending_style: auto|landing|question|warm|reflect|light|echo. bgm_files: one per act (cycled);
    omit for automatic picks from the BGM library."""
    params = {"source": source, "kind": kind, "target_minutes": target_minutes, "mode": mode,
              "title": title, "hook_style": hook_style, "hook_note": hook_note, "ending_style": ending_style,
              "ending_note": ending_note, "voice": voice, "rate": rate_percent, "start_sec": start_sec,
              "cutoff_sec": credits_start_sec, "finale": finale, "extra": extra,
              "visual_review": visual_review,
              "bgm": {"mode": "none"} if no_bgm else ({"mode": "files", "files": bgm_files} if bgm_files else {"mode": "auto"})}
    return await _run_task("commentary", params, wait_sec)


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
    mcp.run()


if __name__ == "__main__":
    main()
