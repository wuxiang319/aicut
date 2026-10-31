"""Prompts for Muse: the 5-aspect cinema standard of the muse-video-orchestrator skill.

The language model only writes the parts that need imagination (shot description, dialogue,
character looks). Everything that must be exact is assembled here in code: the aspect-ratio
sentence, the reference-image sentence, the character cards (verbatim in every scene), who stays
silent, the quality anchors. That keeps every scene consistent and every prompt reproducible.
"""

from __future__ import annotations

import re
from typing import Any

from .run import aspect_prefix

QUALITY = {
    "写实电影": "电影质感，写实实拍，胶片颗粒，拒绝塑料感，拒绝3D塑料感，拒绝恐怖谷，拒绝游戏CG感。",
    "吉卜力手绘": "吉卜力式日本手绘动画风格，赛璐璐质感，水彩天空，手绘线条感，清新明亮，拒绝3D塑料感。",
    "皮克斯3D": "皮克斯式3D动画风格，材质细腻，柔和的次表面散射，明亮糖果色调，柔光，拒绝恐怖谷。",
    "科幻IMAX": "科幻电影质感，IMAX级摄影，写实特效，高动态范围，电影颗粒，拒绝游戏CG感。",
    "国风水墨": "中国水墨动画风格，宣纸纹理，留白意境，淡彩晕染，笔触灵动，拒绝3D塑料感。",
    "广告大片": "高端商业广告质感，棚拍级布光，干净的高光与反射，浅景深，色彩精致，拒绝塑料感，拒绝廉价感。",
}
STYLES = list(QUALITY)

GUIDE = """Muse 视频提示词规范（五要素电影标准，每段 10 秒）：
1. 主体：年龄、身份、服装（做旧细节、面料）、外貌特征、真实皮肤纹理。
2. 主体动作：按时间顺序的细小动作、手势、走位、视线方向、互动反应。
3. 场景：环境动态、天气、光线（丁达尔光束、黄金时刻、钨丝灯、霓虹反光）、漂浮粒子、蒸汽、薄雾。
4. 景别构图：景别（特写 / 近景 / 中景 / 全景）、主体在画面中的位置、前后景分离、焦点虚化。
5. 运镜：运动方式（缓慢推进、环绕、横移、升降、荷兰角）、机位角度、景深、镜头透视。
要求：一段只写一个连续的镜头和动作，10 秒内能完成；描写具体、有画面感，不要空洞形容词；
物理现象要合理（必要时写清楚“绝不能出现什么”）；不要写字幕、文字、水印、Logo（产品自身的标志除外）。
台词规则：每段最多 2 个人说话，合计不超过 45 个字（普通话约每秒 5 个字）；避免多音字和容易读错的词
（例如写“我在这个行业干了十年”，不写“我在这行干了十年”），不要加拼音；不说话的人要闭嘴。"""

EXAMPLES = """参考示例（实测效果好的写法）：
- 电影质感，写实实拍。一位50岁中国乡村男教师，穿洗得发白的浅蓝衬衫，袖口挽起，真实皮肤纹理与细纹。站在简陋乡村教室讲台，斑驳墙面露红砖，深绿黑板写满白色粉笔数学公式。午后阳光透过木窗形成强烈丁达尔光束，空气中有微尘漂浮。中近景，镜头从教师侧后方缓慢推进并环绕至侧脸，焦点锁定面部，背景柔和虚化。教师停笔转身面向学生，左手做讲解手势，眼神专注而温和有光。暖黄色调，胶片颗粒质感。
- 黄昏时分的城市街头，铁板上食物滋滋作响、蒸汽升腾，头顶一串暖黄灯泡在晚风中轻晃。中景起幅，镜头缓慢横移，焦点锁定摊主翻动铁板的手部，背景行人虚化成流动光斑。摊主抬头招呼客人，露出市井而热情的笑容。钨丝灯暖色调，高对比。
- 宇航员独自站在废弃空间站的观景舱前，舱外是巨大的土星环与深邃星空，舱内应急红灯缓慢旋转；宇航员的呼吸只在面罩内侧凝成一层薄雾，雾气绝不脱离面罩内壁。超广角固定机位，缓慢向宇航员背影推进。宇航员抬手触碰舷窗，窗外一颗流星划过。冷蓝与暗红对比色调。"""

SYSTEM = "你是电影导演兼 AI 视频提示词专家，熟悉 Meta Muse 视频模型。只输出 JSON。"


def quality(style: str) -> str:
    return QUALITY.get(style) or (style.strip().rstrip("。") + "。" if style.strip() else QUALITY["写实电影"])


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def dialogue_text(lines: list[dict[str, Any]]) -> str:
    """角色：“台词” for every line, the way Muse speaks them."""
    out = []
    for ln in lines or []:
        t = clean(ln.get("text")).strip("“”\"")
        if t:
            who = clean(ln.get("speaker")) or "画外音"
            out.append(f"{who}：“{t}”")
    return "".join(out)


