"""Visual styles of the animation video. Everything is drawn in code, so a style is a palette, the type,
an animated background, how text and blocks enter, and a few signature moves the shots and the model use.

The looks are adapted from motion-design vocabularies (HyperFrames frame presets, OpenMontage playbooks,
code-drawn film styles); the descriptions here are our own."""

from __future__ import annotations

from typing import Any

# Fonts are used through @font-face aliases (compose.FONT_FACES) that point at installed fonts with local():
# HyperFrames refuses font families without a face, and an alias covering all weights avoids faux bold.
CN_SANS = '"AE Sans", sans-serif'
CN_HEAVY = '"AE Heavy", "AE Sans", sans-serif'
CN_SERIF = '"AE Serif", serif'
CN_BRUSH = '"AE Brush", "AE Serif", serif'
NUM = '"AE Num", "AE Sans", sans-serif'
MONO = '"AE Mono", monospace'
# palette keys: bg, bg2 (second background tone), ink (text), muted (secondary text), a / b / c (accents),
# card (panel fill), line (strokes, borders)
STYLES: dict[str, dict[str, Any]] = {
    "tech": {
        "name": "暗夜科技发布会", "dark": True, "mood": "科技",
        "desc": "深蓝近黑底、透视网格地面和流动光斑，蓝青色发光强调，像新品发布会大屏",
        "palette": {"bg": "#050a18", "bg2": "#0b1834", "ink": "#eef4ff", "muted": "#8ea3c7", "a": "#2f7bff",
                    "b": "#22d3ee", "c": "#a78bfa", "card": "rgba(18,32,64,0.72)", "line": "rgba(120,160,255,0.28)"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "grid", "text": "rise", "card": "glass", "flags": ["glow", "hud"],
        "signature": "文字从下方带 3D 翻转和模糊升起；关键数字发蓝色辉光；光点沿连线流动；镜头缓慢推近；收尾时一道光扫过标题",
    },
    "neon": {
        "name": "霓虹灯管", "dark": True, "mood": "激昂",
        "desc": "纯黑砖墙夜色，粉紫和青色霓虹灯管字，点亮时闪烁，适合年轻、潮流、夜生活话题",
        "palette": {"bg": "#07040c", "bg2": "#160a24", "ink": "#fff4fd", "muted": "#b9a3c9", "a": "#ff2bd6",
                    "b": "#21e6ff", "c": "#ffe14d", "card": "rgba(30,10,40,0.55)", "line": "rgba(255,43,214,0.5)"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "neon", "text": "flicker", "card": "outline", "flags": ["glow", "neon"],
        "signature": "字像灯管一样闪两下再亮稳（不透明度阶跃）；描边发光的线框卡片；色彩在粉、青之间切换；冲击时整屏闪一下",
    },
    "circuit": {
        "name": "电路板", "dark": True, "mood": "科技",
        "desc": "墨绿底上的电路走线，电流脉冲沿走线奔跑，芯片焊点状节点，适合芯片、算力、硬件、AI 原理",
        "palette": {"bg": "#03140f", "bg2": "#06241b", "ink": "#e9fff6", "muted": "#7fb8a2", "a": "#19f2a0",
                    "b": "#ffc845", "c": "#3fb6ff", "card": "rgba(4,40,30,0.75)", "line": "rgba(25,242,160,0.35)"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": MONO},
        "bg": "circuit", "text": "type", "card": "chip", "flags": ["glow", "hud", "mono"],
        "signature": "文字像终端一样逐字打出；节点是方形焊盘，连线是直角走线，电流光点沿走线跑；数字用等宽字体跳动",
    },
    "blueprint": {
        "name": "蓝图线稿", "dark": True, "mood": "科技",
        "desc": "工程蓝图底色、白色细网格、尺寸标注和线条逐笔画出，适合原理拆解、结构、工程类科普",
        "palette": {"bg": "#0b3a75", "bg2": "#0e4a92", "ink": "#f2f8ff", "muted": "#a9c8ef", "a": "#ffffff",
                    "b": "#ffd166", "c": "#8fd3ff", "card": "rgba(255,255,255,0.06)", "line": "rgba(255,255,255,0.55)"},
        "fonts": {"disp": CN_SANS, "body": CN_SANS, "num": MONO},
        "bg": "blueprint", "text": "type", "card": "outline", "flags": ["mono", "draw"],
        "signature": "所有图形先画线框再填充（描边逐渐画出）；元素旁带尺寸标注线和编号；配色只有白色线条加一个黄色强调",
    },
    "swiss": {
        "name": "瑞士网格", "dark": False, "mood": "轻快",
        "desc": "米白纸面、黑色粗体大字、红色色块和严格网格，干净利落的平面设计感",
        "palette": {"bg": "#f3f0ea", "bg2": "#e8e3da", "ink": "#111111", "muted": "#5c5c5c", "a": "#e3262b",
                    "b": "#ff7a45", "c": "#1d4ed8", "card": "#ffffff", "line": "#111111"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "swiss", "text": "mask", "card": "flat", "flags": ["hard"],
        "signature": "文字从遮罩线下方滑出（整行裁切）；红色色块横向扫过再收回；超大号数字和细线分隔；没有圆角和阴影",
    },
    "flat": {
        "name": "扁平动态图形", "dark": True, "mood": "轻快",
        "desc": "深靛蓝底，紫粉青几何图形弹跳漂浮，节奏快、色块鲜明，适合社交媒体科普和产品介绍",
        "palette": {"bg": "#0f172a", "bg2": "#1e1b4b", "ink": "#f8fafc", "muted": "#94a3b8", "a": "#7c3aed",
                    "b": "#ec4899", "c": "#06b6d4", "card": "#1e293b", "line": "rgba(148,163,184,0.35)"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "shapes", "text": "pop", "card": "solid", "flags": [],
        "signature": "元素从 0 弹性放大出现（back.out）；几何图形（圆、三角、圆环）围着主体飞入；色块铺底再出字",
    },
    "aurora": {
        "name": "极光玻璃", "dark": True, "mood": "治愈",
        "desc": "流动的极光渐变底和磨砂玻璃卡片，柔和高级，适合品牌、产品发布和人文话题",
        "palette": {"bg": "#0a0b1e", "bg2": "#151838", "ink": "#ffffff", "muted": "#b6b9d6", "a": "#8b5cf6",
                    "b": "#22d3ee", "c": "#f472b6", "card": "rgba(255,255,255,0.08)", "line": "rgba(255,255,255,0.22)"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "aurora", "text": "blur", "card": "glass", "flags": ["glow"],
        "signature": "文字从模糊中聚焦出现；磨砂玻璃卡片带细白边；背景极光缓慢流动；强调色是紫青渐变",
    },
    "minimal": {
        "name": "极简高级", "dark": False, "mood": "温情",
        "desc": "浅灰白底、大量留白、细线和一个强调色，克制优雅，适合商务、金融和品牌",
        "palette": {"bg": "#f7f7f5", "bg2": "#ecebe7", "ink": "#16161a", "muted": "#6b6b73", "a": "#2563eb",
                    "b": "#60a5fa", "c": "#d97706", "card": "#ffffff", "line": "rgba(22,22,26,0.18)"},
        "fonts": {"disp": CN_SANS, "body": CN_SANS, "num": NUM},
        "bg": "minimal", "text": "mask", "card": "flat", "flags": ["thin"],
        "signature": "节奏从容，每个信息落定后停留；细线从一端画到另一端；字重对比（大标题粗、说明细）；只用一个蓝色强调",
    },
    "chalk": {
        "name": "黑板粉笔", "dark": True, "mood": "轻快",
        "desc": "墨绿黑板、粉笔字和手绘线条一笔一笔写出来，像老师在讲课，适合知识科普和教学",
        "palette": {"bg": "#1f2d26", "bg2": "#26372f", "ink": "#f4f1e6", "muted": "#b9c2b3", "a": "#ffd75e",
                    "b": "#7fd4ff", "c": "#ff9b8a", "card": "rgba(255,255,255,0.04)", "line": "rgba(244,241,230,0.75)"},
        "fonts": {"disp": CN_BRUSH, "body": CN_BRUSH, "num": CN_BRUSH},
        "bg": "chalk", "text": "write", "card": "sketch", "flags": ["draw", "sketch"],
        "signature": "字从左到右像被写出来一样出现；方框和箭头用手绘线一笔画出；重点用黄色粉笔圈出或画下划线",
    },
    "terminal": {
        "name": "故障终端", "dark": True, "mood": "科技",
        "desc": "黑底绿字的 CRT 终端、扫描线和故障闪切，黑客感，适合网络安全、编程和科技悬念",
        "palette": {"bg": "#020703", "bg2": "#06140a", "ink": "#b8ffcb", "muted": "#4fa86a", "a": "#39ff7a",
                    "b": "#ff3b6b", "c": "#f5ff6a", "card": "rgba(0,40,15,0.55)", "line": "rgba(57,255,122,0.45)"},
        "fonts": {"disp": MONO, "body": MONO, "num": MONO},
        "bg": "crt", "text": "type", "card": "outline", "flags": ["glow", "mono", "glitch", "hud"],
        "signature": "文字逐字打出并带闪烁光标；转场和强调时画面错位、RGB 分离一两帧；扫描线和暗角一直在；数字乱码滚动后定格",
    },
    "memphis": {
        "name": "孟菲斯波普", "dark": False, "mood": "轻快",
        "desc": "明快的黄粉蓝撞色、粗黑描边、波点和锯齿图形蹦跳，活泼好玩，适合生活、消费和年轻用户",
        "palette": {"bg": "#fff6d8", "bg2": "#ffe8a3", "ink": "#151515", "muted": "#4a4a4a", "a": "#ff4f8b",
                    "b": "#2f6bff", "c": "#ffc400", "card": "#ffffff", "line": "#151515"},
        "fonts": {"disp": CN_HEAVY, "body": CN_SANS, "num": NUM},
        "bg": "memphis", "text": "pop", "card": "sticker", "flags": ["hard"],
        "signature": "卡片是粗黑描边加硬投影的贴纸；元素出现时旋转弹跳；波点、锯齿和波浪线在四周蹦跳；配色高饱和撞色",
    },
    "ink": {
        "name": "水墨东方", "dark": False, "mood": "古风",
        "desc": "宣纸底、墨色晕染、朱红印章点缀，留白写意，适合历史、文化、古诗词和国风品牌",
        "palette": {"bg": "#f1eadb", "bg2": "#e6dcc6", "ink": "#1a1714", "muted": "#6e6458", "a": "#b5302a",
                    "b": "#8a5a3c", "c": "#3d6b5a", "card": "rgba(255,255,255,0.35)", "line": "rgba(26,23,20,0.55)"},
        "fonts": {"disp": CN_BRUSH, "body": CN_SERIF, "num": CN_SERIF},
        "bg": "ink", "text": "ink", "card": "paper", "flags": ["sketch"],
        "signature": "字像墨在纸上晕开一样从模糊放大中显出；墨迹团缓慢扩散；朱红方印章盖下；竖排或大留白构图",
    },
}

DEFAULT = "tech"


def get(style_id: str) -> dict[str, Any]:
    s = STYLES.get(style_id) or STYLES[DEFAULT]
    return {"id": style_id if style_id in STYLES else DEFAULT, **s}


def with_accent(style: dict[str, Any], accent: str) -> dict[str, Any]:
    """The user's brand colour replaces the first accent (kept readable on the style's background)."""
    accent = (accent or "").strip()
    if not accent:
        return style
    if not accent.startswith("#"):
        accent = "#" + accent
    if len(accent) not in (4, 7):
        return style
    out = dict(style)
    out["palette"] = {**style["palette"], "a": accent}
    return out


def catalog_text() -> str:
    return "\n".join(f"- {k}：{v['name']}——{v['desc']}" for k, v in STYLES.items())
