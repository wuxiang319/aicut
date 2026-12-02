"""LLM writing stages: dossier + outline, per-act Scene-First lines, anchor repair, rewrites."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from .. import llmcall
from . import names as names_lib
from . import story as story_lib
from . import tuning
from .playscene import inside as play_inside, note_for as play_note_for
from .scenes import has_subtitles, hms, sub_note
from ..ai.llm import _endpoint
from ..config import Config

HOOK_STYLES = {
    "auto": "从下面 6 种里选最适合本片的一种",
    "suspense_question": "悬念问句：抛出一个具体问题，答案后面兑现",
    "result_first": "结果前置：先给结局的一个切面，再回头讲过程",
    "counter_intuitive": "反常识：说一个与直觉相反、但片中成立的事实",
    "ask_audience": "直问观众：把观众拉进情境，问题要具体",
    "detail_mystery": "细节悬念：点出一个观众现在看不懂的细节，承诺后面揭晓",
    "quote_open": "原声开场：用片中最炸的一句台词开口（hook 后紧跟一条原声 quote）",
}
MUTATION_RE = re.compile(
    r"(?:中枪|中弹|射杀|击毙|枪杀|打死|开枪|爆头|狙击|狙杀|枪击|被撞|撞飞|撞倒|冲撞|刺杀|刺死|捅死|勒死|毒死|摔死|坠亡|倒在血泊|横尸|横死|暴毙|身亡|丧命|倒地不起|毙命|遇害)"
)

ENDING_STYLES = {
    "auto": "按题材选择",
    "landing": "落点式：一句话收住主角命运，回扣主线",
    "question": "命题追问：从具体事件抽出一个问题，冷静地留给观众",
    "warm": "温柔余韵：用一个具体的小动作代替大道理",
    "reflect": "冷静反思：代价与信念，赢了什么、失去什么",
    "light": "轻松收尾：轻盈带笑，温暖一句，不说教",
    "echo": "首尾呼应：回扣开头的画面、台词或物件",
}

COMMON_RULES = """写作硬规则（来自电影深度解说 / 剧集解说 SOP，必须遵守）：
1. Scene-First：每一句解说只绑定一句真正出现在该场景里的台词（anchor）。anchor 必须从给出的场景台词里**逐字复制**连续的一段（英文 ≥4 个词，中文 / 日文 / 韩文 ≥6 个字），并且写对场景编号。
2. 解说只描述“这句台词所在的画面正在发生的事”，不要把前后剧情、片外信息、你自己的记忆写进来。拿不准就转述这句台词的意思。
3. 具体事实（人名、数字、日期、因果）只能来自台词或 dossier；没有出处就不写具体事实。
4. 说话人要对：写“X说/问”时这句台词必须真是 X 说的；分不清就写中性句（“两人坦白：……”）。全幕带“X说/问”的句子不超过 18%，不要连续两句都以“他/她说”开头；点名，不用“他/她”开头。
5. 对话多的场景：一句概括 + 至多一两句关键原话，不要逐轮转述。
6. 时间只往前走：后一句的 anchor 不早于前一句（钩子前 2 句除外）；相邻两句尽量用不同台词。
7. 每句 12~28 个汉字，一句讲一件事，口语化，不堆形容词，不用“其实”“可以说”凑字。数字和外文人名写成中文读法。
   唯一的例外是讲解句（有故事线时才会写）：可以到 40 字。除此之外每一句都**不要超过 28 个汉字**（标点不算），要讲清因果就拆成两句、
   或者压短，不要把一句越写越长——句子越长，成片越超时。
8. 场景里“[画面 V012 · 18 秒]”是没有台词、只靠画面交代的情节（★ = 推动剧情）。★ 的画面段要写进解说：这时 anchor 直接写它的编号
   （例如 "V012"），scene 写它所在的场景；画面段不能当原声 quote。
   连续的几条★画面如果是同一件事的延续，可以合成一句；但画面里突然发生的意外（撞击、枪响、闯入、有人倒下或被带走）必须单独交代，
   不能省略，也不能被前后句带过——否则上一句还在僵持、下一句局面就变了，剧情会断。
   这类句子要和其它句子一个口吻：把它当成剧情事件来讲，主语是人物，写他做了什么、发现了什么、结果如何，并和前后台词讲到的剧情接上
   （用人物名、因果、承接），不要照抄“[画面]”那行的字。**禁止**出现“此时/这时画面中”“画面里出现了”“镜头”“可以看到”“只见”
   这类描述图片的说法（写“林夏推开仓库门，地上的血迹让她愣住了”，不写“此时画面中出现了一扇门和血迹”）。
   同样**禁止**把素材来源写进解说：“旁白道出……”“画面显示……”“台词里提到……”“解说员说……”——你就是解说员，
   场景台词和画面描述都只是你的素材：直接讲这件事本身（写“他早就知道真相”，不写“旁白道出他早就知道真相”）。
9. 每一段至少落到一层：关键细节（凭什么看出来）、动机与反差、核心戏剧问题。每 60~90 秒要有一个小钩子（反转、新疑问、原声）。
10. 原声插句（type=quote）：角色自己的声音比解说转述更有力。凡是清晰、完整、有分量的台词（反转、摊牌、告白、怒斥、争执、金句，也包括让人物立住的普通对白），
   都优先用 quote 原样播出，而不是改写成“他说……”：挑一句或连续的几句（2~10 秒，有头有尾），anchor 写整句原文，subtitle 写忠实的中文译文（≤16 字；
   原片是中文就照抄）。quote 前一句解说做铺垫（不预告台词内容），后一句说后果/反应；前后解说不能依赖原声一定播出（不写“他说道：”）。
   两条 quote 之间隔 1 句解说即可，对话密集的戏可以一句解说带一条 quote。
11. """ + names_lib.IDENTITY_RULE + "\n"


# Calls that depend on the model's own ability (understanding the whole film, planning, writing and checking the
# narration) never run below this thinking effort, whatever the global setting; the rest (anchor repair, rewrites of
# a few lines, per-line picture checks, pronunciation) follow the user's setting.
THINK_WRITE = "@write"     # the kinds of call of commentary/tuning.py; the effort of each is a setting
THINK_EVENTS = "@events"
THINK_OTHER = "@other"
THINK = THINK_WRITE
VIDEO_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
# A video of any length costs the video model far more prompt tokens than this; an answer that reports less means the
# gateway dropped the video (the chat model behind this gateway silently answered "no video was attached").
MIN_VIDEO_PROMPT_TOKENS = 300
# The thinking of the model counts towards max_tokens (Gemini behind the gateway): a call that thinks for 5000 tokens under a
# limit of 6000 comes back after ~400 tokens of the answer with finish_reason "stop", a JSON cut off mid-way. The limit a
# caller names is for the answer; this much is added for the thinking (only a cap: nothing is spent unless it is used).
THINK_ROOM = {"medium": 6000, "high": 14000}
MAX_OUT = 65536
RATE_RETRIES = 3   # a 429 (rate limit / quota) is waited out up to this many times: 4, 8, 16 s; it costs no retry
TOKEN_RATE_RETRIES = 6   # a quota of tokens per minute (Azure) refills within a minute: 15, 30, 60, 60, 60, 60 s (or what the service asks)


class LlmError(RuntimeError):
    pass


def _extract_json(text: str) -> Any:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = text.find(opener), text.rfind(closer)
        if a >= 0 and b > a:
            try:
                return json.loads(text[a:b + 1])
            except json.JSONDecodeError:
                continue
    raise LlmError(f"大模型没有返回有效的 JSON：{text[:300]}")


class Writer:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base, self.key = _endpoint(cfg, "llm")
        self.model = cfg.get("llm", "chat_model")
        self.vision_model = cfg.get("llm", "vision_model") or self.model
        self.video_model = cfg.get("commentary", "video_model_name") or VIDEO_MODEL
        self.calls = 0

    async def ask_json(self, system: str, user: Any, *, vision: bool = False, retries: int = 2,
                       max_tokens: int | None = None, temperature: float = 0.6, think: str | None = None,
                       model: str | None = None, stream: bool = True, usage: dict[str, Any] | None = None,
                       light: bool = False) -> Any:
        """think: the least thinking effort this call may run at (THINK for the calls whose quality depends on the model's
        own ability); the user's 思考模式 setting applies when it is higher, and when it is off.
        model: another model than the chat / vision model (the video model). stream=False: one plain request;
        usage (a dict) is then filled with the answer's token counts.
        light: a call that gains little from a model that has only thinking on or off (the outline: its plot points are
        replaced by the event chain): such a model does not think here. Other models: no difference."""
        payload: dict[str, Any] = {
            "model": model or (self.vision_model if vision else self.model),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        force = None
        if isinstance(think, str) and think.startswith("@"):   # a kind of call: its own setting (AI 设置 > 一键解说)
            force, think = tuning.think_force(self.cfg, think[1:]), None
        llmcall.apply(self.cfg, payload, think, force)  # 思考模式 (AI 设置 > 大模型), read for every call
        if light:
            payload[llmcall.LIGHT] = True
        asked = payload.get("max_tokens")
        effort = str(payload.get("reasoning_effort") or "")
        room = THINK_ROOM.get(effort, 0)
        if llmcall.thinks_fully(self.cfg, payload):
            # GLM (on / off only) at 中 / 高 thinks as long as it likes: 60 000 tokens and more for a proofreading of one
            # episode, so any limit empties the answer (three truncated tries in a row gave "没有返回有效的 JSON：").
            # What bounds it is the time limit (AI 设置 > 大模型 > 思考最长等待), after which it is asked without thinking.
            payload.pop("max_tokens", None)
        elif asked and room:
            payload["max_tokens"] = min(MAX_OUT, int(asked) + room)
        last = None
        timeout = max(180.0, float(self.cfg.get("llm", "timeout") or 120))
        async with httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Bearer {self.key}"},
                                     timeout=httpx.Timeout(timeout, connect=20)) as client:
            attempt, limited = -1, 0
            while attempt < retries:
                attempt += 1
                self.calls += 1
                if attempt > 0 and attempt == retries and llmcall.thinks_fully(self.cfg, payload):
                    # the thinking tries failed (a stream the gateway cut off after 15 minutes, three times in a row, left
                    # an episode without its storyline): the last one is asked without thinking, which is fast and reliable
                    llmcall.log.warning("%s: last try without thinking after: %s", payload.get("model"), str(last)[:160])
                    payload["reasoning_effort"] = "none"
                    if asked:
                        payload["max_tokens"] = asked
                try:
                    resp = await llmcall.send(self.cfg, client, payload, stream)
                except httpx.HTTPError as e:
                    last = LlmError(f"大模型接口连接失败：{e}")
                    await asyncio.sleep(min(10.0, 2.0 * (attempt + 1)))
                    continue
                if resp.status_code >= 400:
                    last = LlmError(f"大模型接口 HTTP {resp.status_code}: {resp.text[:300]}")
                    if llmcall.is_rejection(resp.status_code, resp.text, payload):
                        llmcall.drop(payload, resp.text)  # this model takes no reasoning_effort: ask again without
                        continue
                    if resp.status_code in (400, 422) and asked and payload.get("max_tokens") != asked \
                            and "max" in resp.text.lower() and "token" in resp.text.lower():
                        payload["max_tokens"] = asked   # a model with a smaller limit: the caller's own number
                        continue
                    by_tokens = resp.status_code == 429 and llmcall.is_token_rate_limit(resp.text)
                    if resp.status_code == 429 and limited < (TOKEN_RATE_RETRIES if by_tokens else RATE_RETRIES):
                        limited += 1
                        attempt -= 1   # waiting out a rate limit does not use up one of the retries
                        wait = min(60.0, 15.0 * 2 ** (limited - 1)) if by_tokens else min(30.0, 4.0 * 2 ** (limited - 1))
                        hint = llmcall.retry_hint(resp.text)
                        await asyncio.sleep(min(120.0, max(wait, hint + 1)) if hint else wait)
                        continue
                    if resp.status_code in (400, 401, 403, 404):
                        break
                    if resp.status_code >= 500:
                        await asyncio.sleep(min(10.0, 2.0 * (attempt + 1)))
                    continue
                body = resp.json()
                if usage is not None:
                    usage.update(body.get("usage") or {})
                choice = body["choices"][0]
                content = choice["message"].get("content") or ""
                if choice.get("finish_reason") == "length" and attempt < retries:
                    # cut off by max_tokens (the model's thinking counts towards it): a cut-off answer can still hold a
                    # valid fragment (an events list) that would pass for the answer, so it is asked again with room
                    last = LlmError("大模型的回答被 max_tokens 截断")
                    payload["max_tokens"] = min(65536, int(payload.get("max_tokens") or 8192) * 2)
                    continue
                try:
                    return _extract_json(content)
                except LlmError as e:
                    last = e
                    # most often the answer was cut off (the thinking took the room): it gets more room as well as the hint
                    payload["max_tokens"] = min(MAX_OUT, int(payload["max_tokens"]) * 2) if payload.get("max_tokens") else None
                    if payload["max_tokens"] is None:
                        del payload["max_tokens"]
                    payload["messages"] = payload["messages"][:2] + [
                        {"role": "assistant", "content": content[:4000]},
                        {"role": "user", "content": "上面的输出不是有效 JSON。请只输出 JSON，不要任何解释。"}]
        raise last or LlmError("大模型调用失败")

    # ------------------------------------------------------------------
    async def outline(self, scenes_text: str, s: dict[str, Any], total_lines: int,
                      scene_ids: list[str], storyline: str = "") -> dict[str, Any]:
        kind = "电影深度解说" if s["kind"] == "film" else "剧集解说"
        note = sub_note(scenes_text)
        system = f"你是资深的中文影视解说编剧，正在为一部影片做{kind}的取证和结构规划。只输出 JSON。"
        user = f"""下面是原片按场景整理的台词转写（场景编号 [起止时间]，每行“时间 台词”）。