def silence_text(lines: list[dict[str, Any]], present: list[str]) -> str:
    """Lip-sync rule: everyone in the shot who is not speaking keeps the mouth shut."""
    speakers = [clean(ln.get("speaker")) for ln in lines or [] if clean(ln.get("text"))]
    if not speakers:
        return "画面中的人物都不说话、不张嘴，只有环境声。" if present else "没有人物说话，只有环境声和音效。"
    parts = []
    for who in present:
        if who not in speakers:
            parts.append(f"{who}全程闭嘴、不说话、只在听")
    if len(set(speakers)) == 2:
        a, b = list(dict.fromkeys(speakers))
        parts.append(f"{a}说话时{b}闭嘴，{b}说话时{a}闭嘴")
    parts.append("只有正在说话的人嘴巴在动；听的人背对镜头或在过肩镜头的前景")
    return "；".join(parts) + "。"


# ---------------------------------------------------------------------------
# one clip

async def polish(writer, idea: str, *, orientation: str, refs: str, dialogue: str, style: str) -> str:
    """User's idea -> the visual part of one Muse prompt (no aspect / refs / quality sentences)."""
    what = {"": "", "character": "会附上人物造型图（人物外貌以图片为准，不要描写长相细节）。",
            "product": "会附上产品图片（产品外观以图片为准，重点写产品怎么出场、怎么被使用、光线怎么打）。",
            "photo": "会附上一张照片作为画面起点（只写照片里的东西怎么动、镜头怎么运动，不要改变画面内容）。"}[refs]
    ask = (f"{GUIDE}\n\n{EXAMPLES}\n\n用户想要的画面：{idea}\n{what}"
           + (f"片中台词（原样保留，不要改字）：{dialogue}\n" if dialogue else "片中不要有人说话。\n")
           + f"风格：{style or '写实电影'}。\n"
           "按五要素写成一段 120~260 字的中文提示词（只写画面和声音的描述本身，不要写画面比例、不要写“生成视频”、"
           "不要写质量词，这些会自动加上）。输出 JSON：{\"prompt\": \"...\"}")
    data = await writer.ask_json(SYSTEM, ask)
    text = clean(data.get("prompt") if isinstance(data, dict) else "")
    if not text:
        raise RuntimeError("大模型没有写出提示词")
    return text


def compose(visual: str, *, orientation: str, refs: str = "", style: str = "写实电影", dialogue: str = "",
            present: list[str] | None = None, lines: list[dict[str, Any]] | None = None,
            ref_names: list[str] | None = None, cards: list[str] | None = None) -> str:
    """The exact text sent to Muse for one scene."""
    parts = [aspect_prefix(orientation, refs)]
    if refs == "character":
        parts.append("根据上传的人物造型图，保持人物外貌、服装、发型完全一致，不得换脸、不得漂移。")
        if ref_names:
            parts.append(f"上传的造型图依次为：{'、'.join(ref_names)}。")
    for c in cards or []:
        parts.append(f"【{c}】")
    parts.append(clean(visual).rstrip("。") + "。")
    if lines:
        parts.append(dialogue_text(lines))
        parts.append(silence_text(lines, present or []))
    elif dialogue:
        parts.append(dialogue if dialogue[-1] in "。！？”\"" else dialogue + "。")
    else:
        parts.append(silence_text([], present or []))
    parts.append(quality(style))
    return "".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# story / ad storyboard

