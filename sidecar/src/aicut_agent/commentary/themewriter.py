"""LLM stages of the theme-style film commentary (主题解说): themes, structure, the lines of every beat, fact check.

Kept apart from writer.py: the story-retelling commentary is written there and is not touched. This Writer subclass only
adds the prompts; the calls it makes for the picture review (review_frames, pick_footage, rewrite_mismatches) and for the
read-back (fix_pronunciation) are the ones of the base class."""

from __future__ import annotations

from typing import Any

from . import names as names_lib
from .scenes import has_subtitles, sub_note
from .themeplan import BANNED, ERA_NAMES, IMAGINED, PAST, STRUCTURES, expand_ids, parse_eras
from .writer import THINK, THINK_OTHER, Writer

HUMOR = {
    "none": "不开玩笑，全程平实克制。",
    "light": "全篇有 2~4 处轻松的小调侃（对事不对人，不嘲讽主角，不堆网络梗），其余时候平实。",
    "more": "可以多一些幽默：每个段落最多一处俏皮话或反差，但不嘲讽主角，不堆网络梗，感人的地方不开玩笑。",
}

VOICE_GUIDE = """【叙述风格：温情、发人深思】
1. 你是一个讲故事的人，不是播报员。像对朋友讲一部你很喜欢的电影：平实、克制、有温度，有自己的看法。
2. 讲动机和因果，不讲镜头动作。每件事交代“他为什么这么做”“这对他意味着什么”，不要写“推开门、低头、转身”这样的动作流水账。
3. 少用强化词。不要用：{banned}。情绪靠事实和细节传达，不靠形容词和副词。
4. 好台词原样念出来：角色的原话用引号说出（type=quote，译成自然的中文，忠实不添油加醋，≤28 字），不要写成“他质问……”“她讥讽……”。
   不要写“某某说：”引出，直接念话。角色自己的声音比解说转述更有力：只要原片里有清晰、完整的台词，就优先用 quote 把它播出来，
   一段里的关键对白尽量多用原话（成片会尽量用角色自己的声音播出，找不到原声的才由解说员念），不要把能直接听的台词改写成叙述。{quote_rule}
5. 句子长短交替：多数 12~26 字，偶尔 4~10 字的短句做停顿（“可偏偏……”“后来呢”“事实上”）。每句只讲一件事，读出来像人在说话。
6. 讲完一件要紧的事，用一句话点出它的意味（type=view），不新增剧情，要具体到这个人这件事，不写空泛大道理。点评句约占全部句子的 15%~20%。
7. {humor}
8. 同一件事只说一次；相邻句子不要用同一个字开头；不用“随后”“接着”“然后”“此时”“这时”开头；不要连着三句用同一个主语；
   人名第一次出现写全，之后在名字和“他/她”之间自然交替；同一个人全篇用同一个称呼（人物表里写“外公”就不要一会儿“爷爷”，名字也不要换）。
   """ + names_lib.IDENTITY_RULE + """
9. 不出现“画面”“镜头”“可以看到”“只见”，也不出现“旁白道出”“画面显示”“台词里提到”（你就是解说员，素材只是素材，直接讲这件事本身）；不说“大家好”“今天我们来聊”“这部电影讲述了”；不说“感谢观看”“点赞”“关注”“下期”。
10. 事实（谁、做了什么、数字、因果）只能来自给出的事件链、台词和画面描述。观点可以有，但不能凭空添加剧情、人名、数字、年龄、时间。
11. 数字和外文名写成中文读法，便于配音。
12. 不要写成格言：“不是……而是……”“从来不是……”“往往……”这类对仗的警句，整部解说最多 3 句。不用“风雨同行”“岁月静好”“人间烟火”“治愈”这类套话。
    点评要像人在说话，说出你对这件事的真实看法。"""

JSON_NOTE = "只输出 JSON，不要任何解释。"


def voice_guide(humor: str, quotes: bool) -> str:
    return VOICE_GUIDE.format(
        banned="、".join(BANNED[:12]),
        humor=HUMOR.get(humor, HUMOR["light"]),
        quote_rule="" if quotes else "（这一版不要用 quote 句，台词都转述成叙述。）")


