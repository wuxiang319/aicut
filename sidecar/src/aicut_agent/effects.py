"""Named effect presets and transition types for the AI tools (add_effect / add_transition).

A preset expands into one or more Shotcut filters (``filter.add`` calls) with tuned
properties, so the result shows up in Shotcut's Filters panel with its normal UI and the
user can keep adjusting it. Filter ids are Shotcut's metadata ids (``filter.catalog``).

Animated properties use MLT keyframe strings: ``0=`` is the first frame of the clip,
``-1=`` the last frame, ``:0.6=`` 0.6 s after the start and ``:-0.6=`` 0.6 s before the end.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Callable

Filters = list[dict[str, Any]]


def _f(x: float) -> str:
    return f"{x:.4g}"


def _t(sec: float) -> str:
    """Keyframe time relative to the start (sec >= 0) or the end (sec < 0)."""
    return f":{sec:.3g}"


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    kind: str  # look | motion | accent
    help: str
    build: Callable[[float, float], Filters]  # (intensity 0..1, duration_sec) -> filters
    default_duration: float = 0.0


def _color(lift=(0.0, 0.0, 0.0), gamma=(1.0, 1.0, 1.0), gain=(1.0, 1.0, 1.0)) -> dict[str, Any]:
    props: dict[str, Any] = {"shotcut:filter_version": 1}
    for prefix, values in (("lift", lift), ("gamma", gamma), ("gain", gain)):
        for ch, v in zip("rgb", values):
            props[f"{prefix}_{ch}"] = round(v, 4)
    return {"id": "lift_gamma_gain", "properties": props}


def _vignette(k: float) -> dict[str, Any]:
    # MLT "vignette": radius of the clear area, smooth = width of the falloff.
    return {"id": "vignette", "properties": {"radius": round(0.75 - 0.25 * k, 3), "smooth": 0.8}}


def _saturation(level: float) -> dict[str, Any]:
    # frei0r.saturat0r: 0.125 = unchanged (Shotcut shows it as 100%), 0 = gray.
    return {"id": "frei0r.saturat0r", "properties": {"0": round(0.125 * level, 4)}}


def _affine(rect: str, rotate: str | float = 0, fill: int = 1) -> dict[str, Any]:
    return {"id": "affineSizePosition", "properties": {
        "transition.rect": rect, "transition.fill": fill, "transition.distort": 0,
        "transition.valign": "middle", "transition.halign": "center",
        "transition.fix_rotate_x": rotate}}


# --- looks (whole clip) -----------------------------------------------------------------

def _split(vertical: float, horizontal: float) -> dict[str, Any]:
    # frei0r.rgbsplit0r: 0.5 = no shift; the distance from 0.5 is the shift.
    return {"id": "frei0r.rgbsplit0r", "properties": {"0": _f(0.5 + vertical), "1": _f(0.5 + horizontal)}}


def _glitch(k: float, _d: float) -> Filters:
    return [
        # frequency: glitches are random per frame; ~0.5 shows them on most frames
        {"id": "frei0r.glitch0r", "properties": {"0": _f(0.3 + 0.4 * k), "1": _f(0.15 + 0.25 * k),
                                                 "2": _f(0.15 + 0.35 * k), "3": _f(0.15 + 0.35 * k)}},
        _split(0.0, 0.015 + 0.04 * k),
    ]


def _rgb_shift(k: float, _d: float) -> Filters:
    return [_split(0.005 + 0.015 * k, 0.015 + 0.06 * k)]


def _vintage(k: float, _d: float) -> Filters:
    return [
        {"id": "sepia", "properties": {"u": 75, "v": 150}},
        {"id": "grain", "properties": {"noise": int(15 + 35 * k), "contrast": 100, "brightness": 83}},
        {"id": "lines", "properties": {"num": int(2 + 6 * k), "line_width": 2, "darker": 40, "lighter": 40}},
        {"id": "dust", "properties": {"maxdiameter": 2, "maxcount": int(4 + 12 * k)}},
        {"id": "oldfilm", "properties": {"delta": 14, "every": 20, "brightnessdelta_up": 20,
                                         "brightnessdelta_down": 30, "brightnessdelta_every": 70,
                                         "unevendevelop_up": 60, "unevendevelop_down": 20,
                                         "unevendevelop_duration": 70}},
        _vignette(k),
    ]


def _black_white(k: float, _d: float) -> Filters:
    return [_saturation(0.0), _color(lift=(-0.03 * k,) * 3, gain=(1 + 0.12 * k,) * 3)]


def _dreamy(k: float, _d: float) -> Filters:
    return [{"id": "frei0r.glow", "properties": {"0": _f(0.2 + 0.4 * k)}},
            _color(lift=(0.02 * k, 0.0, 0.03 * k), gain=(1 + 0.05 * k, 1 + 0.02 * k, 1 - 0.02 * k)),
            _vignette(0.5 * k)]


def _cinematic(k: float, _d: float) -> Filters:
    # teal shadows, warm highlights
    return [_color(lift=(-0.05 * k, 0.02 * k, 0.09 * k), gamma=(1.0, 1.0, 1.0),
                   gain=(1 + 0.14 * k, 1 + 0.03 * k, 1 - 0.12 * k)),
            _saturation(1 - 0.15 * k), _vignette(k)]


def _cyberpunk(k: float, _d: float) -> Filters:
    return [_color(lift=(0.06 * k, -0.03 * k, 0.12 * k), gain=(1 + 0.15 * k, 1 - 0.08 * k, 1 + 0.2 * k)),
            {"id": "frei0r.glow", "properties": {"0": _f(0.15 + 0.25 * k)}},
            _split(0.0, 0.008 + 0.02 * k),
            {"id": "scanlines", "properties": {}}]


def _warm(k: float, _d: float) -> Filters:
    return [_color(lift=(0.04 * k, 0.01 * k, -0.04 * k), gain=(1 + 0.2 * k, 1 + 0.05 * k, 1 - 0.16 * k))]


def _cool(k: float, _d: float) -> Filters:
    return [_color(lift=(-0.04 * k, 0.0, 0.05 * k), gain=(1 - 0.12 * k, 1 + 0.02 * k, 1 + 0.18 * k))]


def _vibrant(k: float, _d: float) -> Filters:
    return [{"id": "avfilter.vibrance", "properties": {"av.intensity": _f(0.2 + 0.6 * k)}},
            _saturation(1 + 0.4 * k)]


def _comic(k: float, _d: float) -> Filters:
    return [{"id": "halftone", "properties": {"0": _f(0.15 + 0.35 * k), "1": 0.3, "2": 0.45, "3": 0.25}}]


def _poster(k: float, _d: float) -> Filters:
    # posterize "0": fewer levels when smaller (0.05 is a clear poster look, 0.02 is harsh)
    return [{"id": "posterize", "properties": {"0": _f(0.12 - 0.1 * k)}}, _saturation(1 + 0.3 * k)]


def _sketch(k: float, _d: float) -> Filters:
    return [{"id": "charcoal", "properties": {"x_scatter": 2, "y_scatter": 2, "scale": _f(1 + k),
                                              "mix": 0, "invert": 0}}]


def _mosaic(k: float, _d: float) -> Filters:
    size = _f(0.01 + 0.07 * k)
    return [{"id": "frei0r.pixeliz0r", "properties": {"0": size, "1": size}}]


def _blur(k: float, _d: float) -> Filters:
    return [{"id": "blur_gaussian_av", "properties": {"av.sigma": _f(3 + 27 * k)}}]


def _invert(_k: float, _d: float) -> Filters:
    return [{"id": "invert", "properties": {}}]


def _mirror(_k: float, _d: float) -> Filters:
    return [{"id": "avfilter.hflip", "properties": {}}]


def _wave(k: float, _d: float) -> Filters:
    return [{"id": "wave", "properties": {"wave": int(4 + 20 * k), "speed": 5, "deformX": 1, "deformY": 1}}]


def _shake(k: float, _d: float) -> Filters:
    a = _f(0.05 + 0.25 * k)
    return [{"id": "shake", "properties": {"0": a, "1": a, "2": _f(0.1 * k), "3": 0.0, "4": 0.5,
                                           "5": 1.0, "6": 0.0}}]


# --- motions (Size, Position & Rotate keyframes) ---------------------------------------

def _zoom(k: float) -> float:
    return 3 + 7 * k  # % of the frame to grow on each side


def _ken_burns_in(k: float, _d: float) -> Filters:
    z = _zoom(k)
    return [_affine(f"0=0%/0%:100%x100%; -1={-z:.3g}%/{-z:.3g}%:{100 + 2 * z:.3g}%x{100 + 2 * z:.3g}%")]


def _ken_burns_out(k: float, _d: float) -> Filters:
    z = _zoom(k)
    return [_affine(f"0={-z:.3g}%/{-z:.3g}%:{100 + 2 * z:.3g}%x{100 + 2 * z:.3g}%; -1=0%/0%:100%x100%")]


def _pan(dx: int, dy: int) -> Callable[[float, float], Filters]:
    def build(k: float, _d: float) -> Filters:
        z = _zoom(k)
        size = f"{100 + 2 * z:.3g}%x{100 + 2 * z:.3g}%"
        x0, y0 = -z + dx * z, -z + dy * z  # start off-center opposite to the move
        x1, y1 = -z - dx * z, -z - dy * z
        return [_affine(f"0={x0:.3g}%/{y0:.3g}%:{size}; -1={x1:.3g}%/{y1:.3g}%:{size}")]
    return build


_EDGE = {"left": "-100%/0%", "right": "100%/0%", "top": "0%/-100%", "bottom": "0%/100%"}


def _slide_in(side: str) -> Callable[[float, float], Filters]:
    def build(_k: float, d: float) -> Filters:
        return [_affine(f"0={_EDGE[side]}:100%x100%; {_t(d)}=0%/0%:100%x100%", fill=0)]
    return build


def _slide_out(side: str) -> Callable[[float, float], Filters]:
    def build(_k: float, d: float) -> Filters:
        return [_affine(f"{_t(-d)}=0%/0%:100%x100%; -1={_EDGE[side]}:100%x100%", fill=0)]
    return build


def _pop_in(_k: float, d: float) -> Filters:
    return [_affine(f"0=40%/40%:20%x20%; {_t(d * 0.7)}=-3%/-3%:106%x106%; {_t(d)}=0%/0%:100%x100%", fill=0)]


def _spin_in(_k: float, d: float) -> Filters:
    return [_affine(f"0=30%/30%:40%x40%; {_t(d)}=0%/0%:100%x100%", rotate=f"0=-180; {_t(d)}=0", fill=0)]


# --- accents (short, at the clip start) ------------------------------------------------

def _flash(k: float, d: float) -> Filters:
    return [{"id": "brightness", "properties": {"level": f"0={_f(1.5 + 0.5 * k)}; {_t(d)}=1"}}]


def _glitch_burst(k: float, d: float) -> Filters:
    top = _f(0.4 + 0.5 * k)
    return [
        {"id": "frei0r.glitch0r", "properties": {"0": f"0={top}; {_t(d)}=0", "1": 0.5,
                                                 "2": f"0={top}; {_t(d)}=0", "3": f"0={top}; {_t(d)}=0"}},
        {"id": "frei0r.rgbsplit0r", "properties": {"0": 0.5, "1": f"0={_f(0.55 + 0.08 * k)}; {_t(d)}=0.5"}},
    ]


def _drop_shadow(k: float, _d: float) -> Filters:
    return [{"id": "dropshadow", "properties": {"color": "#b4000000", "radius": _f(2 + 6 * k),
                                                "x": _f(1 + 3 * k), "y": _f(1 + 3 * k)}}]


def _circle(_k: float, _d: float) -> Filters:
    return [{"id": "cropCircle", "properties": {"circle": 1, "radius": 0.5, "color": "#00000000"}}]


PRESETS: dict[str, Preset] = {p.name: p for p in [
    Preset("glitch", "故障风", "look", "数字故障块 + 红蓝错位", _glitch),
    Preset("rgb_shift", "RGB 分离", "look", "红绿蓝通道错位", _rgb_shift),
    Preset("vintage", "复古胶片", "look", "棕褐色 + 噪点 + 划痕 + 灰尘 + 放映闪烁 + 暗角", _vintage),
    Preset("black_white", "黑白", "look", "去色并略提对比", _black_white),
    Preset("dreamy", "梦幻柔光", "look", "柔光发光 + 偏暖 + 轻暗角", _dreamy),
    Preset("cinematic", "电影感", "look", "青橙调色 + 略降饱和 + 暗角", _cinematic),
    Preset("cyberpunk", "赛博朋克", "look", "紫青调色 + 发光 + 轻微错位 + 扫描线", _cyberpunk),
    Preset("warm", "暖色调", "look", "整体偏暖", _warm),
    Preset("cool", "冷色调", "look", "整体偏冷", _cool),
    Preset("vibrant", "鲜艳", "look", "提高鲜艳度和饱和度", _vibrant),
    Preset("comic", "漫画网点", "look", "彩色半调网点", _comic),
    Preset("poster", "海报色块", "look", "色调分离成大色块", _poster),
    Preset("sketch", "素描", "look", "炭笔素描线条", _sketch),
    Preset("mosaic", "马赛克", "look", "整幅打码（局部打码请用蒙板，见 list_filters）", _mosaic),
    Preset("blur", "模糊", "look", "高斯模糊", _blur),
    Preset("invert", "反色", "look", "颜色反转", _invert),
    Preset("mirror", "镜像", "look", "左右翻转", _mirror),
    Preset("wave", "水波", "look", "画面水波扭动", _wave),
    Preset("shake", "镜头晃动", "look", "手持晃动感", _shake),
    Preset("ken_burns_in", "缓慢推近", "motion", "整段缓慢放大（图片常用）", _ken_burns_in),
    Preset("ken_burns_out", "缓慢拉远", "motion", "整段从放大缓慢还原", _ken_burns_out),
    Preset("pan_left", "向左平移", "motion", "放大后缓慢向左移动", _pan(1, 0)),
    Preset("pan_right", "向右平移", "motion", "放大后缓慢向右移动", _pan(-1, 0)),
    Preset("pan_up", "向上平移", "motion", "放大后缓慢向上移动", _pan(0, 1)),
    Preset("pan_down", "向下平移", "motion", "放大后缓慢向下移动", _pan(0, -1)),
    Preset("slide_in_left", "从左滑入", "motion", "开头从左边滑入", _slide_in("left"), 0.6),
    Preset("slide_in_right", "从右滑入", "motion", "开头从右边滑入", _slide_in("right"), 0.6),
    Preset("slide_in_top", "从上滑入", "motion", "开头从上方滑入", _slide_in("top"), 0.6),
    Preset("slide_in_bottom", "从下滑入", "motion", "开头从下方滑入", _slide_in("bottom"), 0.6),
    Preset("slide_out_left", "向左滑出", "motion", "结尾向左滑出", _slide_out("left"), 0.6),
    Preset("slide_out_right", "向右滑出", "motion", "结尾向右滑出", _slide_out("right"), 0.6),
    Preset("pop_in", "弹出放大", "motion", "开头从中心弹出放大（文字、贴图常用）", _pop_in, 0.5),
    Preset("spin_in", "旋转入场", "motion", "开头旋转放大入场", _spin_in, 0.8),
    Preset("flash", "闪白", "accent", "开头一下闪亮", _flash, 0.3),
    Preset("glitch_burst", "故障闪烁", "accent", "开头一阵故障后恢复正常", _glitch_burst, 0.5),
    Preset("drop_shadow", "投影", "accent", "给叠加的图片/文字加阴影", _drop_shadow),
    Preset("circle", "圆形裁切", "accent", "裁成圆形（头像、画中画）", _circle),
]}

# Video wipes of a timeline transition (Shotcut's transition Properties list).
TRANSITIONS: dict[str, tuple[str, str]] = {
    "dissolve": ("溶解（默认）", ""),
    "bar_horizontal": ("横向条", "%luma01.pgm"),
    "bar_vertical": ("纵向条", "%luma02.pgm"),
    "barn_door_horizontal": ("水平对开", "%luma03.pgm"),
    "barn_door_vertical": ("垂直对开", "%luma04.pgm"),
    "barn_door_diagonal_sw_ne": ("斜向对开（左下-右上）", "%luma05.pgm"),
    "barn_door_diagonal_nw_se": ("斜向对开（左上-右下）", "%luma06.pgm"),
    "diagonal_top_left": ("从左上角斜擦", "%luma07.pgm"),
    "diagonal_top_right": ("从右上角斜擦", "%luma08.pgm"),
    "matrix_waterfall_horizontal": ("横向瀑布方块", "%luma09.pgm"),
    "matrix_waterfall_vertical": ("纵向瀑布方块", "%luma10.pgm"),
    "matrix_snake_horizontal": ("横向蛇形方块", "%luma11.pgm"),
    "matrix_snake_parallel_horizontal": ("横向平行蛇形", "%luma12.pgm"),
    "matrix_snake_vertical": ("纵向蛇形方块", "%luma13.pgm"),
    "matrix_snake_parallel_vertical": ("纵向平行蛇形", "%luma14.pgm"),
    "barn_v_up": ("V 形上开", "%luma15.pgm"),
    "iris_circle": ("圆形展开", "%luma16.pgm"),
    "double_iris": ("双圆展开", "%luma17.pgm"),
    "iris_box": ("方形展开", "%luma18.pgm"),
    "box_bottom_right": ("从右下角方块展开", "%luma19.pgm"),
    "box_bottom_left": ("从左下角方块展开", "%luma20.pgm"),
    "box_right_center": ("从右侧中心展开", "%luma21.pgm"),
    "clock_top": ("时钟扫描", "%luma22.pgm"),
}


def build(name: str, intensity: float = 0.6, duration_sec: float | None = None) -> Filters:
    """The filter.add specs of a preset. Raises KeyError for unknown names."""
    preset = PRESETS[name]
    k = min(1.0, max(0.0, float(intensity)))
    d = float(duration_sec) if duration_sec else (preset.default_duration or 0.6)
    return preset.build(k, max(0.05, d))


def transition_resource(kind: str, rng: random.Random | None = None) -> str:
    """Luma resource for a transition type name ('random' picks a wipe)."""
    if kind == "random":
        return (rng or random).choice([v[1] for k, v in TRANSITIONS.items() if k != "dissolve"])
    if kind not in TRANSITIONS:
        raise KeyError(kind)
    return TRANSITIONS[kind][1]


def catalog() -> dict[str, Any]:
    groups: dict[str, list[dict[str, str]]] = {"look": [], "motion": [], "accent": []}
    for p in PRESETS.values():
        groups[p.kind].append({"effect": p.name, "name": p.label, "about": p.help})
    return {
        "looks": groups["look"],
        "motions": groups["motion"],
        "accents": groups["accent"],
        "transitions": [{"type": k, "name": v[0]} for k, v in TRANSITIONS.items()] + [
            {"type": "random", "name": "每个转场随机选一种擦除"}],
        "notes": "looks 作用于整段；motions/accents 的 duration_sec 是入场/出场/闪烁时长；intensity 0~1（默认 0.6）。"
                 "多个效果可以叠加，按添加顺序生效。没有合适预设时用 list_filters + add_effect(filter_id=...)。",
    }