async def storyboard(writer, brief: str, *, genre: str, scenes: int, orientation: str, style: str,
                     title: str = "", has_product_images: bool = False) -> dict[str, Any]:
    """-> {title, characters: [{id, name, card, voice}], scenes: [{title, visual, characters: [id], lines:
    [{speaker (name), text}]}]}"""
    if genre == "ad":
        what = (f"产品广告片：{scenes} 个 10 秒镜头，组成一条完整的广告（开场抓人 → 卖点展示 → 使用场景 → 收尾品牌口号）。"
                + ("会附上产品图片，产品外观以图片为准。" if has_product_images else "")
                + "可以有一个画外音旁白（speaker 写“旁白”）或出镜人物；每段台词不超过 30 字。"
                  "出镜人物也要写进 characters（没有就留空数组）。")
    else:
        what = (f"剧情短片：{scenes} 个 10 秒镜头，按时间顺序讲完一个完整的小故事（起承转合，结尾有落点）。"
                "人物最多 4 个，每段出场人物最多 2 到 3 个。")
    ask = (f"{GUIDE}\n\n{EXAMPLES}\n\n任务：{what}\n风格：{style or '写实电影'}；画面：{'横屏16:9' if orientation == 'landscape' else '竖屏9:16'}。\n"
           f"内容 / 故事：{brief}\n" + (f"片名：{title}\n" if title else "")
           + "\n要求：\n"
             "- characters：每个反复出现的人物一张固定的“造型卡”card（年龄、性别、脸型发型、服装颜色款式、配饰，"
             "60 字左右，具体到可以画出来，所有镜头都会原样使用）；voice 写声音特点（例如“低沉沙哑的中年男声”）。"
             "id 用英文小写字母（例如 wei、xiaoshan）。\n"
             "- scenes：每段 visual 按五要素写 100~200 字，只写这一段的场景、动作、景别和运镜，"
             "不要重复人物的长相服装（造型卡会自动加上），提到人物时用名字；characters 写这段出镜人物的 id；"
             "lines 是这段的台词（可以为空数组），speaker 用人物名字。\n"
             "- 前后镜头的场景、光线、时间要连贯。\n"
             "输出 JSON：{\"title\": \"片名\", \"characters\": [{\"id\", \"name\", \"card\", \"voice\"}], "
             "\"scenes\": [{\"title\": \"这段一句话概括\", \"visual\": \"...\", \"characters\": [\"id\"], "
             "\"lines\": [{\"speaker\": \"名字\", \"text\": \"台词\"}]}]}")
    data = await writer.ask_json(SYSTEM, ask, max_tokens=8000)
    if not isinstance(data, dict) or not data.get("scenes"):
        raise RuntimeError("大模型没有写出分镜")
    return normalize_plan(data, scenes)


def normalize_plan(data: dict[str, Any], limit: int | None = None) -> dict[str, Any]:
    chars, seen = [], set()
    for k, c in enumerate(data.get("characters") or []):
        cid = re.sub(r"[^a-z0-9_]", "", str(c.get("id") or "").lower()) or f"c{k + 1}"
        while cid in seen:
            cid += "x"
        seen.add(cid)
        chars.append({"id": cid, "name": clean(c.get("name")) or cid, "card": clean(c.get("card")),
                      "voice": clean(c.get("voice")), "portrait": c.get("portrait") or ""})
    by_name = {c["name"]: c["id"] for c in chars}
    scenes = []
    for s in (data.get("scenes") or [])[: limit or None]:
        ids = []
        for x in s.get("characters") or []:
            x = str(x)
            cid = x if x in seen else by_name.get(x)
            if cid and cid not in ids:
                ids.append(cid)
        lines = [{"speaker": clean(ln.get("speaker")), "text": clean(ln.get("text")).strip("“”\"")}
                 for ln in s.get("lines") or [] if clean(ln.get("text"))]
        for ln in lines:  # a speaker on screen must be in the shot
            cid = by_name.get(ln["speaker"])
            if cid and cid not in ids:
                ids.append(cid)
        scenes.append({"title": clean(s.get("title")), "visual": clean(s.get("visual") or s.get("prompt")),
                       "characters": ids[:3], "lines": lines})
    return {"title": clean(data.get("title")) or "AI短剧", "characters": chars, "scenes": scenes}


def portrait_prompt(card: str, name: str, style: str) -> str:
    return (f"人物定妆照：{name}。{card}。正面半身像，人物居中，表情自然，固定造型，纯深灰色背景，均匀的棚拍柔光，"
            f"画面干净，没有文字和水印。{quality(style)}")


# ---------------------------------------------------------------------------
# short video background

async def short_video_visuals(writer, chunks: list[str], *, theme: str, topic: str, orientation: str) -> list[str]:
    """One visual (no people speaking, no text) per ~10 s of the short video's lines."""
    ask = (f"{GUIDE}\n\n{EXAMPLES}\n\n要做一条文案类短视频（主题：{theme}{'；' + topic if topic else ''}），"
           f"画面是 {len(chunks)} 段 10 秒的背景镜头，字幕和配音会另外加上。"
           "每段背景要贴合这段时间里的文案意境，前后风格统一、能连起来看；画面里不要出现文字，"
           "人物可以出现但不说话（意境镜头、空镜优先）。\n"
           + "\n".join(f"第 {i + 1} 段的文案：{c}" for i, c in enumerate(chunks))
           + f"\n画面：{'竖屏9:16' if orientation == 'portrait' else '横屏16:9'}。"
             "每段按五要素写 80~160 字。输出 JSON：{\"visuals\": [\"...\", ...]}（正好 "
           + str(len(chunks)) + " 条）")
    data = await writer.ask_json(SYSTEM, ask)
    vis = [clean(v) for v in (data.get("visuals") if isinstance(data, dict) else data) or [] if clean(v)]
    if len(vis) < len(chunks):
        raise RuntimeError("大模型写的背景画面数量不够")
    return vis[: len(chunks)]