STORY_HEAD = ("（人物译名、规则、结局都以它为准；标了“推断”“推测”的内容片中没有明确依据，不要当事实讲；"
              "写着“片中没交代清楚”的，不要替它编）")


def story_block(storyline: str, head: str = "全片故事线") -> str:
    """The whole-film storyline for the prompts; empty (nothing added at all) when the run has none."""
    return f"\n{head}{STORY_HEAD}：\n{storyline.strip()}\n" if storyline and storyline.strip() else ""


def _era_tag(e: dict[str, Any]) -> str:
    era = e.get("era")
    return f"【{ERA_NAMES[era]}】" if era in (PAST, IMAGINED) else ""


def _events_block(events: list[dict[str, Any]], with_end: bool = False) -> str:
    rows = []
    for e in events:
        span = f"{e['time']}" if not with_end else f"{e['time']}~{e['end_time']}"
        rows.append(f"{e['id']} [{span}] {'★' * max(1, min(3, int(e.get('importance') or 2)))} {_era_tag(e)}{e['event']}")
    return "\n".join(rows)


class ThemeWriter(Writer):
    # ------------------------------------------------------------------ time lines
    async def tag_eras(self, events: list[dict[str, Any]], cast: str = "") -> dict[str, list[str]]:
        """Which events of the chain are not the film's 'now'. -> {"past": [ids], "imagined": [ids]}"""
        system = "你是严谨的影视叙事分析师，负责分清一部电影里的几条时间线。" + JSON_NOTE
        rows = "\n".join(f"{e['id']} [{e['time']}] {e['event']}" for e in events)
        user = f"""下面是一部电影按原片时间顺序整理的事件链。请给每个事件判断它属于哪条时间线：
- present（现在）：影片主线正在发生的事。大多数事件是这一类；
- past（过去）：闪回、回忆、前史——影片把它当作真实发生过的往事（童年、从前的经历、倒叙出来的前因）；
- imagined（想象）：片中人物讲出来的故事、幻想、梦境、幻觉——画面演出来了，但在片中并不是真的发生过。

判断依据：事件文字里的“多年前、小时候、回忆、闪回、他讲起、梦里、幻觉”等线索，以及前后事件的衔接（事件突然换了人物年龄、地点、画风，
又回到原来的处境）。只列出你有把握的；拿不准的当作 present。一部普通的线性电影，两个列表都可以是空的。
{('人物表：' + cast) if cast else ''}

事件链：
{rows}

输出 JSON：{{"past": ["E004-E012", "E031"], "imagined": ["E040-E050"]}}（编号可以写成范围）"""
        data = await self.ask_json(system, user, max_tokens=3000, temperature=0.1)
        return parse_eras(data if isinstance(data, dict) else {})

    # ------------------------------------------------------------------ themes
    async def propose_themes(self, scenes_text: str, events: list[dict[str, Any]], cast: str = "",
                             n: int = 3, hint: str = "", file_name: str = "", storyline: str = "") -> dict[str, Any]:
        system = "你是拥有百万粉丝的影视解说博主的主编，擅长从一部电影里提炼出让观众回味的观点，再围绕它讲故事。" + JSON_NOTE
        chars_rule = "沿用故事线里的人物和译名，一个人只有一个名字" if storyline else "统一的中文译名"
        user = f"""下面是一部电影的事件链（按时间顺序，每行“编号 [时间] 重要度 事件”，★★★ 是转折或真相）和按场景整理的台词与无台词画面描述。

事件链：
{_events_block(events)}

场景台词：
{scenes_text}{(chr(10) + sub_note(scenes_text)) if has_subtitles(scenes_text) else ''}
{story_block(storyline)}
{('已知的人物译名：' + cast) if cast else ''}
{('原片文件名（可以帮助判断片名）：' + file_name) if file_name else ''}
{('用户的想法：' + hint) if hint else ''}
任务：先通读，然后为这部电影提出 {n} 个**角度明显不同**的解说主题（不是同一个主题换几种说法）。每个主题包括：
- title：给人看的短标题，≤12 字；
- thesis：一句话主旨，≤40 字。它是一个观点或判断，不是剧情概述，要具体到这部片的人和事，不要“爱与成长”“人性”这类空话。
  好的写法像：“她把一辈子的积蓄算得清清楚楚，却算不出一个人陪着是什么价”；
- angle：切入角度，2 句以内：从谁的视角讲、用什么悬念牵着观众、哪条线是主线；
- reveal：全片最能支撑主旨的那个事件 {{"event": "E0xx", "why": "为什么"}}；
- cold_open：开头 40 秒用哪个事件开口 {{"event": "E0xx", "why": "为什么"}}。要选全片最抓人的一拍，可以来自中后段，
  但不能把最终答案提前讲完；
- keep：主线事件的编号列表。这些一定讲清楚前因后果，通常占事件总数的 40%~60%，★★★ 事件基本都在里面；
- drop：可以不讲的事件编号（支线、重复、次要的铺垫），和 drop_note 一句话说明为什么可以删；
- ending：结尾那 60~90 秒的“发人深思”往哪个具体的意象或台词落，再落到什么普遍的生活经验（亲人、时间、遗憾、和解、选择……），1~2 句，要具体；
- mood：配乐情绪标签，2~3 个词（如 温情、忧伤、克制、释然）；
- structure：这条解说按什么顺序讲故事。事件链里有【过去】【想象】标注时（片子有几条时间线）才需要选，否则写 film：
  film = 原片顺序；story = 过去在前，先把过去的事讲完，再回到现在；frame = 现在-过去-现在，先抛出现在的处境，中间讲过去，最后回到现在。
  按主旨选，不要为了花样而重排；拿不准就写 film。

另外给出：片名（能推断就写，推断不出写“本片”）、一句话剧情 logline、题材 genre、人物表 characters（{chars_rule}）、recommend（你最推荐第几个主题）。

输出 JSON：
{{"title": "片名", "logline": "…", "genre": ["剧情"],
 "characters": [{{"name": "中文名", "orig": "原文名", "note": "身份/关系"}}],
 "themes": [{{"title": "…", "thesis": "…", "angle": "…", "reveal": {{"event": "E021", "why": "…"}},
   "cold_open": {{"event": "E015", "why": "…"}}, "keep": ["E001", "E002"], "drop": ["E010"], "drop_note": "…",
   "ending": "…", "mood": ["温情", "忧伤"], "structure": "film"}}],
 "recommend": 1}}"""
        data = await self.ask_json(system, user, max_tokens=8000, think=THINK)
        return data if isinstance(data, dict) else {"themes": data}

    # ------------------------------------------------------------------ structure
    async def plan_beats(self, theme: dict[str, Any], events: list[dict[str, Any]], cast: str, total_lines: int,
                         target_minutes: float, hook_note: str = "", extra: str = "", storyline: str = "",
                         overview: bool = False) -> list[dict[str, Any]]:
        system = "你是资深的影视解说编剧，负责搭解说的结构。" + JSON_NOTE
        keep = set(theme.get("keep") or [])
        drop = set(theme.get("drop") or [])
        rows = []
        for e in events:
            tag = "保留" if e["id"] in keep else ("可删" if e["id"] in drop else "")
            rows.append(f"{e['id']} [{e['time']}，片长 {e.get('span', 0):.0f} 秒] "
                        f"{'★' * max(1, min(3, int(e.get('importance') or 2)))} {tag} {_era_tag(e)}{e['event']}")
        reveal = (theme.get("reveal") or {}).get("event") or ""
        cold = (theme.get("cold_open") or {}).get("event") or ""
        timeline_rule = ""
        if any(e.get("era") in (PAST, IMAGINED) for e in events):
            timeline_rule = (f"7. 事件链里标了【过去】【想象】的是另一条时间线。**每一段只讲同一条时间线上的事件**，不要把现在和过去（或想象）混在一段里；"
                             f"每段的 events 仍按电影里的先后排列。这条解说的结构是“{STRUCTURES.get(theme.get('structure', 'film'), '原片顺序')}”，"
                             "段落最后的先后顺序由程序按这个结构排好，你只管把段分对。")
        overview_rule = ""
        if overview:
            overview_rule = ("8. 冷开场之后，程序会另加一段“整体介绍”，把全片的背景、人物和来龙去脉先讲给观众。**这一段你不要排**；"
                             "故事段因此不必再从头交代背景，把句数用在这个角度要讲深、讲透的事件上，每段仍要把因果讲清。\n")
        user = f"""要为一部电影做 {target_minutes:.0f} 分钟左右的主题解说，全片约 {total_lines} 句。主题已经定了：

标题：{theme.get('title', '')}
主旨：{theme.get('thesis', '')}
切入角度：{theme.get('angle', '')}
核心揭示：{reveal} {((theme.get('reveal') or {}).get('why') or '')}
冷开场：{cold} {((theme.get('cold_open') or {}).get('why') or '')}
结尾方向：{theme.get('ending', '')}
{('用户对开场的要求：' + hook_note) if hook_note else ''}{('用户的额外要求：' + extra) if extra else ''}
人物：{cast}
{story_block(storyline)}
事件链（编号 [时间] 重要度 标记 内容）：
{chr(10).join(rows)}

请把解说排成若干段（beat），**可以打乱时间线**：
1. 第 1 段 role=cold_open：冷开场，3~6 句（约 35~50 秒），用冷开场事件{cold}的那一拍开口，events 填这一拍的事件编号。
2. 之后是故事段 role=story，按电影的时间顺序往前讲，分 5~8 段。每段的 events 是这一段讲到的事件编号（按电影的时间顺序，
   必须包含“保留”的事件，“可删”的事件除非是后面某件事的原因，否则不讲；其余的挑着讲）。每个事件只能出现在一段里，冷开场用过的事件在故事里可以
   再出现，但要换一个讲法。
3. 核心揭示事件{reveal}要单独成一段 role=turn，这是全片的情绪高点，句数多一些，点评（view）句集中在这里。
4. 最后一段 role=essay：终章，5~8 句，用第一人称“我”或“我们”，不新增剧情（events 留空）。
5. 每段给：id（B1、B2……）、role、title（段落小标题）、events、lines（这段的句数）、purpose（这一段为主旨做什么，一句话）、
   mood（配乐情绪，一个词）。各段 lines 加起来约 {total_lines}，信息密集、重要的段多分。
6. 每句解说要配约 4 秒的原片画面，同一段画面不重复使用，所以一段的句数不能超过它的事件“片长”之和 ÷ 4。
   片长很短的事件（几十秒）不要硬分很多句；想多讲的地方，把相邻的事件合进同一段。
{timeline_rule}

{overview_rule}
输出 JSON：{{"beats": [{{"id": "B1", "role": "cold_open", "title": "…", "events": ["E015"], "lines": 5, "purpose": "…", "mood": "悬疑"}}]}}"""
        data = await self.ask_json(system, user, max_tokens=6000, think=THINK)
        beats = data.get("beats") if isinstance(data, dict) else data
        out = []
        for b in beats or []:
            if isinstance(b, dict) and b.get("id"):
                out.append({"id": str(b["id"]).strip(), "role": str(b.get("role") or "story").strip(),
                            "title": str(b.get("title") or "").strip(), "events": expand_ids(" ".join(b.get("events") or [])),
                            "lines": max(1, int(b.get("lines") or 8)) if str(b.get("lines") or "8").isdigit() else 8,
                            "purpose": str(b.get("purpose") or "").strip(), "mood": str(b.get("mood") or "").strip()})
        return out

    # ------------------------------------------------------------------ the lines
    async def write_beat(self, theme: dict[str, Any], beat: dict[str, Any], events: list[dict[str, Any]],
                         around: list[dict[str, Any]], material: str, cast: str, prev_tail: list[str],
                         humor: str, quotes: bool, first_story: bool, extra: str = "", ending_note: str = "",
                         hook_note: str = "", already: list[str] | None = None, era: str = "present",
                         transition: str = "", storyline: str = "", overview_done: bool = False,
                         after_overview: bool = False, play_note: str = "") -> list[dict[str, Any]]:
        """play_note: the scenes of this beat that the film plays by itself (playscene.note_for): not narrated."""
        system = "你是资深的中文影视解说编剧，擅长温情、发人深思的电影解说。" + JSON_NOTE
        role = beat.get("role")
        role_rules = ""
        if role == "cold_open":
            role_rules = f"""
这一段是冷开场，要在 3 秒内抓住观众：
- 第 1 句 ≤14 字，直接抛出悬念、反差或一个结果，不寒暄；
- 3~6 句，讲清这一拍里“谁、处在什么处境”，但不揭晓这一拍之后的答案；最后一句留一个问题，把观众吊住；
- 画面（at）都取自这一拍所在的时间附近。{('用户的要求：' + hook_note) if hook_note else ''}"""
        elif role == "essay":
            role_rules = f"""
这一段是终章，5~8 句，是整部解说的落点：
- 第一人称：用“我”或“我们”，像看完电影的人对朋友说心里话。要有个人的体会（“看到这儿我想起……”这样的联想可以有，
  但不要编造具体的个人经历），不是替片中人物总结；
- 从片中一个具体的意象或台词出发（一个物件、一个动作、一句话），再落到谁都有的生活经验（亲人、时间、遗憾、和解、选择……）。先小后大；
- 不要格言腔：不用“爱不是……而是……”“真正的……是……”这类对仗句，不用“风雨同行”“岁月静好”“人间烟火”这类套话，
  用朴素的句子说清楚你想到了什么；
- 最后一句有余味，≤20 字，不喊口号，不说教；
- 不新增剧情；不提自己的名字，不说“感谢”“点赞”“关注”“下期”“就分享到这里”；
- 呼应开头的悬念或主旨；type 一律写 essay；每句的 at 取片中与这句话相衬的一个画面（人物神情、关键物件、有代表性的场景，
  可以来自全片任何地方，每句不同）。{('用户对结尾的要求：' + ending_note) if ending_note else ''}"""
        elif role == "overview":
            reveal = theme.get("reveal") or {}
            keep_back = (f"核心揭示（{reveal.get('event', '')}{('：' + reveal['why']) if reveal.get('why') else ''}）这一件不要讲穿，"
                         "只说“直到后来才知道……”这样的话，把它留给后面的段落；其余的结局要交代清楚（人物最后怎样了）") \
                if reveal.get("event") else "结局要交代清楚（人物最后怎样了）"
            role_rules = f"""
这一段是整体介绍，要让没看过这部片的观众听完就知道它讲了什么，后面的段落才跟得上：
- 约 {int(beat.get('lines') or 8)} 句，type 一律写 fact（不要 view、quote、essay）：这里只讲故事，不点评，不抒情；
- 先用两三句交代背景：故事发生在哪里、主要人物是谁、各自什么身份和关系、处在什么处境；
- 然后按**真实发生的先后顺序**（不是影片讲述的顺序）把主线讲一遍：起因、几个转折、人物做了什么选择、结局怎样。一句一件事，带上因果，
  不堆人名（出场的人物要有身份，一个人只用一个称呼）；
- 片中有特殊的规则、设定、叙事层次（梦境、故事里的故事、另一条时间线）时，在讲到之前先说清楚；
- {keep_back}；
- 事实只来自故事线和事件，标了“推断”“推测”的不当事实讲，故事线里写“片中没交代清楚”的不要替它编；
- 冷开场已经讲过的那一拍，最多半句带过，不要再讲一遍；
- 每句的 at 照抄下面“全片的重要时刻”里的某个时间（mm:ss），挑与这句话讲的人和事最贴的那一刻，各句不同。"""
        elif role == "turn":
            role_rules = "\n这一段是全片的情绪高点：把核心揭示讲透，放慢节奏，原话（quote）和点评（view）集中在这里。"
        callback = ""
        if already:
            callback = ("\n这一段里有一件事冷开场已经讲过了，冷开场的句子是：\n" + "\n".join(f"「{t}」" for t in already)
                        + "\n讲到这件事时，**不要把这些内容再说一遍**：用一句话回扣开头（如“还记得开头那一幕吗”），"
                          "再讲冷开场没讲的部分——它的前因、旁人的反应、后来怎么样。")
        era_part = ""
        if role not in ("cold_open", "essay"):
            if era == PAST:
                era_part = "\n这一段讲的是过去发生的事（片中的回忆、前史）：用过去的口吻（“那年”“当时”“从前”），让观众分得清这不是现在。"
            elif era == IMAGINED:
                era_part = ("\n这一段是片中人物讲出来的故事，不是真的发生过：用“故事里”“据他说”“在他的讲述里”这样的口吻，"
                            "不要当成真实发生的事来叙述。")
            if transition:
                era_part += "\n" + transition
        if overview_done and role not in ("cold_open", "essay", "overview"):
            role_rules += ("\n前面已经有一段整体介绍，把全片的背景和来龙去脉讲过了：这一段**不要再复述梗概和背景**，"
                           "只把这些事件讲深——人物为什么这么做、这对他意味着什么、你怎么看。")
        bridge = ""
        if after_overview and not first_story:
            bridge = ("\n整体介绍刚讲完全片梗概，这是接下来的第一段细讲：第 1 句是过渡句（type=bridge），把观众从梗概带到这个角度，"
                      "如“故事大致就是这样，但我更想聊的是……”，≤20 字，不要重复梗概。")
        if first_story:
            bridge = "\n这是冷开场之后的第一段故事：第 1 句是过渡句（type=bridge），把观众带回故事开头，如“要弄清这一切，得从……说起”，≤20 字。"
        sub_part = ""
        if has_subtitles(material):
            sub_part = ("\n" + sub_note(material) + "\n原话 quote 句：该句台词后面有“｜字幕：”时，中文以这条字幕为准（去掉多余标点，"
                        "太长就取意缩短到 28 字以内），不要自己重新翻译；人名也按字幕。")
        n = int(beat.get("lines") or 8)
        cap = int(beat.get("cap") or 0)
        limit = (f"这一段的原片素材只有这么长，每句要配约 4 秒不重复的画面，所以**最多 {cap} 句**，不要超过；"
                 "素材短就少写，挑最要紧的讲。") if cap else ""
        user = f"""你在为一部电影写主题解说，现在写第 {beat['id']} 段《{beat.get('title', '')}》，约 {n} 句（可以少，不要多）。{limit}

全片主旨：{theme.get('thesis', '')}
切入角度：{theme.get('angle', '')}
这一段的任务：{beat.get('purpose', '')}
人物：{cast}
{story_block(storyline)}{('用户的额外要求：' + extra) if extra else ''}

这一段要讲的事件（编号 [起止时间] 重要度 内容）：
{_events_block(events, with_end=True)}

前后相邻的事件（只作背景，帮助交代因果，不要在这一段里展开讲）：
{_events_block(around) if around else '（无）'}

{('上一段最后几句解说：' + ' / '.join(prev_tail)) if prev_tail else ''}
{voice_guide(humor, quotes)}
{role_rules}{bridge}{callback}{era_part}{sub_part}{play_note}

每句解说用这些字段：
- text：解说词；
- type：fact（讲剧情）、view（点评）、quote（念角色原话）、bridge（过渡）、essay（终章）；
- events：这句讲到的事件编号（fact 和 quote 必填，view 填它点评的事件）；
- at：这句配的原片画面从哪一秒开始，**照抄下面素材里出现过的某个时间（mm:ss）**。画面会从这个时间起连续播放三五秒，
  所以要选能看到这句话说的人和事的那一刻（说到谁，就选有谁的画面）。同一段里不同的句子选不同的时间，让画面随叙述向前推进；
  点评句选相关人物的神情或反应。一句话如果讲的是几个事件，at 取其中最早的那一个。

本段素材（场景台词和无台词画面，行首是时间）：
{material}

输出 JSON：{{"lines": [{{"text": "…", "type": "fact", "events": ["E015"], "at": "12:34"}}]}}"""
        data = await self.ask_json(system, user, max_tokens=7000, temperature=0.7, think=THINK, light=True)
        lines = data.get("lines") if isinstance(data, dict) else data
        return [ln for ln in (lines or []) if isinstance(ln, dict) and str(ln.get("text") or "").strip()]

    # ------------------------------------------------------------------ checks and rewrites
    async def verify_facts(self, items: list[dict[str, Any]], ledger: list[dict[str, Any]], cast: str,
                           material: str = "") -> dict[str, dict[str, str]]:
        """items: [{id, type, text, events}] -> {id: {"problem", "fix"}} for the lines that state something the film does
        not support. The evidence is the event chain and the dialogue / picture descriptions of the stretch."""
        if not items:
            return {}
        system = "你是严谨的影视剧情核对员。" + JSON_NOTE
        rows = [f"{it['id']} | {it['type']} | 事件 {','.join(it.get('events') or []) or '—'} | {it['text']}" for it in items]
        user = f"""下面是一部电影解说的一部分旁白。事实依据有两份：事件链，和这一段原片的台词与无台词画面描述（行首是时间）。
请核对每句旁白里的**事实**：
- fact 和 quote 句：人名、谁对谁做了什么、数字、时间、因果、结果，在两份依据里能不能找到？
  写错了人、把先后因果弄反、夸大、或编造了依据里完全没有的事，才算有问题。依据里有的细节（年龄、时间、数字、物件）都算有依据，
  不要因为事件链里没写就判错；只是措辞、角度不同，也不算错；
- view 和 essay 句：是观点，可以主观，只有夹带了依据里没有的剧情事实（具体的人、事、数字）才算有问题；
- 拿不准的不要列出。只列出你有把握的错误。

人物：{cast}
事件链：
{_events_block(ledger)}

原片的台词与画面描述：
{material or '（无）'}{(chr(10) + sub_note(material)) if has_subtitles(material) else ''}

旁白：
{chr(10).join(rows)}

有问题的给出修改后的句子 fix：**只改错的那一小部分，其余原样保留，意思不要变成别的事**，12~28 字，口语化。没有问题就返回空列表。
输出 JSON：{{"issues": [{{"id": "L012", "problem": "哪里不对", "fix": "改好的句子"}}]}}"""
        data = await self.ask_json(system, user, max_tokens=4000, temperature=0.2, think=THINK_OTHER)
        out: dict[str, dict[str, str]] = {}
        for r in (data.get("issues") if isinstance(data, dict) else data) or []:
            if isinstance(r, dict) and r.get("id") and r.get("fix"):
                out[str(r["id"])] = {"problem": str(r.get("problem") or ""), "fix": " ".join(str(r["fix"]).split())}
        return out

    async def rewrite_lines(self, items: list[dict[str, Any]], instruction: str) -> dict[str, str]:
        """items: [{id, text, prev, next}] -> {id: new text}. The same job for every line: `instruction`."""
        if not items:
            return {}
        rows = [f"{it['id']} | 上一句「{it.get('prev') or '（无）'}」| 原句「{it['text']}」| 下一句「{it.get('next') or '（无）'}」"
                for it in items]
        user = f"""下面是影视解说旁白里需要改写的句子。改写要求：{instruction}
信息和语气保持不变，长度与原句相近（12~28 字），口语化，和上一句、下一句接得上，不要以“他/她说”开头。
{names_lib.IDENTITY_RULE}

{chr(10).join(rows)}

输出 JSON：{{"rewrites": [{{"id": "L012", "text": "新句子"}}]}}"""
        data = await self.ask_json("你是影视解说编辑。" + JSON_NOTE, user, temperature=0.4)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}
