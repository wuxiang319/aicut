"""模板: reusable looks that the user (or the AI) saves once and applies again.

Kinds
    effects         a list of effect presets ({preset, intensity, duration_sec}) and/or raw
                    filters ({id | service, properties}) - e.g. saved from a clip the user styled
    title           a title card: text (with {title} placeholder) + text style + presets on the
                    text clip; 'where' = start (片头) | end (片尾) | playhead
    subtitle_style  subtitle look for subtitles.burn_in (font, size, colors, outline, geometry)

User templates live in %APPDATA%\\aicut\\templates\\<name>.json; a few built-ins ship with AICut
(a user template with the same name replaces the built-in). Applying is one undo step where
the editor allows it (effects, title); subtitle style changes the burn-in filter.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import config_dir

KINDS = ("effects", "title", "subtitle_style")
KIND_NAMES = {"effects": "特效组合", "title": "片头 / 片尾", "subtitle_style": "字幕样式"}
Call = Callable[[str, dict[str, Any]], Awaitable[Any]]

# filter.list properties that describe this clip, not the look
_SKIP = re.compile(r"^(mlt_service|mlt_type|in|out|length|disable|shotcut:filter|shotcut:uuid|shotcut:hash|"
                   r"shotcut:animIn|shotcut:animOut|_.*|.*\.cache.*|kdenlive.*)$")

BUILTIN: dict[str, dict[str, Any]] = {
    "复古回忆": {"kind": "effects", "description": "复古胶片 + 缓慢推近，适合老照片、回忆片段",
             "data": {"presets": [{"preset": "vintage", "intensity": 0.6}, {"preset": "ken_burns_in", "intensity": 0.5}]}},
    "电影感": {"kind": "effects", "description": "青橙调色 + 暗角",
            "data": {"presets": [{"preset": "cinematic", "intensity": 0.6}]}},
    "赛博夜景": {"kind": "effects", "description": "赛博朋克调色 + 开头故障闪烁",
             "data": {"presets": [{"preset": "cyberpunk", "intensity": 0.6},
                                  {"preset": "glitch_burst", "intensity": 0.6, "duration_sec": 0.5}]}},
    "简约片头": {"kind": "title", "description": "居中白色大字，弹出入场，3 秒",
             "data": {"text": "{title}", "where": "start", "duration_sec": 3.0,
                      "style": {"size": 0, "color": "#ffffffff", "outline_color": "#cc000000", "outline": 4,
                                "font": "Microsoft YaHei", "geometry": "10%/38%:80%x24%", "halign": "center",
                                "valign": "middle"},
                      "presets": [{"preset": "pop_in", "intensity": 0.6, "duration_sec": 0.5}]}},
    "感谢观看片尾": {"kind": "title", "description": "结尾 3 秒“感谢观看”，从下滑入",
               "data": {"text": "感谢观看", "where": "end", "duration_sec": 3.0,
                        "style": {"size": 0, "color": "#ffffffff", "outline_color": "#aa000000", "outline": 3,
                                  "font": "Microsoft YaHei", "geometry": "15%/40%:70%x20%", "halign": "center",
                                  "valign": "middle"},
                        "presets": [{"preset": "slide_in_bottom", "intensity": 0.6, "duration_sec": 0.6}]}},
    "抖音黄字": {"kind": "subtitle_style", "description": "黄字粗黑边，竖屏短视频常用",
             "data": {"font": "Microsoft YaHei", "color": "#ffffd400", "outline_color": "#ff000000", "outline": 4,
                      "bg_color": "#00000000", "geometry": "5%/70%:90%x14%"}},
    "电影白字": {"kind": "subtitle_style", "description": "白字细黑边，靠下",
             "data": {"font": "Microsoft YaHei", "color": "#ffffffff", "outline_color": "#cc000000", "outline": 2,
                      "bg_color": "#00000000", "geometry": "5%/82%:90%x14%"}},
    "综艺花字": {"kind": "subtitle_style", "description": "白字 + 半透明黑底条",
             "data": {"font": "Microsoft YaHei", "color": "#ffffffff", "outline_color": "#00000000", "outline": 0,
                      "bg_color": "#aa000000", "geometry": "10%/80%:80%x12%"}},
}


class TemplateError(ValueError):
    pass


def templates_dir() -> Path:
    d = Path(os.environ.get("AICUT_TEMPLATES_DIR") or config_dir() / "templates")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(name: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", name.strip()).strip("_.")
    if not safe:
        raise TemplateError("模板名不能为空")
    return templates_dir() / f"{safe}.json"


def list_templates(kind: str | None = None) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {n: {"name": n, **t, "builtin": True} for n, t in BUILTIN.items()}
    for f in sorted(templates_dir().glob("*.json")):
        try:
            t = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if t.get("kind") in KINDS and t.get("name"):
            out[t["name"]] = {**t, "builtin": False}
    items = [t for t in out.values() if kind is None or t["kind"] == kind]
    return sorted(items, key=lambda t: (KINDS.index(t["kind"]), t["builtin"], t["name"]))


def get(name: str) -> dict[str, Any]:
    for t in list_templates():
        if t["name"] == name:
            return t
    names = "、".join(t["name"] for t in list_templates())
    raise TemplateError(f"没有叫“{name}”的模板（有：{names}）")


def validate(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    from . import effects

    if kind not in KINDS:
        raise TemplateError(f"kind 只能是 {' / '.join(KINDS)}")
    if kind in ("effects", "title"):
        for p in data.get("presets") or []:
            if p.get("preset") not in effects.PRESETS:
                raise TemplateError(f"没有这个特效预设：{p.get('preset')}（见 list_effects）")
    if kind == "effects" and not (data.get("presets") or data.get("filters")):
        raise TemplateError("特效模板至少要有一个预设或滤镜")
    if kind == "title":
        if not str(data.get("text") or "").strip():
            raise TemplateError("片头 / 片尾模板需要文字（可以写 {title} 占位）")
        if data.get("where", "start") not in ("start", "end", "playhead"):
            raise TemplateError("where 只能是 start / end / playhead")
    return data


def save(name: str, kind: str, data: dict[str, Any], description: str = "", overwrite: bool = True) -> dict[str, Any]:
    path = _file(name)
    if path.exists() and not overwrite:
        raise TemplateError(f"已经有叫“{name}”的模板")
    t = {"name": name.strip(), "kind": kind, "description": description, "data": validate(kind, data)}
    path.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    return t


def delete(name: str) -> bool:
    path = _file(name)
    if not path.exists():
        if name in BUILTIN:
            raise TemplateError("内置模板不能删除（可以存一个同名的模板覆盖它）")
        raise TemplateError(f"没有叫“{name}”的模板")
    path.unlink()
    return True


def clean_filters(filters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """filter.list output -> filter.add specs (drops clip-specific properties)."""
    out = []
    for f in filters:
        if f.get("disabled"):
            continue
        props = {k: v for k, v in (f.get("properties") or {}).items() if not _SKIP.match(k)}
        spec: dict[str, Any] = {"properties": props}
        if f.get("id"):
            spec["id"] = f["id"]
        else:
            spec["service"] = f.get("service")
        if spec.get("id") or spec.get("service"):
            out.append(spec)
    return out


async def save_from_clip(call: Call, name: str, *, uuid: str | None = None, track: int | None = None,
                         description: str = "") -> dict[str, Any]:
    target = {"uuid": uuid} if uuid else {"track": track}
    if not uuid and track is None:
        raise TemplateError("要指定片段（clip_uuid）或轨道（track）")
    res = await call("filter.list", {**target, "properties": True})
    filters = clean_filters(res.get("filters") or [])
    if not filters:
        raise TemplateError("这个片段上没有滤镜 / 特效可以保存")
    names = "、".join(f.get("id") or f.get("service") for f in filters)
    return save(name, "effects", {"filters": filters}, description or f"从片段保存：{names}")


def _preset_specs(presets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from . import effects

    specs = []
    for p in presets or []:
        specs += effects.build(p["preset"], float(p.get("intensity", 0.6)), p.get("duration_sec"))
    return specs


async def apply(call: Call, name: str, *, uuids: list[str] | None = None, track: int | None = None,
                title: str = "", position_sec: float | None = None, subtitle_track: str | None = None) -> dict[str, Any]:
    t = get(name)
    data = t["data"]
    if t["kind"] == "effects":
        specs = _preset_specs(data.get("presets") or []) + list(data.get("filters") or [])
        targets = [{"uuid": u} for u in uuids or []] or ([{"track": track}] if track is not None else [])
        if not targets:
            raise TemplateError("特效模板要套用到片段（clip_uuids）或轨道（track）")
        calls = [{"method": "filter.add", "params": {**tg, **s}} for tg in targets for s in specs]
        await call("edit.batch", {"calls": calls, "label": f"套用模板：{name}"})
        return {"applied": name, "kind": "effects", "targets": len(targets), "filters": len(specs)}

    if t["kind"] == "title":
        info = await call("project.info", {})
        if not info.get("tracks"):
            raise TemplateError("时间线是空的：先放素材，再加片头 / 片尾")
        dur = float(data.get("duration_sec") or 3.0)
        total = float((info.get("duration") or {}).get("sec") or 0)
        where = data.get("where", "start")
        if position_sec is not None:
            at = position_sec
        elif where == "end":
            at = max(0.0, total - dur)
        elif where == "playhead":
            at = float(info["position"]["sec"])
        else:
            at = 0.0
        text = str(data["text"]).replace("{title}", title or "标题")
        style = {k: v for k, v in (data.get("style") or {}).items() if v not in (None, "")}
        if not style.get("size"):
            style.pop("size", None)
        clip = await call("timeline.add_text", {"text": text, "position_sec": at, "duration_sec": dur, **style})
        specs = _preset_specs(data.get("presets") or [])
        if specs:
            await call("edit.batch", {"calls": [{"method": "filter.add", "params": {"uuid": clip["uuid"], **s}}
                                                for s in specs], "label": f"模板动画：{name}"})
        return {"applied": name, "kind": "title", "clip_uuid": clip["uuid"], "text": text, "start_sec": at,
                "duration_sec": dur}

    # subtitle style
    subs = (await call("subtitles.list", {})).get("tracks") or []
    if not subs:
        raise TemplateError("还没有字幕轨：先用 AI 字幕 / 导入字幕，再套用字幕样式")
    names = [s["name"] for s in subs]
    target = subtitle_track or names[-1]
    if target not in names:
        raise TemplateError(f"没有字幕轨“{target}”（有：{'、'.join(names)}）")
    style = {k: v for k, v in data.items() if v not in (None, "")}
    await call("subtitles.burn_in", {"name": target, **style})
    return {"applied": name, "kind": "subtitle_style", "subtitle_track": target}
