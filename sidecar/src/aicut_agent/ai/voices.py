"""Voice catalogs for the settings / voiceover dropdowns (Azure, Edge, OpenAI).

Each voice: {value, label, name, gender, locale, group, styles}. Lists are cached
in memory and on disk for a day; Azure needs the key, Edge needs nothing.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from ..config import Config
from .tts import azure_voices

CACHE_SEC = 24 * 3600

# Locales shown in the dropdown, in this order.
LOCALES = {
    "zh-CN": "普通话", "zh-CN-liaoning": "东北话", "zh-CN-sichuan": "四川话",
    "zh-CN-shaanxi": "陕西话", "zh-CN-henan": "河南话", "zh-CN-shandong": "山东话",
    "zh-CN-guangxi": "广西口音普通话", "wuu-CN": "吴语（上海话）", "yue-CN": "粤语（广东）",
    "zh-HK": "粤语（香港）", "zh-TW": "台湾国语", "en-US": "英语（美国）", "en-GB": "英语（英国）",
    "ja-JP": "日语", "ko-KR": "韩语",
}
GENDER = {"Female": "女声", "Male": "男声", "Neutral": "中性"}
GENDER_ORDER = {"Female": 0, "Male": 1, "Neutral": 2}

STYLE_ZH = {
    "advertisement_upbeat": "广告（欢快）", "affectionate": "亲切", "angry": "生气", "assistant": "助手",
    "calm": "平静", "chat": "聊天", "chat-casual": "随意聊天", "cheerful": "欢快",
    "customerservice": "客服", "depressed": "沮丧", "determined": "坚定", "disgruntled": "不满",
    "disgusted": "厌恶", "documentary-narration": "纪录片旁白", "embarrassed": "尴尬",
    "empathetic": "共情", "envious": "羡慕", "excited": "兴奋", "fearful": "害怕", "friendly": "友好",
    "gentle": "温柔", "happy": "开心", "hopeful": "充满希望", "jealous": "嫉妒", "joyful": "喜悦",
    "livecommercial": "直播带货", "lyrical": "抒情", "narration-professional": "专业旁白",
    "narration-relaxed": "轻松旁白", "newscast": "新闻播报", "newscast-casual": "轻松新闻",
    "newscast-formal": "正式新闻", "poetry-reading": "诗歌朗诵", "regretful": "遗憾",
    "relieved": "释然", "sad": "悲伤", "serious": "严肃", "shouting": "喊叫", "shy": "害羞",
    "softvoice": "轻声", "sorry": "抱歉", "sports_commentary": "体育解说",
    "sports_commentary_excited": "体育解说（激动）", "story": "讲故事", "strict": "严厉",
    "surprised": "惊讶", "terrified": "恐惧", "unfriendly": "冷淡", "whispering": "耳语",
    "angry-sad": "又气又伤心", "confused": "困惑", "agent": "客服代理", "audiobook": "有声书",
    "customer_call_center": "呼叫中心", "educational": "教学", "narrator": "旁白", "cute": "可爱",
    "customer-service": "客服", "comforting": "安慰", "debating": "辩论", "encouraging": "鼓励",
    "complaining": "抱怨", "conversation": "对话", "funny": "搞笑", "voice-assistant": "语音助手",
    "disappointed": "失望", "curious": "好奇", "guilty": "内疚", "lonely": "孤独",
    "story-telling": "讲故事", "tired": "疲惫", "anxious": "焦虑", "sentimental": "多愁善感",
    "assassin": "刺客", "captain": "队长", "cavalier": "骑士", "prince": "王子",
    "game-narrator": "游戏旁白", "geomancer": "风水师", "poet": "诗人", "sports-commentary": "体育解说",
    "sports-commentary-excited": "体育解说（激动）", "live-commercial": "直播带货", "nervous": "紧张",
    "advertisement-upbeat": "广告（欢快）", "news": "新闻",
}
TRAITS_ZH = {k.lower(): v for k, v in {
    "Warm": "温暖", "Lively": "活泼", "Passion": "激情", "Sunshine": "阳光", "Cute": "可爱",
    "Professional": "专业", "Reliable": "可靠", "Humorous": "幽默", "Friendly": "友好",
    "Positive": "积极", "Bright": "明亮", "News": "新闻", "Novel": "小说", "Cartoon": "动漫",
    "Sports": "体育", "Dialect": "方言", "General": "通用", "Conversation": "对话",
    "Copilot": "助手", "Pleasant": "悦耳", "Calm": "沉稳", "Confident": "自信",
    "Chat": "聊天", "Narration": "旁白", "Podcast": "播客", "Casual": "随和", "Audiobook": "有声书",
    "Audiobooks": "有声书", "Assistant": "助手", "Cheerful": "开朗", "Sincere": "真诚", "Formal": "正式",
    "Gentle": "温柔", "Engaging": "有感染力", "E-learning": "在线教育", "Learning": "教育",
    "Crisp": "清脆", "Deep": "低沉", "Animated": "生动", "Authentic": "自然", "Gaming": "游戏",
    "Clear": "清晰", "Approachable": "亲和", "Upbeat": "轻快", "Serious": "严肃",
    "Advertisement": "广告", "Meditation": "冥想", "Light-Hearted": "轻松", "Mature": "成熟",
    "Emotional": "富有感情", "Caring": "体贴", "Soothing": "舒缓", "Youthful": "年轻",
    "Documentary": "纪录片", "Soft": "柔和", "Empathetic": "共情", "Curious": "好奇",
    "Smooth": "流畅", "Social Media": "社交媒体", "Whimsical": "俏皮", "Thoughtful": "细腻",
    "Knowledgable": "博学", "Story": "故事", "Versatile": "多面", "Resonant": "浑厚", "Shy": "害羞",
    "Polite": "礼貌", "Honest": "诚恳", "Authoritative": "权威", "Expressive": "富有表现力",
    "Customer Service": "客服", "Call Center": "呼叫中心", "Well-Rounded": "全面", "Hoarse": "沙哑",
    "Strong": "有力",
}.items()}
# Edge's catalog has no Chinese display names; these are the official ones.
EDGE_NAMES = {
    "Xiaoxiao": "晓晓", "Xiaoyi": "晓伊", "Yunjian": "云健", "Yunxi": "云希", "Yunxia": "云夏",
    "Yunyang": "云扬", "Xiaobei": "晓北", "Xiaoni": "晓妮", "HiuGaai": "曉佳", "HiuMaan": "曉曼",
    "WanLung": "雲龍", "HsiaoChen": "曉臻", "YunJhe": "雲哲", "HsiaoYu": "曉雨",
}

OPENAI_VOICES = [
    ("alloy", "中性"), ("ash", "男声"), ("ballad", "男声"), ("coral", "女声"), ("echo", "男声"),
    ("fable", "男声"), ("nova", "女声"), ("onyx", "男声"), ("sage", "女声"), ("shimmer", "女声"),
    ("verse", "男声"),
]

_memory: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _cache_file(engine: str) -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"voices-{engine}.json"


def _traits(tag: dict | None) -> list[str]:
    if not tag:
        return []
    words: list[str] = []
    for key in ("ContentCategories", "VoicePersonalities", "TailoredScenarios"):
        for w in tag.get(key) or []:
            w = w.strip()
            zh = TRAITS_ZH.get(w.lower(), w)
            if w and zh not in words:
                words.append(zh)
    return words[:4]


def _short_label(short_name: str) -> str:
    m = re.match(r"^[a-z]{2,3}-[A-Z]{2}(?:-[a-z]+)?-(.+?)Neural$", short_name)
    return m.group(1) if m else short_name


def _entry(value: str, name: str, gender: str, locale: str, styles: list[str],
           traits: list[str]) -> dict[str, Any]:
    extra = []
    if "Multilingual" in value:
        extra.append("多语种")
    if ":DragonHD" in value or "HD" in _short_label(value).replace("Multilingual", ""):
        extra.append("HD")
    detail = "、".join(extra + traits)
    if styles:
        detail = (detail + "，" if detail else "") + f"{len(styles)} 种风格"
    label = f"{name}（{GENDER.get(gender, gender)}）" + (f" · {detail}" if detail else "") + f"  [{value}]"
    return {"value": value, "label": label, "name": name, "gender": gender, "locale": locale,
            "group": f"{LOCALES.get(locale, locale)} · {GENDER.get(gender, gender)}",
            "styles": [{"value": s, "label": f"{STYLE_ZH.get(s, s)}（{s}）"} for s in styles]}


def _sort(voices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = list(LOCALES)
    # Classic "...Neural" voices first, then multilingual, then new families ("Name:Model").
    return sorted(voices, key=lambda v: (order.index(v["locale"]), GENDER_ORDER.get(v["gender"], 9),
                                         ":" in v["value"], "Multilingual" in v["value"], v["value"]))


async def _azure(cfg: Config) -> list[dict[str, Any]]:
    out = []
    for v in await azure_voices(cfg):
        if v.get("Locale") not in LOCALES or v.get("Status") == "Deprecated":
            continue
        name = v.get("LocalName") or v.get("DisplayName") or _short_label(v["ShortName"])
        out.append(_entry(v["ShortName"], name, v.get("Gender", ""), v["Locale"],
                          v.get("StyleList") or [], _traits(v.get("VoiceTag"))))
    return _sort(out)


async def _edge() -> list[dict[str, Any]]:
    import edge_tts

    out = []
    for v in await edge_tts.list_voices():
        if v.get("Locale") not in LOCALES:
            continue
        short = _short_label(v["ShortName"])
        name = EDGE_NAMES.get(short, short)
        out.append(_entry(v["ShortName"], name, v.get("Gender", ""), v["Locale"], [],
                          _traits(v.get("VoiceTag"))))
    return _sort(out)


def _openai() -> list[dict[str, Any]]:
    return [{"value": v, "label": f"{v}（{g}）", "name": v, "gender": g, "locale": "multi",
             "group": "OpenAI 音色（多语种）", "styles": []} for v, g in OPENAI_VOICES]


async def list_voices(cfg: Config, engine: str, refresh: bool = False) -> list[dict[str, Any]]:
    if engine == "openai":
        return _openai()
    if engine not in ("azure", "edge"):
        raise ValueError(f"unknown TTS engine '{engine}'")
    now = time.time()
    if not refresh and engine in _memory and now - _memory[engine][0] < CACHE_SEC:
        return _memory[engine][1]
    cache = _cache_file(engine)
    if not refresh and cache.exists() and now - cache.stat().st_mtime < CACHE_SEC:
        voices = json.loads(cache.read_text(encoding="utf-8"))
    else:
        voices = await (_azure(cfg) if engine == "azure" else _edge())
        cache.write_text(json.dumps(voices, ensure_ascii=False), encoding="utf-8")
    _memory[engine] = (now, voices)
    return voices