“[画面 V012 · 18 秒]”开头的行是没有台词的段落里画面上发生的事（审片员看图写的），★ 表示推动剧情；它们和台词一样是剧情证据，
很多关键情节（打斗、发现、离开、生死、反转）只在画面里交代，不要漏掉。

{scenes_text}{(chr(10) + note) if note else ""}
{(chr(10) + storyline + "上面是这部片的完整故事线，人物表（characters）以它为准，名字照抄，不要另起译名；情节点和结构也要和它一致。" + chr(10)) if storyline else ""}
任务：
{("本剧前几集已经出现的人物（这一集里再出现时沿用同样的中文译名）：" + s["series_cast"] + chr(10)) if s.get("series_cast") else ""}1. 通读全部场景，整理 dossier：人物（中文译名，统一全片用名）、按时间顺序的**全部**关键情节点（每条写清发生在哪些场景、证据是谁说了什么/做了什么/画面里发生了什么，
   importance 标重要程度：3 = 主线关键（反转、真相、生死、决定性的冲突或选择），2 = 推进剧情，1 = 铺垫或支线）、主题。宁可多列，不要漏掉主线情节。
2. 规划四幕结构（{"一幕建置、二幕对抗、三幕高潮与反转、四幕收束" if s["kind"] == "film" else "开场钩子与铺垫、发展、高潮反转、结尾悬念或收束"}），每幕对应一段连续的场景区间，四幕覆盖全片且不重叠；按剧情分量分配解说句数，合计约 {total_lines} 句（情节点密集、重要的幕多分，交代少的幕少分）。
3. 选钩子：全片最强的一拍（冲突爆发、反转、崩溃、摊牌），给出它所在场景和一句逐字复制的台词 anchor。开场白基调：{HOOK_STYLES.get(s["hook_style"], HOOK_STYLES["auto"])}。{("用户对开场白的要求：" + s["hook_note"]) if s.get("hook_note") else ""}
4. 给每一幕一个配乐情绪（如 紧张、悬疑、温情、激昂、忧伤、史诗、轻快），以及全片题材标签。

场景编号只能用这些：{scene_ids[0]} ~ {scene_ids[-1]}。

输出 JSON：
{{"title": "片名（能从台词或画面推断就写，推断不出写“本片”）",
  "logline": "一句话剧情",
  "genre": ["悬疑", "剧情"],
  "theme": "这部片真正在问什么",
  "characters": [{{"name": "中文名", "orig": "原文名", "note": "身份/关系"}}],
  "events": [{{"event": "…", "scenes": ["S010", "S012"], "evidence": "…", "importance": 3}}],
  "acts": [{{"act": 1, "title": "…", "first_scene": "S001", "last_scene": "S030", "lines": 60, "bgm_mood": "悬疑"}}],
  "hook": {{"scene": "S120", "anchor": "逐字台词", "text": "≤14 字的钩子解说", "style": "所用钩子类型"}}}}"""
        return await self.ask_json(system, user, think=THINK, light=True)

    async def act_lines(self, act: dict[str, Any], scenes_text: str, dossier: dict[str, Any],
                        s: dict[str, Any], is_first: bool, is_last: bool,
                        prev_tail: list[str], has_recap: bool = False,
                        act_scenes: set[str] | None = None, storyline: str = "",
                        play: list[dict[str, Any]] | None = None,
                        eras: dict[str, str] | None = None,
                        threads: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """play: the scenes of this act that the film plays by itself (playscene.py): no narration is written for them.
        eras: {event id: "past" | "imagined"} for a film that cuts between now and memories / a told story (clarity.py);
        events that are not in it are the present. Empty / None: the film has one time line.
        threads: {event id: name of the story line} for an episode that crosscuts several lines (clarity.tag_threads)."""
        kind = "电影深度解说" if s["kind"] == "film" else "剧集解说"
        n = int(act.get("lines") or 40)
        cast = "；".join(f"{c.get('name')}（{c.get('orig', '')}）{c.get('note', '')}"
                        for c in dossier.get("characters", [])[:30])
        all_events = [e for e in dossier.get("events", []) if isinstance(e, dict)]

        ledger = any(e.get("id") for e in all_events)  # the story ledger (commentary/story.py), not the dossier's list

        quota = story_lib.quotas([e for e in all_events if e.get("start") is not None]) if ledger else {}

        def ev(e: dict[str, Any]) -> str:
            imp = int(e.get("importance") or 2) if str(e.get("importance") or "2").isdigit() else 2
            head = f"{e['id']} [{e.get('time', '')}] " if e.get("id") else ""
            head += {"past": "【过去】", "imagined": "【想象】"}.get((eras or {}).get(e.get("id")), "")
            if (threads or {}).get(e.get("id")):
                head += f"【线：{threads[e['id']]}】"
            tail = f"：{e['evidence']}" if e.get("evidence") else ""
            want = f" ［至少 {quota[e['id']]} 句］" if e.get("id") in quota and e in mine else ""
            if play and e.get("start") is not None and play_inside(float(e["start"]), play, 0.5):
                return (f"- {head}{'★' * min(3, max(1, imp))} {e.get('event')}（{','.join(e.get('scenes', []))}）{tail}"
                        " 【原片原声连续播放，不用讲】")
            return f"- {head}{'★' * min(3, max(1, imp))} {e.get('event')}（{','.join(e.get('scenes', []))}）{tail}{want}"
        mine = [e for e in all_events if act_scenes and set(e.get("scenes") or []) & act_scenes]
        others = [e for e in all_events if e not in mine]
        events = ("本幕必须讲到的情节点（★★★ 一个都不能漏，★★ 尽量都讲到，★ 篇幅不够时可以一句带过）：\n"
                  + "\n".join(ev(e) for e in mine) + "\n其它幕的情节点（只作上下文，不要在本幕讲）：\n"
                  + "\n".join(ev(e) for e in others[:15 if ledger else 40])) if mine else "\n".join(ev(e) for e in all_events[:80])
        ledger_rules = """
事件链写法（上面的情节点是按时间顺序的完整事件链，每条有编号和原片时间）：
1. 每句解说在 JSON 里用 "events" 列出它讲到的事件编号（可以不止一个）；原声 quote 不用写。
2. 你只能挑着讲，但相邻两句之间观众必须看得懂因果：被你跳过的事件如果是后面某件事的原因，就要么和后面的事件合成一句，
   要么在后一句里带半句前因（例如“探员被撞飞后，打手现身……”），不能让上一句还在僵持、下一句局面已经变了。
3. 一句话讲多个事件时，这几个事件在原片里的时间必须相隔不超过 10 秒（看每条的时间）——这句配的画面是从第一个事件起连续播放的原片，
   只能同时拍到相隔很近的事；这句的 anchor 取其中最早的那个事件所在的台词或画面段（画面段写它的编号 V###）。
   相隔更远的事件分成两句讲。
4. ★★★ 事件（尤其是突然发生的意外：撞击、枪响、闯入、倒下）必须有一句讲到，不能被前后句带过。
4b. ★★★ 事件如果发生在没有台词的画面里（场景素材里标着 V### 的画面段），这一拍必须有一句解说以那个 V### 为 anchor，让这个画面真的演在成片里：
   不能把它塞进事后某句台词所在的那一句里（解说讲“鱼雷击中艇体”，配的却是三十秒后德克尔低头看控制台的反应镜头）。
   一次性动作（击中、爆炸、牺牲、倒下、坠毁、击毙）尤其如此：动作本身或它的直接结果必须在画面上。
5. ★★★ 事件后面的“至少 N 句”是这件事该得到的最少句数：事件挤在一起的地方（打斗、追逐、爆炸、坍塌、对决）是全片的高潮，
   要把过程讲完——谁对谁做了什么、转折在哪、结果怎样——不能用一句话带过一整场戏，更不能把最后的结果（爆炸、坠落、死亡、得救）漏掉。
   其它事件可以合并，高潮处不行。
5b. ★★★ 全片最后的决战 / 大高潮（事件链里标“高光”的事件，和靠近片尾的最后一场对决）是观众最期待的部分：
   每个“高光”事件都要有自己的一句，把那一下讲出来——谁被谁吞下、咬死、撞飞、砍中、击倒，当场的结果是什么；
   一个角色在高潮里被怪物 / 对手杀死、吞噬、重伤的瞬间尤其不能漏，也不能只讲他“倒地”或直接讲到他的下场而跳过过程。
   高光的那一句要用最有冲击力的画面做 anchor（V### 或台词），让这一下真正出现在成片里。
6. 剧情完整比篇幅重要：本幕的句数只是参考，★★★ 事件和它们的前因讲不完时，可以超出，成片时长长一些没有关系；
   本幕结尾处没有台词、靠画面讲的收尾戏（见事件链最后几条）也要讲完，不要在对白结束的地方就收住。
""" if ledger else ""
        explain_cap = max(3, n // 5) if (s["kind"] == "film" or s.get("clarity")) else max(2, n // 8)
        known_part = (f"""
前几集已经讲清楚的事（观众已经知道，**不要再解释**，直接用就行；人物第一次出现时也不用再介绍他是谁，除非他这一集有了新的身份）：
{s['series_known']}
""" if s.get("series_known") else "")
        storyline_rules = f"""
全片故事线（背景知识，事实以此为准；人名只用这里的写法）：
{storyline}
故事线写法（在上面“只描述这句台词所在画面里正在发生的事”的基础上放宽这一点）：
1. 每句解说仍然绑定这句台词或这段画面的 anchor，主要讲这个画面里发生的事；但可以用半句交代故事线里的背景，让没看过片的观众听得懂：
   人物第一次出现时带一句身份和关系；讲述的层次切换时点明（“接下来是翔太上吊前对着手机讲的”“回到现在的调查”）；
   剧情依赖的规则或设定，在第一次用到的地方点明；真相和反转的依据要说清楚，不要只丢结论。
2. 事件链里标着【规则】【身份】【叙事层次】【真相】【结局】【动机】的情节点来自故事线，是观众必须明白的事，★★★ 一个都不能漏。
3. 不写故事线里没有的事实；故事线里标了【推断】【推测】的和“没交代清楚”的地方，不要当事实讲，也不要替它编。
4. 讲解句（"role": "explain"）：规则、身份、叙事层次、真相的依据，半句交代不下时，可以单独写一句讲解句。它讲的是故事，不是画面：
   - 一句话讲清一件事：某条规则怎么起作用、某人是谁和谁什么关系、这段自白/录音是谁在什么时候说的、某个证据为什么推翻了某个说法。14~40 字；
   - 声画不必逐句对应：anchor 选和这件事相关的台词或画面段（讲谁就选有谁出场的，讲树的规则就选树出现的），配音时只要画面是相关的就行，
     不必是此刻正在发生的那件事；
   - 放在观众最需要它的地方：规则放在第一次用到之前，身份放在人物第一次重要出场的地方，叙事层次放在切换的地方；
   - 用 "events" 写出它讲的事件链编号（来自故事线的那几条）；每幕最多 {explain_cap} 句，只讲故事线里明确的事实。
   格式：{{"role": "explain", "scene": "S005", "anchor": "逐字台词", "text": "讲解句", "chapter": "小标题", "events": ["E031"]}}
{known_part}""" if storyline else ""
        sub_rules = """
字幕与锚点（场景台词里带“｜字幕：”或“[字幕 Z…]”）：
1. 台词行后面的“｜字幕：……”是屏幕上的官方中文字幕：解说里的人名、事实以字幕为准；anchor 仍然只能从**原语（日语）台词**里逐字复制，
   不要复制“｜字幕：”后面的中文。
2. “[字幕 Z012 · 12 秒]”是语音识别没听到的对白：要讲它时，anchor 直接写它的编号 Z012（和画面段 V### 一样），scene 写它所在的场景；
   它不能当原声 quote。
3. “[画面文字 Z…]”是画面里的文字，不是对白，不要写成谁说的话。
4. 原声 quote 的 subtitle：那句台词后面有“｜字幕：……”时，subtitle 直接用这条字幕（去掉多余标点，≤16 字；太长就取意），不要自己翻译。
5. 解说里不要写“字幕显示……”“字幕写着……”：字幕只是你的素材，直接讲字幕说的那件事本身。
""" if has_subtitles(scenes_text) else ""
        mode = ("视听拉片（essay）：叙事之外，每幕至少 2 句点评画面里字面可见/可闻的视听证据（构图、色彩、道具、声音、镜头运动、母题）。"
                if s.get("mode") == "essay" else "剧情解说（story）：叙事密度高，围绕冲突、博弈、反转推进。")
        hook_part = ""
        if is_first and has_recap:
            hook_part = """
本集开头已经有一段“前情承接”（用上一集结尾接上剧情，它就是本集的钩子），本幕**不要**再写“钩子”章节，也不要闪前。
第一句直接从本集开场讲起，一句话交代处境，然后尽快推进到第一个冲突；严格按时间顺序。"""
        elif is_first:
            hk = dossier.get("hook") or {}
            hook_part = f"""
本幕最前面先写“钩子”章节（chapter 写“钩子”）：第 1 句就是钩子，≤14 字，用全片最强的一拍：场景 {hk.get('scene')}，anchor “{hk.get('anchor')}”，参考钩子文案“{hk.get('text')}”。
钩子类型：{HOOK_STYLES.get(s['hook_style'], HOOK_STYLES['auto'])}。{('用户对开场白的要求：' + s['hook_note']) if s.get('hook_note') else ''}
钩子只有前 2 句可以用后面的场景（闪前），第 3 句用一句话把观众带回故事开头（“而这一切，要从……说起。”），之后严格按时间顺序。
**从第 3 句起，任何一句的 anchor 都不许再取自钩子所在的那个靠后的场景**（那个场景只是给钩子借用的），否则整段时间线会被带到片尾。不要写“大家好”“今天我们讲”“这部电影讲述”。前 3 句每句 ≤14 字。8 秒内要有爆点（反转、利害揭晓，或一条原声 quote）。"""
            if s["kind"] == "film" or s.get("clarity"):
                hook_part += """
定位句：紧接着的第 4 句写成讲解句（"role": "explain"，"events" 留空数组也可以），一句话交代这个故事发生的时间、地点，主角是谁、此刻处在什么处境
（≤40 字，只写台词或故事线里有依据的；anchor 取故事开头的场景）。观众听完钩子和“要从……说起”之后，先知道在讲谁、在哪，再往下看。"""
        outro_part = ""
        if is_last:
            if s["kind"] == "film" or s.get("finale"):
                closing = "本片终，感谢观赏。" if s["kind"] == "film" else "全剧终，感谢观赏。"
                outro_part = f"""
本幕最后写“终章”（每句加 "role": "outro"，chapter 写“终章”），4~6 句：落点 → 命题 → 呼应开头 → 转向观众 → 金句（≤16 字）→ 最后一句固定为“{closing}”。
结束语基调：{ENDING_STYLES.get(s['ending_style'], ENDING_STYLES['auto'])}。{('用户对结束语的要求：' + s['ending_note']) if s.get('ending_note') else ''}
终章每句同样要绑定 anchor（用片尾附近、片尾字幕之前的场景），不要放 quote，不新增剧情，不说教，不喊口号。"""
            else:
                outro_part = "\n本幕（本集）结尾落在最有悬念或最有情绪的一拍上，给下一集留钩子；不要写“全剧终”。"
                if s.get("ending_note"):
                    outro_part += f"用户对结尾的要求：{s['ending_note']}"
        # the closing is asked for in the last act only; the example of its line is shown there only too (it was in the
        # prompt of every act, and the model marked the last line of other acts "outro" as well)
        outro_example = (',\n  {{"role": "outro", "scene": "S200", "anchor": "…", "text": "…", "chapter": "终章"}}'
                         if outro_part and is_last else "")
        play_part = play_note_for(play or [])
        era_part = ""
        if eras:
            era_part = """
时间线（事件前标【过去】的是闪回或前史，标【想象】的是片中人物讲出来的故事、梦境或幻觉，没标的是现在）：
1. 解说仍然按原片的顺序往下讲，不要重排；但相邻两句讲的事件换了时间线时，换线的那一句要用半句点明，让观众分得清自己在看哪一层：
   进入过去：“那年”“当时”“要说清这件事，得回到……”；回到现在：“回到……”“时间回到眼下”；进入想象：“据他说”“在他的讲述里”“故事里”。
2. 【过去】的事用过去的口吻讲，不要和现在混在一句里；【想象】的事不要当成真的发生过。
3. 一直待在同一条时间线里时不用重复点明；每次换线最多一句，不要啰嗦。
"""
            if s["kind"] != "film":
                era_part += """4. 这是剧集的一集：【过去】的事如果是观众在前几集已经看过的，用“还记得……”点一下就行，不要把前几集演过的事重新交代一遍。
"""
        if threads:
            era_part += """
故事线（事件前标【线：X】的，是这一集里交替进行的几条故事线之一；没标的属于最近的那一条）：
1. 解说仍然按原片的顺序往下讲，不要重排；相邻两句讲的事件换了线，换线的那一句要用半句点明，让观众知道现在在谁那边：
   “另一边，X……”“与此同时，X……”“回到X这边……”；一直在同一条线上时不用重复点明；
2. 每次换线最多一句，点明时带上人物或地点的名字，不要啰嗦；不要把两条线的事混在一句里讲。
"""
        user = f"""你在写一部影片的{kind}，现在写第 {act['act']} 幕《{act.get('title', '')}》，约 {n} 句解说（其中可含 {max(2, n // 10)}~{max(3, n // 6)} 条原声 quote 候选，能用角色自己的声音的地方都尽量用 quote）。
模式：{mode}
人物：{cast}
已核实的情节点：
{events}
主题：{dossier.get('theme', '')}
{('上一幕最后几句解说：' + ' / '.join(prev_tail)) if prev_tail else ''}
{('用户的额外要求：' + s['extra']) if s.get('extra') else ''}

{COMMON_RULES}{ledger_rules}{storyline_rules}{era_part}{sub_rules}{hook_part}{outro_part}{play_part}

本幕的场景台词（只能从这里选 anchor）：
{scenes_text}

输出 JSON：{{"lines": [
  {{"scene": "S012", "anchor": "逐字复制的台词片段", "text": "解说", "chapter": "小标题"{', "events": ["E031", "E032"]' if ledger else ''}}},
  {{"type": "quote", "scene": "S015", "anchor": "完整的一句原台词", "subtitle": "中文译文", "priority": "high"}}{outro_example}
]}}"""
        data = await self.ask_json(f"你是资深的中文影视解说编剧，擅长{kind}。只输出 JSON。", user, think=THINK, light=True)
        lines = data.get("lines") if isinstance(data, dict) else data
        return [ln for ln in (lines or []) if isinstance(ln, dict) and ln.get("anchor")]

    async def repair_anchors(self, bad: list[dict[str, Any]], scenes_text: str) -> dict[int, dict[str, Any]]:
        if not bad:
            return {}
        items = "\n".join(f"{b['_i']}. 场景 {b.get('scene')} | anchor「{b.get('anchor')}」| 解说「{b.get('text') or b.get('subtitle')}」"
                          for b in bad)
        user = f"""下面这些解说句的 anchor 在原片台词里找不到（不是逐字复制的，或场景写错了）。
请为每一句重新从对应场景（或相邻场景）里**逐字复制**一段最贴合解说内容的台词（英文 ≥4 词，中文 ≥6 字），必要时把解说改得和这句台词一致。

{items}

可用的场景台词：
{scenes_text}

输出 JSON：{{"fixes": [{{"i": 编号, "scene": "S0xx", "anchor": "逐字台词", "text": "解说（可不变）"}}]}}"""
        data = await self.ask_json("你是影视解说编辑，负责把解说和原片台词对齐。只输出 JSON。", user)
        out = {}
        for f in (data.get("fixes") if isinstance(data, dict) else data) or []:
            try:
                out[int(f["i"])] = f
            except (KeyError, TypeError, ValueError):
                continue
        return out

    async def review_frames(self, batch: list[dict[str, Any]], cast: str = "") -> list[dict[str, Any]]:
        """batch: [{id, text, dialogue, image (data url of first|middle|last frames), speaker?}]
        -> [{id, verdict, issue, seen, speaker_ok?}]"""
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "你在审查影视解说的声画是否对得上。每个镜头给出：解说词、该时刻原片的台词，以及一张图——"
            "图里从左到右是这个镜头的首帧、中间帧、尾帧。\n"
            "逐个镜头判断，三帧都要看：\n"
            "1. 画面是否支撑这句解说：主体、场景、动作对得上为 ok。\n"
            "2. 尾帧是否已经切到另一场戏（地点、人物完全换了，不是同一场戏里的正反打/换景别）。切走了判 mismatch，issue=scene_jump。\n"
            "3. 黑场、片头字幕、职员表、水印/二维码挡住画面，判 mismatch，issue=blank。\n"
            "4. 标了“核对说话人：X”的镜头：看三帧里正在说话（嘴在动、正面对着对方说）的人是不是 X。"
            "speaker_ok 写 yes / no / unclear；不是 yes 就判 mismatch，issue=speaker。\n"
            "5. 解说点明的主体是什么，画面里的就得是什么：解说说的是一个人（死者、遗体、某个名字、男子、女子），"
            "三帧里清楚看到的却是动物（鳄鱼、蛇、鱼）或别的东西，或者是另一个人，判 mismatch，issue=subject，"
            "seen 里要明确写出画面里实际是什么（如“甲板上一条死鳄鱼”）。只有三帧里看得清楚才判，看不清就不要判。\n"
            "其余对不上的，issue=content。\n"
            "6. 解说讲的是一次性的动作（击中、爆炸、开枪、击毙、倒下、坠毁、牺牲）时，三帧里必须能看到这个动作本身或它的直接结果"
            "（火光、烟雾、进水、倒地的人、受伤的样子）；三帧里只有旁观者的反应特写、人物站着看或低头看别处，动作和结果都不在画面里，"
            "判 mismatch，issue=content，seen 写你看到的反应镜头。\n"
            "拿不准内容时，只要画面与台词情境一致就判 ok（规则 6 说的动作句除外：动作句看不到动作和结果就不算 ok）。\n"
            "seen 用 12~40 字写你在三帧里看到的：谁、在哪、在做什么、景别；不要抄解说和台词。\n"
            + (f"人物表（帮助认人）：{cast}\n" if cast else "") +
            '只输出 JSON：{"results": [{"id": "u_001", "verdict": "ok", "issue": "", "seen": "…", "speaker_ok": "yes"}]}')}]
        for b in batch:
            line = f"镜头 {b['id']}｜解说：{b['text']}｜台词：{b.get('dialogue') or '（无）'}"
            if b.get("speaker"):
                line += f"｜核对说话人：{b['speaker']}"
            content.append({"type": "text", "text": line})
            content.append({"type": "image_url", "image_url": {"url": b["image"]}})
        data = await self.ask_json("你是严谨的影视剪辑审片员。只输出 JSON。", content, vision=True)
        return (data.get("results") if isinstance(data, dict) else data) or []

    async def pick_footage(self, items: list[dict[str, Any]], cast: str = "") -> dict[str, dict[str, Any]]:
        """items: [{id, text, issue, candidates: [{key, image, dialogue}]}] (each image: first |
        middle | last frame of a nearby stretch of the film) -> {id: {pick: key | "none", seen}}"""
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "下面每句影视解说现在配的画面对不上。给每句提供了几段附近的候选画面（A、B、C…），"
            "每张图从左到右是那段画面的首帧、中间帧、尾帧。\n"
            "逐句选出最能支撑这句解说的一段：主体、场景、动作对得上，三帧都没有切到另一场戏，没有黑场和字幕卡。"
            "解说里写了谁在说话/做事时，画面里要能看到这个人。都不合适就选 none。\n"
            + (f"人物表：{cast}\n" if cast else "") +
            '只输出 JSON：{"picks": [{"id": "u_001", "pick": "B", "seen": "所选画面里看到的，20 字内"}]}')}]
        for it in items:
            content.append({"type": "text", "text": f"### 解说 {it['id']}：{it['text']}"
                                                    + (f"（原画面的问题：{it['issue']}）" if it.get("issue") else "")})
            for c in it["candidates"]:
                content.append({"type": "text", "text": f"候选 {c['key']}｜该处台词：{c.get('dialogue') or '（无）'}"})
                content.append({"type": "image_url", "image_url": {"url": c["image"]}})
        data = await self.ask_json("你是严谨的影视剪辑师，负责给解说配画面。只输出 JSON。", content, vision=True)
        out: dict[str, dict[str, Any]] = {}
        for p in (data.get("picks") if isinstance(data, dict) else data) or []:
            if isinstance(p, dict) and p.get("id"):
                out[str(p["id"])] = p
        return out

    async def rewrite_mismatches(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """items: [{id, text, seen, dialogue, issue}] -> {id: new text}"""
        if not items:
            return {}
        how = {
            "speaker": "画面里看不出（或不是）解说写的那个人在说话：改成不指名说话人的中性句（如“两人摊牌：……”“话说到这儿，……”），内容不变",
            "scene_jump": "画面在这句念完前就切到了下一场戏：把这句写短（不超过 {n} 字），只讲当前这场戏",
            "blank": "画面是黑场/字幕/被遮挡：只写台词里的信息，写短（不超过 {n} 字）",
            "content": "按“画面上看到的内容 + 该时刻的台词”重写，描述此刻画面正在发生的事",
            "subject": "解说把画面里的东西说成了别的（比如把死鳄鱼说成死者遗体）：只改这个主体，按“画面上看到”里写的实际是什么来改，句子的其余意思和剧情作用不变，不要往里加画面和台词里没有的事",
        }
        rows = []
        for it in items:
            n = max(10, int(len(it["text"]) * 0.7))
            rule = how.get(it.get("issue") or "content", how["content"]).format(n=n)
            rows.append(f"{it['id']} | 原解说「{it['text']}」| 问题：{rule} | 画面上看到：{it.get('seen', '')} | "
                        f"该时刻台词：{it.get('dialogue') or '（无）'}")
        user = f"""下面这些解说句和画面对不上。按每句标注的问题改写，同时尽量保留它在故事里的作用（推进剧情/铺垫/反应）。
12~28 字，口语化，不写画面和台词里没有的具体事实，不要以“他/她说”开头。
{names_lib.IDENTITY_RULE}
用讲剧情的口吻，主语是人物；不要写“此时画面中”“画面里出现”“镜头”“可以看到”这类描述图片的话。

{chr(10).join(rows)}

输出 JSON：{{"rewrites": [{{"id": "u_001", "text": "新解说"}}]}}"""
        data = await self.ask_json("你是影视解说编辑。只输出 JSON。", user)
        return {r["id"]: r["text"] for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def align_subject(self, facts: list[dict[str, str]], lines: list[dict[str, str]]) -> dict[str, str]:
        """The picture review found that one line named the wrong thing (a dead man; the picture shows a dead crocodile) and
        rewrote it. The other lines of the same event often say the same wrong thing. facts: [{before, after, seen}],
        lines: [{id, text}] -> {id: new text} for the lines that still name the wrong subject."""
        if not facts or not lines:
            return {}
        fact_rows = "\n".join(f"- 画面上实际是：{f.get('seen', '')}；这句已从「{f.get('before', '')}」改成「{f.get('after', '')}」" for f in facts)
        rows = "\n".join(f"{ln['id']} | {ln['text']}" for ln in lines)
        user = f"""同一个情节里，有一句解说把画面上的东西说错了，已经按画面核实并改过：
{fact_rows}

下面是同一个情节里的其它解说句。找出其中还在用原来那个错误说法的句子（比如还叫“死者”“遗体”，而画面里是一条死鳄鱼），
只改这个主体的说法，句子的其余意思、人名和语气不变，字数相近。没有用错的句子不要列出来；拿不准的不要改。

{rows}

只输出 JSON：{{"rewrites": [{{"id": "u_001", "text": "改后的解说词"}}]}}。没有要改的输出 {{"rewrites": []}}"""
        data = await self.ask_json("你是影视解说编辑，负责让同一情节的前后几句说的是同一件事。只输出 JSON。", user, think=THINK_OTHER)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def restyle_picture_lines(self, items: list[dict[str, Any]], cast: str = "") -> dict[str, str]:
        """Narration written for dialogue-free stretches that still reads like an image caption
        ("此时画面中出现了…"). items: [{id, text, seen, prev, next}] -> {id: new text}"""
        if not items:
            return {}
        rows = [f"{it['id']} | 原句「{it['text']}」| 这段画面里发生的事：{it.get('seen', '')} | "
                f"上一句解说：「{it.get('prev') or '（无）'}」| 下一句解说：「{it.get('next') or '（无）'}」" for it in items]
        user = f"""下面这些解说句是给没有台词的一段画面写的，但读起来像在描述图片（“此时画面中出现了……”“镜头里……”），
和前后靠台词写出来的剧情解说格格不入。请改写成同一个解说员的口吻：
- 把它当成剧情事件来讲，主语是人物，说他做了什么、发现了什么、结果怎样；
- 和上一句、下一句接得上（承接、因果、人物名保持一致），不要突然换一种说话方式；
- 12~28 字，口语化；只写“这段画面里发生的事”里有的内容，不加新的具体事实，不猜动机；
- {names_lib.IDENTITY_RULE}
- 不出现“此时/这时”开头，也不出现“画面”“镜头”“图像”“出现了”“可以看到”“只见”，也不要写“旁白道出”“字幕显示”“画面显示”“台词里提到”这类把素材来源写进解说的话（你就是解说员，直接讲这件事本身）。
{('人物表：' + cast) if cast else ''}

{chr(10).join(rows)}

输出 JSON：{{"rewrites": [{{"id": "u_001", "text": "新解说"}}]}}"""
        data = await self.ask_json("你是影视解说编辑，负责统一解说文案的口吻。只输出 JSON。", user)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def recap_lines(self, prev_scenes_text: str, current_scenes_text: str, dossier: dict[str, Any],
                          n_lines: int, s: dict[str, Any]) -> list[dict[str, Any]]:
        """前情承接 for a non-first episode: n_lines from the previous episode's ending + one
        bridge line into this episode. Lines carry "source": "prev" | "current"."""
        cast = "；".join(f"{c.get('name')}（{c.get('orig', '')}）" for c in dossier.get("characters", [])[:16]
                        if isinstance(c, dict))
        if s.get("series_cast"):   # the people of the earlier episodes too: the ending may be about someone not in this one
            cast = s["series_cast"] + "；" + cast
        user = f"""这是剧集解说的“前情承接”：本集解说的开头，用上一集结尾最揪心的一两个瞬间把观众拉回剧情，同时它就是本集的钩子。
写 {n_lines} 句取自上一集结尾的解说 + 最后 1 句转折桥句，结构：
1. 定格：第 1 句 ≤ 14 字，直接说上一集结尾最强的一拍（悬念/冲突/情绪最重的那一刻），不要“上集说到”“上回书说到”。
2. 余波（可选）：这一刻意味着什么、人物此刻的处境。
3. 桥句（最后 1 句，"source": "current"）：切入本集，如“而这一集，……”，只指向本集要发生什么类型的事，不剧透。
规则：只讲上一集结尾的 1~2 个关键事件，不复述整集；事实只能来自给出的台词、画面描述和整理好的剧情；人名统一用：{cast}。
{names_lib.IDENTITY_RULE}
每句绑定一句台词 anchor，从对应的台词里**逐字复制**（英文 ≥4 词，中文 ≥6 字；“[画面 PV…]”那几行不是台词，不能当 anchor）：前面几句用“上一集结尾”的场景（P 开头），
桥句用“本集开头”的场景（S 开头）。每句 12~28 字（第 1 句 ≤ 14 字）。
{('用户对开场白的要求：' + s['hook_note']) if s.get('hook_note') else ''}

上一集结尾的台词：
{prev_scenes_text}

本集开头的台词：
{current_scenes_text}

输出 JSON：{{"lines": [
  {{"source": "prev", "scene": "P003", "anchor": "逐字台词", "text": "解说"}},
  {{"source": "current", "scene": "S001", "anchor": "逐字台词", "text": "而这一集，……"}}
]}}"""
        data = await self.ask_json("你是资深的中文剧集解说编剧。只输出 JSON。", user)
        lines = data.get("lines") if isinstance(data, dict) else data
        return [ln for ln in (lines or []) if isinstance(ln, dict) and ln.get("anchor") and ln.get("text")]

    async def rewrite_dialogue(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """items: [{id, text, prev, next, reason}] -> {id: new text}; removes "X说" chains."""
        if not items:
            return {}
        why = {"bare_pronoun": "以“他/她 + 说/问”开头", "chain": "和上一句连着都是“谁说/谁问”",
               "ratio": "全片“谁说/谁问”的句子太多"}
        rows = "\n".join(f"{it['id']} | 上一句「{it.get('prev') or '（无）'}」| 原句「{it['text']}」| 下一句「{it.get('next') or '（无）'}」"
                         f"| 问题：{why.get(it.get('reason'), it.get('reason'))}" for it in items)
        user = f"""下面这些解说句的问题是“谁说/谁问”的写法太多，观众分不清是谁在说话。请逐句改写成“内容先行”或“动作先行”的句子，
信息不变、长度相近（12~28 字），不要再用“X说/问/答/告诉/坦白……”这类说话动词引出，也不要以“他/她”开头。
例：“卡尔森说他要去投诉。”→“卡尔森转身要走：他得回去准备一份投诉。”；“她问他为什么撒谎。”→“撒谎的理由，成了她最想知道的事。”

{rows}

输出 JSON：{{"rewrites": [{{"id": "u_001", "text": "新解说"}}]}}"""
        data = await self.ask_json("你是影视解说编辑。只输出 JSON。", user)
        return {r["id"]: r["text"] for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def fix_pronunciation(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """items: [{id, text, heard, why}] from the narration read-back. Returns rewrites only
        for lines the TTS really read wrong."""
        if not items:
            return {}
        rows = "\n".join(f"{it['id']} | 解说文字「{it['text']}」| 语音识别听到「{it['heard']}」| 提示：{','.join(it.get('why', []))}"
                         for it in items)
        user = f"""下面是解说配音的回听结果：把合成好的配音再用语音识别听一遍，和原文对比。
语音识别本身会出错（同音字、繁体字、标点、人名的不同写法），这些**不算**读错，不要改。
只有配音确实读错了才改写：数字或单位读错、外文/字母读法不对、多音字读错、漏读或多读了字。
改写成“应当怎么读”的写法：数字写成汉字读法（“72小时”→“七十二小时”），外文名写成中文译名，避开多音字（换个说法），意思不变。
**人物的名字一律不要改**（字幕上显示的名字必须和故事线一致，不能换成读音相近的字）：识别结果里人名的写法和原文不同，只是识别的问题，不算读错。

{rows}

输出 JSON：{{"fixes": [{{"id": "u_001", "misread": true, "text": "改写后的解说"}}, {{"id": "u_002", "misread": false}}]}}"""
        data = await self.ask_json("你是中文配音校对。只输出 JSON。", user)
        out = {}
        for f in (data.get("fixes") if isinstance(data, dict) else data) or []:
            if isinstance(f, dict) and f.get("id") and f.get("misread") and f.get("text"):
                out[str(f["id"])] = str(f["text"]).strip()
        return out

    async def repair_shifts(self, items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """items: [{id, text, anchor, anchor_time, picture_time, prev, dialogue (timed lines)}]
        -> {id: {"anchor", "text"} | {"drop": True}}"""
        if not items:
            return {}
        blocks = []
        for it in items:
            blocks.append(f"""### {it['id']}
原解说：「{it['text']}」
它绑定的台词：「{it['anchor']}」（原片 {it['anchor_time']}）
上一句解说：「{it.get('prev') or '（无）'}」
画面此刻已经播到原片 {it['picture_time']}，可选的台词（只能从这里逐字复制 anchor）：
{it['dialogue']}""")
        user = f"""解说的画面时间只能往前走。下面这些解说句绑定的台词，比画面此刻播到的位置早了 3 秒以上，
直接用会让解说讲的内容和画面错开。请逐句处理：
- 如果这句的内容在“可选的台词”里能找到对应：从里面**逐字复制**一段连续台词做新的 anchor（英文 ≥4 词，中文 ≥6 字），
  必要时把解说改得和这句台词一致（12~28 字，保留它在故事里的作用）。
- 如果这句讲的事已经过去了、或和上一句重复：写 "drop": true，删掉它。

{chr(10).join(blocks)}

输出 JSON：{{"fixes": [{{"id": "u_001", "anchor": "逐字台词", "text": "解说"}}, {{"id": "u_002", "drop": true}}]}}"""
        data = await self.ask_json("你是影视解说编辑，负责把解说和原片画面对齐。只输出 JSON。", user)
        out: dict[str, dict[str, Any]] = {}
        for f in (data.get("fixes") if isinstance(data, dict) else data) or []:
            if isinstance(f, dict) and f.get("id"):
                out[str(f["id"])] = f
        return out

    async def critic_plot_gaps(self, lines: list[dict[str, Any]], cast: str = "",
                              outline: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Review narration flow for missing visual plot points or causality vacuums.
        lines: [{id, text, sec, scene}] -> [{after_id, reason, time_start, time_end, clue}]."""
        if not lines or len(lines) < 4:
            return []
        rows = [f"{it['id']} | 原片约 {int(it.get('sec', 0))} 秒 | 场景 {it.get('scene', '')} | 「{it['text']}」"
                for it in lines]
        user = f"""下面是一部影视解说的已写文案（按时间顺序排列，标有原片时间）。
请从影视叙事和因果逻辑的角度，审查剧情是否遗漏了**仅靠无台词画面/短特写交代、但对前后剧情至关重要**的关键情节。

**检查重点（适用于任何影视题材：动作、悬疑、言情、古装、科幻、惊悚等）**：
1. 即时危机突兀解除 / 威胁对手凭空消失：
   前一句角色正处于被逼迫、逼问、控制、追截或生死对峙的紧迫危机中，后一句原对手或危机突然消失，角色直接脱身或被另一方接管，中间缺少关键的“破局动作”（未交代对手如何被突发意外打断、被击退、被撞倒/击中、引开或制服）。
2. 关键道具/信物凭空出现：
   后文突然拿出、使用或依赖某件决定性的物品（钥匙、信件、账本、武器、解药、录音笔），前文完全没有交代该物品是在何处发现、搜出或由谁交付的。
3. 隐秘事实/线索凭空知晓：
   角色突然掌握了此前不知晓的秘密、密码、真凶或暗中谋划，缺少前置的暗中观察、翻找线索、眼神特写或偷听等事实交代。
4. 身体/生死状态无过程剧变：
   前一句还在行动对峙，后一句某人突然倒地、受伤、昏迷或身亡，缺少直接造成该伤害的物理动作交代（击打、撞击、坠落、暗算等）。

**判断原则**：
- 如果整个故事因果链条严密完整、顺畅合理，**请直接返回空列表**，不要无中生有；
- 只有在因果严重脱节、观众会觉得“这东西哪来的/他怎么突然知道了”时才报告；
- 每部片最多指出 1~2 处最严重的断层；
- 断层的 time_start 和 time_end 必须在前后两句解说的时间附近（通常跨度 15~60 秒内）。
{('人物表：' + cast) if cast else ''}

解说文案：
{chr(10).join(rows)}

只输出 JSON：
{{"gaps": [
  {{
    "after_id": "u_015",
    "reason": "缺少男主如何发现抽屉暗格里密信的交代",
    "time_start": 420.0,
    "time_end": 450.0,
    "clue": "寻找男主翻找抽屉、打开暗格、信封或纸条特写的画面"
  }}
]}}"""
        data = await self.ask_json("你是严谨的影视叙事审片员，专门审查故事因果断层。只输出 JSON。", user)
        gaps = (data.get("gaps") if isinstance(data, dict) else data) or []
        out = []
        for g in gaps:
            if isinstance(g, dict) and g.get("after_id") and g.get("clue"):
                try:
                    t0 = float(g.get("time_start") or 0)
                    t1 = float(g.get("time_end") or 0)
                except (TypeError, ValueError):
                    continue
                if t1 > t0:
                    out.append({
                        "after_id": str(g["after_id"]),
                        "reason": str(g.get("reason", "")),
                        "time_start": t0,
                        "time_end": t1,
                        "clue": str(g["clue"])
                    })
        return out[:2]

    async def recall_visual_clue(self, gap: dict[str, Any], candidates: list[dict[str, Any]],
                                cast: str = "") -> dict[str, Any]:
        """Given a suspected plot gap and candidate shot strips, ask vision model if the clue is found.
        candidates: [{index, time, image}]
        -> {"found": bool, "shot_index": int, "seen": str, "narration": str}"""
        if not candidates:
            return {"found": False}
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            f"解说文案在前后两句之间出现了因果断层：{gap.get('reason', '')}。\n"
            f"现在怀疑在原片这个时间段（{gap.get('time_start', 0):.0f}s ~ {gap.get('time_end', 0):.0f}s）的几个短镜头画面中，"
            f"藏着没有台词的关键交代。\n"
            f"你要找的线索是：【{gap.get('clue', '')}】。\n"
            f"下面提供了几组候选画面的三帧截图条（每张图从左到右是该镜头的首帧、中间帧、尾帧）。\n"
            f"请逐一观察：是否有哪一组画面拍到了上述线索？\n"
            f"- 如果找到了：found=true，写出对应的镜头编号 shot_index，用 15~35 字写出你在画面中看到的关键事实（seen），"
            f"并写一句 12~28 字的剧情解说词（narration），主语是人物，当成剧情事件陈述，不要写'画面中出现'；\n"
            f"- 如果都没拍到或画面无关：found=false。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + '只输出 JSON：{"found": true, "shot_index": 1, "seen": "看到的内容", "narration": "解说词"} 或 {"found": false}'
        )}]
        for c in candidates:
            content.append({"type": "text", "text": f"候选镜头 {c['index']}（原片约 {c['time']:.1f} 秒）："})
            content.append({"type": "image_url", "image_url": {"url": c["image"]}})
        data = await self.ask_json("你是敏锐的影视细节审查员，负责寻找被忽略的关键画面。只输出 JSON。", content, vision=True)
        if isinstance(data, dict) and data.get("found"):
            return {
                "found": True,
                "shot_index": int(data.get("shot_index", 1)),
                "seen": str(data.get("seen", "")).strip(),
                "narration": str(data.get("narration", "")).strip()
            }
        return {"found": False}

    async def extract_events(self, scenes_text: str, before: list[str], cast: str = "",
                             first: bool = False, storyline: str = "") -> list[dict[str, Any]]:
        """The events of one stretch of the film, in order (the story ledger). before: the last events of the
        stretch before (so that the first events here are judged against them).
        -> [{t, scene, text, importance (1-3), gap}]"""
        context = ("前一段最后发生的事（只用来判断接得上接不上，不要重复写）：\n" + "\n".join(before) + "\n") if before else ""
        user = f"""下面是一部影片（剧集）的一段，按场景整理：每行“时间 台词”；“[画面 V012 · 8 秒]”开头的行是没有台词的画面里发生的事
（审片员看图写的），★ 表示推动剧情。
{context}
任务：按时间顺序把这一段发生的剧情写成**事件链**。每个事件：
- t：这个事件开始的那一行的时间（照抄行首的 mm:ss）；
- scene：它所在的场景编号；
- text：15~50 字，主语是人物，写谁做了什么、说了什么要紧的话、结果怎样；具体，不要“发生冲突”这类空话；
- importance：3 = 主线关键（转折、真相揭晓、生死、冲突升级、关键选择、突然发生的意外）；2 = 推进剧情；1 = 铺垫和细节；
- gap：如果这个事件和上一个事件之间因果上有跳跃——人物突然出现或不见了、局面突然变了、物件凭空出现、有人受伤或死亡却没交代原因——
  用一句话写缺了什么；接得上就写空字符串 ""。

规则：
1. 台词和画面事件都要写，不要只写台词。画面事件里的突发意外（撞击、枪响、闯入、倒下、爆炸）各自单独成为一个事件，importance 3。
2. 只写台词或画面里有证据的事，不推测，不把后面场景才揭晓的内容提前写。台词里提到有人死了、伤了、走了，而画面事件里没有交代原因时，
   只写“有人说……”，不要编造致死方式、凶手或过程，并在 gap 里写明缺了什么。
3. 平均每 20~40 秒一个事件；一轮连续的对话合成一个事件，写清谈了什么、谁占了上风、结果。
4. 每个事件只写一件事；紧接着的两件事（例如“车冲来”和“人倒下”）也分开写。
{('人物表（人名只用这里的写法；转写里的别的写法是同一个人）：' + cast) if cast else ''}
{(chr(10) + storyline + '上面是整部片的故事线，只用来统一人名、弄清这一段是谁在讲什么时候的事；事件只写下面这一段里发生的事。' + chr(10)) if storyline else ''}
{scenes_text}{(chr(10) + sub_note(scenes_text)) if has_subtitles(scenes_text) else ''}

输出 JSON：{{"events": [{{"t": "34:23", "scene": "S030", "text": "…", "importance": 3, "gap": ""}}]}}"""
        data = await self.ask_json("你是严谨的影视剧情分析师，把剧情拆成时间顺序、因果清楚的事件链。只输出 JSON。", user,
                                   think=THINK_EVENTS)
        out = []
        for g in (data.get("events") if isinstance(data, dict) else data) or []:
            if not isinstance(g, dict) or not str(g.get("text") or "").strip():
                continue
            try:
                imp = max(1, min(3, int(g.get("importance") or 2)))
            except (TypeError, ValueError):
                imp = 2
            out.append({"t": g.get("t"), "scene": str(g.get("scene") or ""), "text": " ".join(str(g["text"]).split()),
                        "importance": imp, "gap": " ".join(str(g.get("gap") or "").split())})
        return out

    async def bridge_gap(self, prev_text: str, next_text: str, reason: str,
                         strips: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Two neighbouring events do not seem to follow from each other. Looks at the footage between them (strips:
        [{start, end, times, image}], several frames per shot) -> [{t, text}] for what really happened in between."""
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            f"剧情里相邻的两个事件好像缺了一环：\n前一个事件：{prev_text}\n后一个事件：{next_text}\n缺的是：{reason or '中间发生了什么没有交代'}\n"
            "下面是这两个事件之间的原片画面。每张图从左到右是按时间先后抽的帧（短镜头抽了两帧），每张图的文字写了每一帧的时间（秒）。"
            "请逐帧对比相邻两帧：谁出现了、谁不见了、车辆或人物是不是突然冲进画面、有没有人倒下或被击中、物件有没有换手，"
            "找出中间真正发生了什么。\n"
            "- 找到了：found=true，events 里按先后写出缺的事件，每个 {\"t\": 它发生的时间（秒，用图下标的时间），"
            "\"text\": 15~50 字，主语是人物，写谁对谁做了什么、结果怎样}；\n"
            "- 画面里没有拍到、或者看不出：found=false。不要编造画面里没有的过程，只写能确定的事实和结果"
            "（人站在车冲过的位置、车过之后他不见了，就是被撞倒了；只是看不清就写“在原地消失，一辆车冲过”）。\n"
            '只输出 JSON：{"found": true, "events": [{"t": 2093.8, "text": "…"}]} 或 {"found": false}')}]
        for k, st in enumerate(strips, 1):
            marks = "、".join(f"{t:.1f}" for t in st["times"])
            content.append({"type": "text", "text": f"第 {k} 组（{st['start']:.1f}~{st['end']:.1f} 秒），各帧时间：{marks} 秒"})
            content.append({"type": "image_url", "image_url": {"url": st["image"]}})
        data = await self.ask_json("你是敏锐的影视审片员，负责补上剧情里缺失的一环。只输出 JSON。", content, vision=True,
                                   think=THINK_OTHER)
        if not (isinstance(data, dict) and data.get("found")):
            return []
        return [{"t": e.get("t"), "text": " ".join(str(e.get("text") or "").split())}
                for e in (data.get("events") or []) if isinstance(e, dict) and str(e.get("text") or "").strip()][:4]

    async def read_sequence(self, windows: list[dict[str, Any]], sheets: list[dict[str, Any]], before: str,
                            earlier: str, cast: str = "", props: str = "") -> dict[str, Any]:
        """A whole wordless sequence at once (a fight, a chase, a closing montage), frame by frame, after its windows
        were each described on their own. The windows only see a few seconds: who dies in a fight is known from the
        outcome (the man lies still on top of her, later she treats him as a dead body), which no single window shows.
        windows: [{id, start, end, text}], sheets: [{start, end, image}] (one frame per second, in time order)
        -> {"synopsis": str, "windows": [{id, text, important, sudden}]}"""
        rows = "\n".join(f"{w['id']}（{w['start']:.0f}~{w['end']:.0f} 秒）：{w['text']}" for w in windows)
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "下面是一部影片里一整段**没有台词**的戏（动作戏、追逐或结尾蒙太奇）。它已经被切成几个小窗口分别描述过，"
            "但每个窗口只看到几秒钟，看不出前因后果。现在请你把整段连起来看，逐帧对比，把剧情理顺。\n"
            + (f"这段之前的台词和处境：\n{before}\n" if before else "")
            + (f"这段之前一段的经过：{earlier}\n" if earlier else "")
            + (f"此前已经出现过的随身物件和武器（手里摸到、握着的东西，先想想是不是它们，不要凭空写成石块之类）：\n{props}\n"
               if props else "")
            + "要点：\n"
            "1. 先按时间找出这段里每个人（用外貌称呼，前后一致）、他们的位置和状态变化（站着、被按倒、昏迷、一动不动、被拖动、在火里）。\n"
            "2. 由结果推原因：搏斗之后某人一动不动、被当作尸体处理（被拖走、被放进车里、被烧），说明他在搏斗中被对方杀死或重创；"
            "两个人扭打，后来一方压在另一方身上不动，要看清是谁赢了（后来谁站起来、谁在处理谁）。"
            "画面很暗时，用前后帧的位置和状态变化来判断，不要只看单帧。\n"
            "3. 区分“画面直接拍到的”和“由结果推断的”：推断的写进 synopsis 时标上[推断]，并写出依据（哪几秒的哪个变化）；"
            "实在没有依据的不要写。\n"
            "4. 夹在里面、光线和地点明显不同的短镜头多半是闪回或幻觉（回忆、昏迷中的梦），标成“闪回”，不要当成现在发生的事。\n"
            "5. 不要下没有依据的关系和意图结论，称呼沿用前文。\n"
            "输出 synopsis：按先后写这一整段的经过，80~250 字，主语是人物，写清谁对谁做了什么、结果如何、每个人最后的状态；"
            "再把每个窗口按这个理解重写 text（20~90 字，只写这个窗口的时间范围内发生的事，称呼和 synopsis 一致，闪回标“闪回：”），"
            "important 和 sudden 的含义不变（推动剧情 / 一闪而过的突发事件）。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + "现有的窗口描述（可能有错，以你看到的画面为准）：\n" + rows + "\n"
            '只输出 JSON：{"synopsis": "…", "windows": [{"id": "V010", "text": "…", "important": true, "sudden": false}]}')}]
        for k, sh in enumerate(sheets, 1):
            content.append({"type": "text", "text": (f"第 {k} 张：{sh['start']:.0f}~{sh['end']:.0f} 秒，每格 1 秒，"
                                                     "从左到右、从上到下按时间排列")})
            content.append({"type": "image_url", "image_url": {"url": sh["image"]}})
        data = await self.ask_json("你是细心的影视审片员，把一整段无台词的戏连起来看懂。只输出 JSON。", content, vision=True)
        if not isinstance(data, dict):
            return {"synopsis": "", "windows": []}
        return {"synopsis": " ".join(str(data.get("synopsis") or "").split()),
                "windows": [w for w in (data.get("windows") or []) if isinstance(w, dict) and w.get("id")]}

    # --- the video model (commentary/video.py decides when it is used) ----------------------------------------------
    async def ask_video_json(self, system: str, text: str, clip_url: str, temperature: float = 0.3) -> Any:
        """One question about one video clip, answered by the video model. Raises LlmError when the answer shows that the
        gateway did not pass the video on."""
        usage: dict[str, Any] = {}
        content = [{"type": "text", "text": text}, {"type": "video_url", "video_url": {"url": clip_url}}]
        data = await self.ask_json(system, content, model=self.video_model, stream=False, usage=usage,
                                   temperature=temperature)
        seen = usage.get("prompt_tokens")
        if seen is not None and int(seen) < MIN_VIDEO_PROMPT_TOKENS:
            raise LlmError(f"接口没有接收视频（提示词只有 {seen} 个 token）")
        return data

    async def verify_mutation_video(self, it: dict[str, Any], clip_url: str, cast: str = "") -> dict[str, str]:
        """verify_state_mutations() for one line, against the clip around the claimed action (the film's clock in the
        corner). it: {id, text, claimed_action} -> {} when the line agrees with the picture,
        {"actual", "rewrite"} when it does not."""
        text = (
            f"解说词断言了重大动作/死伤情节：「{it['text']}」\n"
            f"其中声称的致伤/致死/受击动作为：【{it.get('claimed_action', '')}】。\n"
            "但这可能是没看清画面的主观臆测（例如把车撞脑补成开枪、把意外脑补成暗算）。下面是该动作发生时刻前后的原片连续视频。\n"
            "请严谨核验画面真相：\n"
            "1. 视频中人物究竟发生了什么动作/受击？真正的原因是什么？（被车辆撞飞、被开枪击中、被钝器/利刃袭击、自己动手、还是其他？）\n"
            f"2. 解说词声称的【{it.get('claimed_action', '')}】是否与视频中的真实动作一致？\n"
            "- 一致：match=true；\n"
            "- 视频里根本看不出这件事、或者这段视频不是在讲这件事：match=true（不确定时不要改）；\n"
            "- 明确冲突（声称的动作与视频里看到的事实矛盾）：match=false，用 15~35 字写出视频里的真相（actual），"
            "并把原句改写为符合真相的解说词（rewrite），12~28 字，保留叙事张力，主语是人物，不出现“画面中”。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + '全部用中文。只输出 JSON：{"match": true} 或 {"match": false, "actual": "视频里真实发生的事", "rewrite": "符合真相的新解说"}')
        data = await self.ask_video_json("你是严谨的影视动作细节质检员，核实致死/击打动作真实性。只输出 JSON，文字用中文。", text, clip_url)
        if isinstance(data, dict) and data.get("match") is False and data.get("rewrite"):
            rewrite = " ".join(str(data["rewrite"]).split())
            if len(rewrite) >= 6:
                return {"actual": str(data.get("actual", "")).strip(), "rewrite": rewrite}
        return {}

    async def read_sequence_video(self, windows: list[dict[str, Any]], clip_url: str, before: str, earlier: str,
                                  cast: str = "", props: str = "") -> dict[str, Any]:
        """read_sequence() for the video model: the whole wordless sequence as one continuous clip with the film's clock
        burned into the corner. windows: [{id, start, end, text}] (the clock times are the film's own)
        -> {"synopsis": str, "windows": [{id, text, important, sudden}]}"""
        from .video import clock

        rows = "\n".join(f"{w['id']}（{clock(w['start'])}~{clock(w['end'])}）：{w['text']}" for w in windows)
        text = (
            "下面是一部影片里一整段**没有台词**的戏（动作戏、追逐或结尾蒙太奇），是一段连续的视频，左上角的时钟是原片的时间（时:分:秒）。"
            "它已经被切成几个小窗口分别描述过，但每个窗口只看到几秒钟，看不出前因后果。现在请你把整段连起来看，把剧情理顺。\n"
            + (f"这段之前的台词和处境：\n{before}\n" if before else "")
            + (f"这段之前一段的经过：{earlier}\n" if earlier else "")
            + (f"此前已经出现过的随身物件和武器（手里摸到、握着的东西，先想想是不是它们，不要凭空写成石块之类）：\n{props}\n"
               if props else "")
            + "要点：\n"
            "1. 先按时间找出这段里每个人（用外貌称呼，前后一致）、他们的位置和状态变化（站着、被按倒、昏迷、一动不动、被拖动、挣扎、在火里）。"
            "一闪而过的动作（踢蹬、抓挠、伸手、转头）和小物件也要看。\n"
            "2. 由结果推原因：搏斗之后某人一动不动、被当作尸体处理，说明他在搏斗中被对方杀死或重创；"
            "两个人扭打，后来一方压在另一方身上不动，要看清是谁赢了。\n"
            "3. 区分“画面直接拍到的”和“由结果推断的”：推断的写进 synopsis 时标上[推断]，并写出依据；实在没有依据的不要写。\n"
            "4. 夹在里面、光线和地点明显不同的短镜头多半是闪回或幻觉，标成“闪回”，不要当成现在发生的事。"
            "影片常把同一件事的不同瞬间交叉剪辑，先后顺序要看清楚，不要想当然。\n"
            "5. 不要下没有依据的关系和意图结论，称呼沿用前文。\n"
            "6. 每个窗口对应的时间范围就是下面括号里的时钟范围，请按画面左上角的时钟，只写这个范围内发生的事。\n"
            "全部用中文输出。synopsis：按先后写这一整段的经过，80~250 字，主语是人物，写清谁对谁做了什么、结果如何、每个人最后的状态；"
            "再把每个窗口按这个理解重写 text（20~90 字，称呼和 synopsis 一致，闪回标“闪回：”），"
            "important（这个窗口交代了推动剧情的事）和 sudden（有一闪而过的突发事件）的含义不变。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + "现有的窗口描述（是看截图写的，可能有错，以你看到的视频为准）：\n" + rows + "\n"
            '只输出 JSON：{"synopsis": "…", "windows": [{"id": "V010", "text": "…", "important": true, "sudden": false}]}')
        data = await self.ask_video_json("你是细心的影视审片员，把一整段无台词的戏连起来看懂。只输出 JSON，文字用中文。", text, clip_url)
        if not isinstance(data, dict):
            return {"synopsis": "", "windows": []}
        return {"synopsis": " ".join(str(data.get("synopsis") or "").split()),
                "windows": [w for w in (data.get("windows") or []) if isinstance(w, dict) and w.get("id")]}

    async def look_video(self, clip_url: str, start: float, end: float, before: str = "", cast: str = "") -> str:
        """What happens in one wordless stretch (a clip with the film's clock in the corner), written for a narrator who
        cannot see it. Returns "" when nothing usable came back."""
        from .video import clock

        text = (
            f"这是一部影片里一段没有台词的视频，左上角的时钟是原片的时间。请只描述时钟在 {clock(start)}~{clock(end)} 之间发生的事"
            "（前后多出的一两秒是为了看清开头和结尾，不用写）。\n"
            + (f"这段之前的处境：\n{before}\n" if before else "")
            + "按先后顺序写：谁（用外貌称呼，认得出就用人物表里的名字）做了什么，结果如何。一闪而过的动作和手里的小物件也要写；"
            "有人倒下、被撞、被击中、闯入、消失，要写清是怎么发生的；看不清的地方写“看不清”，不要编造，也不要推测人物之间的关系和动机。"
            "全部用中文，20~100 字，像在给没看过片的人讲剧情，不要用“画面中”“镜头”“可以看到”这类口吻。\n"
            + (f"人物表：{cast}\n" if cast else "")
            + '只输出 JSON：{"text": "…"}')
        data = await self.ask_video_json("你是细心的影视审片员，替看不到画面的编剧描述画面。只输出 JSON，文字用中文。", text, clip_url)
        return " ".join(str(data.get("text") or "").split()) if isinstance(data, dict) else ""

    async def merge_visual_views(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """Two descriptions of the same wordless stretch: A written from a few still frames, B from the continuous video.
        items: [{id, a, b}] -> {id: merged text}. Text only."""
        if not items:
            return {}
        rows = "\n".join(f"{it['id']} | 甲（看截图）：{it['a']} | 乙（看连续视频）：{it['b']}" for it in items)
        user = f"""下面每一段没有台词的画面有两份描述：甲是对着几张截图写的，乙是对着连续视频写的。请合并成一份准确的描述（20~100 字）：
- 两份都写到的事，照写；
- 乙里写到、甲没有写的**明确的**动作、物件、突发事件（连续视频更容易看到一闪而过的东西，如悬空晃动的脚、掉在地上的手机），补进去；
  但对人物关系、动机、伤势的推测（“受伤”“被打”“朋友”“报复”）没有甲印证就不要写；
- 甲的说法是明确的，而乙写的是“看不清是……还是……”：照甲写，**不要**把甲的明确说法改成“看不清”，也不要把乙的“看不清”写进结果；
- 两份对同一件事的明确说法互相矛盾时，照甲写，不要写乙的说法；
- 称呼沿用甲（它沿用了前文的称呼）；主语是人物，不写“画面中”“镜头”“可以看到”。

{rows}

输出 JSON：{{"items": [{{"id": "V010", "text": "合并后的描述"}}]}}"""
        data = await self.ask_json("你是严谨的影视审片编辑，负责合并两份画面描述。只输出 JSON。", user)
        out: dict[str, str] = {}
        for r in ((data.get("items") if isinstance(data, dict) else data) or []):
            if isinstance(r, dict) and r.get("id") and str(r.get("text") or "").strip():
                out[str(r["id"])] = " ".join(str(r["text"]).split())
        return out

    async def bridge_gap_video(self, prev_text: str, next_text: str, reason: str, clip_url: str,
                               start: float, end: float) -> list[dict[str, Any]]:
        """bridge_gap() for the video model: the clip between two events of the chain (the film's clock in the corner)
        -> [{t (seconds, from the clock), text}]"""
        from .video import clock

        text = (
            f"剧情里相邻的两个事件好像缺了一环：\n前一个事件：{prev_text}\n后一个事件：{next_text}\n缺的是：{reason or '中间发生了什么没有交代'}\n"
            f"下面是这两个事件之间的原片视频，左上角的时钟是原片的时间（{clock(start)}~{clock(end)}）。"
            "请连续观看，找出中间真正发生了什么：谁出现了、谁不见了、车辆或人物是不是突然冲进画面、有没有人倒下或被击中、物件有没有换手。\n"
            "- 找到了：found=true，events 里只写**真正补上这个缺口**的最多 2 个事件（不要把这一段里发生的所有事都列出来，也不要重复写前后两个事件已经写了的事），每个 {\"clock\": 它发生时钟上的时间（时:分:秒）, "
            "\"text\": 15~50 字，主语是人物，写谁对谁做了什么、结果怎样}；\n"
            "- 视频里没有拍到、或者看不出：found=false。不要编造视频里没有的过程，只写能确定的事实和结果。\n"
            "全部用中文。只输出 JSON：{\"found\": true, \"events\": [{\"clock\": \"00:34:23\", \"text\": \"…\"}]} 或 {\"found\": false}")
        data = await self.ask_video_json("你是敏锐的影视审片员，负责补上剧情里缺失的一环。只输出 JSON，文字用中文。", text, clip_url)
        if not (isinstance(data, dict) and data.get("found")):
            return []
        found = [{"t": e.get("clock"), "text": " ".join(str(e.get("text") or "").split())}
                 for e in (data.get("events") or []) if isinstance(e, dict) and str(e.get("text") or "").strip()]
        return found[:2]  # a few more than the stills ever gave would all become must-tell events

    async def label_tail_frames(self, image: str, times: list[float]) -> list[str]:
        """Frames from the end of a film / episode, left to right -> one label each:
        story (plot footage), credits (end credits, studio logos, titles on black), black, preview (next-episode
        preview or a recap of the episode)."""
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            f"下面这张图是一部影片（剧集）最后一段里按时间先后抽的 {len(times)} 帧，从左到右。给每一帧一个标签：\n"
            "- story：剧情画面——有演员、场景、物件的正片画面，包括昏暗的夜景、剪影、只有彩色灯光或火光的画面，"
            "也包括底部带歌词或字幕的剧情画面；\n"
            "- credits：片尾字幕——黑色或纯色背景上的滚动文字（职员名单、演员表、公司名称、标志）；"
            "也包括叠在剪辑片段 / 黑白或偏色的蒙太奇 / 重放的正片镜头上的职员名单字卡（画面里有“导演、编剧、制片、摄影、剪辑、配乐、演员名”"
            "这类职位加人名的字卡，不管底下是什么画面，都是 credits）；\n"
            "- black：整帧几乎全黑或纯色，没有任何画面内容；\n"
            "- preview：下集预告或本集回顾的剪辑片段（画面快速闪切，通常伴有“下集预告”之类的字样）。\n"
            "判断要点：有真实拍摄的场景和人物、而且没有职员名单字卡的（哪怕很暗），是 story；画面上有职员名单字卡的，一律是 credits。\n"
            '只输出 JSON：{"labels": ["story", "story", "credits"]}，数量必须是 ' + str(len(times)) + "。")},
            {"type": "image_url", "image_url": {"url": image}}]
        data = await self.ask_json("你是严谨的影视后期审片员。只输出 JSON。", content, vision=True)
        labels = (data.get("labels") if isinstance(data, dict) else data) or []
        return [str(x).strip().lower() for x in labels if isinstance(x, (str, int))][:len(times)]

    async def pick_closing_footage(self, lines: list[dict[str, str]], moments: list[dict[str, Any]]) -> dict[str, str]:
        """The closing lines (summing the film up) play over highlights of the film itself. lines: [{id, text}], moments:
        [{key, t, text}] -> {line id: moment key}."""
        system = "你是资深的影视剪辑师，负责给解说结尾的总结升华配画面。只输出 JSON。"
        rows = "\n".join(f"{m['key']} [{hms(m['t'])}] {m.get('text') or '（无描述）'}" for m in moments)
        said = "\n".join(f"{ln['id']} | {ln['text']}" for ln in lines)
        user = f"""影片已经讲完了，下面是结尾的总结升华解说。结尾时正片画面已经放完（后面是片尾字幕），所以这几句要配影片里**之前出现过的高光画面**。
请给每一句选一个最贴合这句话的时刻：这句话说到谁、说到什么经历、什么情绪，就选哪个时刻。

要求：
1. 每一句选不同的时刻，彼此相隔至少半分钟；
2. 画面整体由早到晚，像回顾一遍全片，但一句话说到的内容更贴哪个时刻就选哪个，不要硬凑顺序；
3. 最后一句（谢幕语）选一个温暖、安静或有余味的时刻；
4. 只能从下面的时刻里选，写它的编号。

高光时刻（编号 [时间] 内容）：
{rows}

结尾解说（编号 | 句子）：
{said}

输出 JSON：{{"picks": [{{"id": "u_310", "moment": "M05"}}]}}"""
        data = await self.ask_json(system, user, max_tokens=3000, temperature=0.3)
        picks = data.get("picks") if isinstance(data, dict) else data
        return {str(p["id"]): str(p["moment"]) for p in (picks or [])
                if isinstance(p, dict) and p.get("id") and p.get("moment")}

    async def write_missing_lines(self, items: list[dict[str, Any]], cast: str = "") -> dict[str, str]:
        """One narration line for each must-tell event the written narration left out.
        items: [{id, event, time, prev, next}] -> {id: line}."""
        if not items:
            return {}
        rows = [f"{it['id']} | 原片 {it['time']} 发生的事：{it['event']} | 上一句解说：「{it.get('prev') or '（无）'}」 | "
                f"下一句解说：「{it.get('next') or '（无）'}」" for it in items]
        user = f"""下面这些重要情节在现有解说里没有被讲到，前后两句因此接不上（上一句还在僵持，下一句局面已经变了）。
请给每个情节补一句解说，放在上一句之后、下一句之前：
- 交代这件事：谁对谁做了什么、结果如何，让上一句和下一句接得上；
- 只写“发生的事”里有的内容，不加新的具体事实，不猜动机；
- 12~28 字，口语化，主语是人物，人物名和前后句保持一致；不写“画面”“镜头”“此时”“出现了”“可以看到”。
- {names_lib.IDENTITY_RULE}
- 事情前面标着【规则】【身份】【叙事层次】【真相】【结局】【动机】的，是观众必须明白的背景：把它讲成一句让没看过片的人听得懂的话
  （规则怎么起作用、某人是谁、这段讲述是谁说的、真相的依据），可以不以人物为主语，最多 40 字。
  这些方括号标签只是给你看的分类，补写的句子里不能出现“【结局】”“【真相】”这类标签或“结局：”“真相：”这样的总结口吻，要像解说员在讲故事。
{('人物表：' + cast) if cast else ''}

{chr(10).join(rows)}

输出 JSON：{{"lines": [{{"id": "E012", "text": "补写的解说"}}]}}"""
        data = await self.ask_json("你是中文影视解说编辑，负责补上被漏掉的关键剧情。只输出 JSON。", user)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("lines") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def write_sudden_lines(self, items: list[dict[str, Any]], cast: str = "") -> dict[str, str]:
        """One narration line for each sudden on-screen event (a collision, a shot, someone bursting in) that the
        written narration left out. items: [{id, event, prev, next}] -> {id: line}."""
        if not items:
            return {}
        rows = [f"{it['id']} | 画面里突然发生的事：{it['event']} | 上一句解说：「{it.get('prev') or '（无）'}」 | "
                f"下一句解说：「{it.get('next') or '（无）'}」" for it in items]
        user = f"""下面这些突发事件发生在没有台词的画面里，现有解说漏掉了它们，前后两句剧情因此对不上（上一句还在僵持，下一句局面已经变了）。
请给每个事件补一句解说，放在上一句之后、下一句之前：
- 交代这件突然发生的事：谁对谁做了什么、结果如何（被撞倒、被击中、闯入、爆炸……），让上一句和下一句接得上；
- 只写“突然发生的事”里有的内容，不加新的具体事实，不猜动机；画面里没拍到的过程不编，只写能确定的结果；
- 12~28 字，口语化，主语是人物，人物名和前后句保持一致；不写“画面”“镜头”“此时”“出现了”“可以看到”。
- {names_lib.IDENTITY_RULE}
{('人物表：' + cast) if cast else ''}

{chr(10).join(rows)}

输出 JSON：{{"lines": [{{"id": "V012", "text": "补写的解说"}}]}}"""
        data = await self.ask_json("你是中文影视解说编辑，负责补上被漏掉的关键剧情。只输出 JSON。", user)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("lines") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def judge_repeats(self, items: list[dict[str, str]]) -> dict[str, bool]:
        """Is the second line of each pair only the first one said again? items: [{id, first, second}] -> {id: True when yes}.
        A line that starts with 原声： is the film's own voice (a quote, in the Chinese subtitle), the others are narration."""
        if not items:
            return {}
        rows = "\n".join(f"{it['id']} | 前：{it['first']} | 后：{it['second']}" for it in items)
        user = f"""下面每一组是影视解说里前后靠得很近的两句（“前”先播，“后”紧跟着播）。观众会把它们连着听下来。
请判断“后”是不是只把“前”已经说过的事换个说法再讲了一遍，让观众把同一个信息听了两遍：
- same=true：“后”讲的还是“前”的那件事，没有新的动作、结果、原因或细节：换词复述；解说把原声的台词翻译 / 转述了一遍
  （原声就是片里人物自己说的那句话，解说不该先替他说一遍，也不该在他说完后再说一遍）；同一个事件被讲了两次；
- same=false：“后”补了新的信息（新的动作、后果、原因、时间往前推进了），或者两句讲的是不同的事，或者“后”是接着“前”往下讲的下一步；
  解说先提半句、原声给出完整说法的设问式铺垫，不算重复；两句里有同样的人名、地名、道具，不等于重复；
- 拿不准就判 false。

{rows}

输出 JSON：{{"pairs": [{{"id": "p1", "same": true}}]}}"""
        data = await self.ask_json("你是严谨的中文影视解说编辑，负责找出解说里把同一件事讲了两遍的地方。只输出 JSON。", user,
                                   max_tokens=3000, temperature=0.1)
        out: dict[str, bool] = {}
        for r in (data.get("pairs") if isinstance(data, dict) else data) or []:
            if isinstance(r, dict) and r.get("id") is not None:
                out[str(r["id"])] = r.get("same") is True or str(r.get("same")).lower() == "true"
        return out

    async def polish_narration_flow(self, items: list[dict[str, Any]], cast: str = "") -> dict[str, str]:
        """Polish narration for natural pronoun references (co-reference chain) and smoother transitions.
        items: [{id, text, scene, act}] -> {id: new text}."""
        if not items or len(items) < 2:
            return {}
        rows = [f"{it['id']} | 「{it['text']}」" for it in items]
        user = f"""下面是一部影视解说的全部旁白解说词（按时间先后顺序排列）。
请作为资深中文影视解说主编，对这篇解说做一次全局语流润色，重点解决两个问题：

1. **指称生硬与人名死板重复**：
   - 相邻几句解说或在同一个情节段落中，如果主语是同一个人，上一句已经说了名字（如“林夏”），下一句紧接着讲该角色的连续动作时，
     **优先承前省略主语**（例如：“推开侧门，地上赫然是一道拖拽血痕”），或换用人称代词“她/他”；
     **严禁连续两句甚至多句死板重复角色全名**（写成“林夏推开门，林夏看到血迹，林夏脸色发白”这种机器腔）；
   - **适时恢复全名**：只有在换了场景、出现其他角色混淆、或隔了 3 句以上未提及该角色时，才重新呼唤角色名字，确保指称不产生歧义；
   - **代词多样性**：不要出现连续多句死板的“他……他……他……”，通过伴随动作（“见状……”、“愣神片刻……”、“顺势……”）让语调自然流转。

2. **句间衔接与语感推进**：
   - 去掉流水账式的“随后/接着/然后”；
   - 强化因果承接与电影解说的张力，让前一句和后一句听起来是同一个解说员在讲一个跌宕起伏的故事。

**硬性红线**：
- 每句字数严格保持在 12~28 个汉字；
- 绝不篡改原句的核心剧情事实，绝不改变事件先后顺序；
- 只返回确实需要改写的句子 ID 和修改后的新文本；不需要改动的句子不用返回。
{('人物表：' + cast) if cast else ''}

解说文案列表：
{chr(10).join(rows)}

只输出 JSON：{{"rewrites": [{{"id": "u_002", "text": "改写后的解说词"}}]}}"""
        data = await self.ask_json("你是中文影视解说资深主编，专门把解说改得流畅自然。只输出 JSON。", user, think=THINK_OTHER)
        return {str(r["id"]): " ".join(str(r["text"]).split())
                for r in ((data.get("rewrites") if isinstance(data, dict) else data) or [])
                if isinstance(r, dict) and r.get("id") and r.get("text")}

    async def verify_state_mutations(self, lines: list[dict[str, Any]],
                                     candidates_by_line: dict[str, list[dict[str, Any]]],
                                     cast: str = "") -> dict[str, dict[str, str]]:
        """Verify lines that claim fatal/violent state mutations against continuous shot frames
        to prevent hallucinated causes of death/harm.
        lines: [{id, text, claimed_action}]
        candidates_by_line: {line_id: [{index, time, image}]}
        -> {line_id: {"actual": str, "rewrite": str}}"""
        if not lines or not candidates_by_line:
            return {}
        results: dict[str, dict[str, str]] = {}
        for it in lines:
            lid = it["id"]
            cands = candidates_by_line.get(lid)
            if not cands:
                continue
            content: list[dict[str, Any]] = [{"type": "text", "text": (
                f"解说词断言了重大动作/死伤情节：「{it['text']}」\n"
                f"其中声称的致伤/致死/受击动作为：【{it.get('claimed_action', '')}】。\n"
                f"但这可能是大模型未看清画面的主观臆测（例如把车撞脑补成开枪、把意外脑补成暗算）。\n"
                f"下面是该动作发生时刻前后的原片连续画面截图条。\n"
                f"请严谨核验画面真相：\n"
                f"1. 画面中人物究竟发生了什么动作/受击？真正的原因是什么？（是被车辆撞击撞飞、被开枪击中、被钝器/利刃袭击、还是其他？）\n"
                f"2. 解说词声称的【{it.get('claimed_action', '')}】是否与画面中的真实动作一致？\n"
                f"- 如果一致：match=true；\n"
                f"- 如果不一致（声称动作与画面事实冲突）：match=false，用 15~35 字写出画面真相（actual），"
                f"并把原句改写为符合画面真相的准确解说词（rewrite），12~28 字，保留叙事张力，主语是人物，不出现'画面中'。\n"
                + (f"人物表：{cast}\n" if cast else "")
                + '只输出 JSON：{"match": true} 或 {"match": false, "actual": "画面里真实发生的事", "rewrite": "符合画面真相的新解说"}'
            )}]
            for c in cands:
                content.append({"type": "text", "text": f"动作镜头 {c['index']}（原片约 {c['time']:.1f} 秒）："})
                content.append({"type": "image_url", "image_url": {"url": c["image"]}})
            try:
                data = await self.ask_json("你是严谨的影视动作细节质检员，核实致死/击打动作真实性。只输出 JSON。", content, vision=True,
                                   think=THINK_OTHER)
            except Exception:
                continue
            if isinstance(data, dict) and data.get("match") is False and data.get("rewrite"):
                text = " ".join(str(data["rewrite"]).split())
                if len(text) >= 6:
                    results[lid] = {
                        "actual": str(data.get("actual", "")).strip(),
                        "rewrite": text
                    }
        return results
