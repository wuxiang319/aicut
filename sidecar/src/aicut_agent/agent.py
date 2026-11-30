"""Chat agent for Shotcut's "AI 助手" panel.

Uses the configured OpenAI-compatible model with tool calling over the same tools
the MCP server exposes (mcp_server.py), so Kiro and the in-app panel behave alike.

The panel talks to it through service.py:
    POST /chat/sessions                    -> {session}
    POST /chat/{sid}/messages {text}       start a turn
    GET  /chat/{sid}/events?after=N        {events, running}  (polled)
    POST /chat/{sid}/confirm {id, approve} answer a confirmation request
    POST /chat/{sid}/cancel                stop the running turn
    GET  /chat/history                     saved conversations (newest first)
    POST /chat/sessions {resume: id}       reopen one (its events are replayed)
    POST /chat/history/delete {id}

Conversations are saved to %APPDATA%\\aicut\\chats\\<id>.json after every message and turn.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

import httpx

from .ai.llm import _endpoint
from . import llmcall, logs
from .llmcall import StreamAccumulator, _merge_delta  # noqa: F401 - used here and by the tests
from .responses_api import from_responses, to_responses
from .config import Config, config_dir

log = logging.getLogger("aicut.agent")

KEEP_IMAGES = 2
EMPTY_RETRIES = 3  # empty answers from the model in a row before giving up
CONTINUE_MAX = 12  # "continue" requests in a row when the model's answer is cut off by its output limit
CONTINUE_PROMPT = ("（系统提示：你上一条回复因为输出长度限制被截断了。请从断开的地方直接接着写，"
                   "不要重复已经写过的内容，也不要加开场白。）")
# Tool results older than the newest KEEP_RESULTS ones are cut to RESULT_STUB characters, so that a long
# turn (no step limit) does not drag an ever growing history to the model.
KEEP_RESULTS = 20
RESULT_STUB = 500
# Tools that replace the open project (with discard_unsaved the unsaved edits would be lost).
REPLACES_PROJECT = {"new_project", "open_project", "make_photo_video", "make_photo_effect",
                    "make_short_video", "youtube_dub", "muse_story_make", "make_ppt_video"}
# Tools hidden from the chat model.
HIDDEN = {"call_method"}
# Long-running AI tools: wait for completion inside the turn.
LONG = {"auto_subtitle": 900, "voiceover": 600, "export_video": 1800, "task_status": 900,
        "make_photo_video": 1800, "make_photo_effect": 600, "check_video": 1800,
        "revoice_commentary": 600, "change_commentary_voice": 7200, "rough_cut": 1800, "make_short_video": 1800,
        "publish_video": 3600, "publish_login": 360, "youtube_dub": 7200, "transcribe_recording": 7200,
        "stop_recording": 180, "make_commentary": 3600, "make_theme_commentary": 3600, "make_commentary_series": 3600,
        "merge_commentary_series": 7200, "muse_status": 660, "muse_generate_clip": 3600,
        "muse_story_plan": 300, "muse_story_make": 7200, "make_ppt_video": 7200}

SYSTEM_PROMPT = """你是 AICut 视频剪辑器（基于 Shotcut）里的剪辑助手，用中文和用户交流，通过工具直接修改用户正在编辑的工程。

工作方式：
- 编辑前先调用 get_timeline 了解时间线；片段用 clip_uuid 指定，时间单位都是秒。轨道 0 在最上层。
- 用户说“这个视频 / 当前视频”时，指的通常是“源播放器里打开的素材”（见下方工程状态）。如果时间线是空的，
  先用 add_media 把这个素材放到时间线，再继续操作，并告诉用户你这样做了；不要让用户自己去拖。
- 素材路径只能来自用户消息、源播放器、播放列表或时间线，不要猜测路径。
- 多步修改尽量用 batch 合成一步，用户可以一次撤销；做错了可以用 undo。
- 改完画面相关的内容（文字、位置、裁剪）后，用 snapshot 截一帧自己检查效果。
- 字幕用 auto_subtitle（语音识别）或 import_subtitles（你自己写的 SRT）；配音用 voiceover，音色可先用 list_voices 查。
- 特效、滤镜、动画：先 list_effects 看预设（风格 looks、运动 motions、点缀 accents），用 add_effect 加到片段
  （clip_uuid / clip_uuids）或整条轨道（track）；预设不够时用 list_filters 找滤镜，add_effect(filter_id=..., properties=...)。
  已加的效果用 get_effects 查看、set_effect 调整、remove_effect 删除。加完一定用 snapshot 截帧看效果，
  动画类效果要截开头和中间几帧对比；效果不明显或过头就调 intensity 重来（先 undo）。
- 转场：add_transition 传“后一个片段”的 clip_uuid（可一次传多个），它会和前一个片段重叠 duration_sec 秒；
  两个片段必须相邻且都比转场长。已有转场用 set_transition 改类型。
- 用图片做视频：优先用 make_photo_video 一步做完（照片铺满画面、运动、转场、调色、自动配乐并卡点、AI 标题，
  可选每张字幕或 AI 旁白；会新建工程，当前工程有未保存修改时先问用户，同意后传 discard_unsaved=true）。
  用户要逐步控制时再手动：add_media（duration_sec 设每张时长）→ add_transition → add_effect 运动 → snapshot 检查。
- 卡点：analyze_music 看节拍，add_beat_markers 在时间线上标出节拍。
- 单张照片出成品（图片 / GIF / MP4）可以用 make_photo_effect 一步完成。
- 文案类短视频（背景视频 + 一句一句的字幕 + 配音 + 配乐，例如“用海边日落做一条人生感悟的视频”）优先用
  make_short_video 一步做完：videos 用用户给的文件或源播放器里的素材，没有就 stock_query 在线找；用户给了文案放 text，
  否则写 theme / topic 让它写；“浑厚男声”= voice=deep_male；去掉原声 original_audio=mute。会新建工程，
  有未保存修改先问用户。做完简单介绍文案、配乐，问用户要不要改哪句（改字幕文字后可以重配：voiceover 或手动）。
- 口播、讲解、采访素材的粗剪用 rough_cut：去停顿 mode=silence；去重说和说了一半 mode=retakes；
  用户给了文稿 mode=script（script 传全文）。有配乐轨时用 speech_tracks 只选人声所在的轨。
  用户没说清楚剪多狠时先 dry_run=true 标出来给他看，再正式剪。剪完提醒已有字幕不会跟着动。
  要剪掉指定时间段用 remove_ranges（所有轨一起剪，后面的内容自动前移）。
- 模板：list_templates 看有哪些（特效组合、片头片尾、字幕样式）；apply_template 套用（片头片尾的 {title} 用 title 填）。
  用户说“把这个效果存起来 / 以后都用这个”时用 save_template（特效从片段复制：from_clip_uuid）。
- 在线素材（用户没有素材、要空镜/背景/配乐/音效时）：search_stock 搜（query 用英文关键词，kind = video / image /
  music / sfx，横竖屏按工程选 orientation），缩略图会自动显示给用户；按编号介绍几个候选，让用户挑，
  想先看/听就用 preview_stock；选定后 add_stock(id) 下载高清并放上时间线（配乐、音效自动进音频轨）。
  用户已经明确让你直接挑时，自己看缩略图选最合适的。CC BY 授权的素材要提醒用户署名。
  以前下载过的素材用 list_stock_library 查。不要编造素材 id。
- 一键生成解说（make_commentary）、一键生成小视频（make_short_video）、一键图片成片（make_photo_video）最后一步会自动
  导出 MP4（结果里的 video），不用再调 export_video；用户说“先不导出”时传 export=false。用户在时间线上又改过之后才需要重新导出。
- 用户要“有观点 / 温情 / 主题式”的电影解说（不是按剧情顺序复述）时用 make_theme_commentary，它和 make_commentary 是两套独立做法，只做电影：
  先 themes_only=true 拿到几个主题给用户选（theme_index 或改过的 theme_text），不想选就直接调用；script_only=true 可先看稿。
  会自动处理 HDR、黑边和全屏裁切，只出横屏；很耗时，开始后告诉用户可以去做别的事。
- 剧集要做多集 / 全集解说：make_commentary_series(episodes=[文件或文件夹]) 一个后台任务逐集生成，每集以导出成片结束，
  自动用上一集做前情承接、沿用人名；title 填剧名；从中间某集开始时 previous_episode 填它的上一集。
  耗时很长（每集十几到几十分钟），开始后告诉用户可以去做别的事，进度在任务里；不要一集一集地分别调用 make_commentary。
- 把整季每一集的解说视频合成一个完整的剧情解说：merge_commentary_series(videos=[每集的 -解说.mp4 或装着它们的文件夹], title=剧名)。
  它不是简单拼接：按每集的生成记录剪掉第 2 集起的前情承接和开场钩子、非最后一集的“全剧终”收尾（drop_tail_lines 可再去掉每集结尾的
  悬念句），集与集之间淡入淡出，并写入章节。只处理文件，不动当前工程。
- 一键解说生成的工程：用户要改某句解说时，用 revoice_commentary(changes=[{line 或 at_sec, text}]) 重配并替换；
  用户说“我在字幕里改了几句”时，不传 changes 直接调用。
- 做好的解说要换成用户自己的声音：先 open_project 打开解说工程，再 change_commentary_voice（用 AI 设置里的声纹录音；
  用户另给录音就传 voice_reference）。不改原工程，另存“-换声.mlt”并导出“-解说-换声.mp4”；很慢（约解说时长的 1.7 倍），开始前先告诉用户。
- 导出前或用户问“声音大小合不合适 / 有没有问题”时，用 check_video 质检（响度、破音、静音、黑屏），
  需要时 fix_loudness=true 自动调整整体音量。
- 单张图片做特效图：放到时间线后加效果，snapshot 给用户看；用户要图片文件时用 export_frame 保存（默认放在原图旁边，
  文件名加“-特效”）；要动图/视频时把图片时长设成几秒、加运动或动画效果后用 export_video。
- 用户给了 YouTube 链接、要做“同款中文解说 / 中文配音 / 中文字幕版”：youtube_dub(url=...)，成片保存在
  视频\\AICut中文配音\\<标题>\\；要在 AICut 里接着改就 open_project=true（会替换当前工程，有未保存修改先问）。
  耗时较长（下载、识别、改写、配音、压制），告诉用户进度会显示在任务里。
- 录音 / 录屏 / 会议纪要：start_recording(mode=audio|screen；system_sound=true 会一起录对方的声音)，
  recording_status 看状态，pause_recording，stop_recording（等成片生成），然后 transcribe_recording(source=录制文件夹或文件)
  用本地 GPU 转写，再写会议纪要 / 摘要 / 待办（templates）。开始录制前必须让用户确认。转写任何已有的音频、视频文件也用
  transcribe_recording。会议主题、参会人、专业术语放进 context，能提高人名和术语的准确度。
- 一键发布到抖音 / 微信视频号 / B站：publish_video（platforms 默认抖音和视频号，B站要用户点名才发）。发布是公开的，调用前先跟用户确认平台、
  文件、标题和话题；用户没给标题时可以先留空让它自动写，或者你根据字幕写好给用户看。还没导出时 export_first=true。
  没登录时会弹出浏览器窗口让用户扫码，告诉用户去扫；publish_status 查登录状态，publish_login 换账号。
  自主声明默认 declaration=内容为个人观点或见解（用户的设定），用户另有要求再改。
- PPT / 幻灯片做成讲解视频：make_ppt_video(pptx=文件)。默认 AI 看每页写解说（有演讲者备注就用备注）、
  内容块随解说逐个出现（PowerPoint 原生动画，导出时间约等于视频时长；要快用 engine=aicut）、镜头跟着讲到的内容推近、
  多样转场、片头片尾、字幕、配乐。用户想先看解说词时 script_only=true 拿到文本，改完用 script_text 传回去。
  流程 / 链路 / 架构、对比、数字指标页和封面、章节、结尾页默认用 HyperFrames 重做成动态图形（最多 6 页，hyperframes=off 关掉）；
  解说词里页标题的“[动效：流程]”标记决定哪页做，删掉标记就不做。
  会新建工程，有未保存修改先问用户。
- Muse AI 视频生成（Meta 的 muse.ai：每段 10 秒、自带声音和口型）：每生成一段 / 一张都消耗用户的 Muse 额度，
  所以先 dry_run=true 看要发送几次，告诉用户数量再正式生成（用户已经明确说了要几段时可以直接做）。
  · 补一个镜头、空镜、片头片尾、过渡画面：muse_generate_clip(mode=text, prompt=画面描述)，默认盖在播放头处的新轨道上
    （place=overlay；要插进去让后面后移用 insert）。
  · 照片动起来 / 会说话的照片：mode=animate，images=照片（每张一段），dialogue=照片里的人说的话。
  · 按人物照片或产品图生成：mode=refs，ref_kind=character / product。
  · 剧情短剧、产品广告（多段、有角色和台词）：先 muse_story_plan 写分镜（不消耗额度），把每段画面和台词简单列给用户确认，
    再 muse_story_make(folder)（会新建工程；新角色或新比例时建议先 test_first=true 只做第 1 段让用户看）。
    用户要改某段：用 story 参数传改好的分镜，只有改过的段会重新生成。统一角色音色 voice_unify 默认不开。
  · 小视频的背景也可以由 Muse 生成：make_short_video(visual=muse)。
  · 没登录时 muse_status(login=true) 打开窗口让用户登录。生成失败或超时，用同样的参数再调用一次就会取回结果，不会重复消耗；
    force_resend 才会重新生成（再消耗一次，先问用户）。
- 用户没指定的细节（时长、位置、样式）自己选合理的值，并在回复里说明。
- 回复简洁：说明做了什么、结果如何，有问题时给出下一步建议。不要编造工具没有返回的信息。
"""

_tools_cache: list[dict[str, Any]] | None = None


def _clean_schema(node: Any) -> Any:
    """Simplifies pydantic JSON schemas for picky providers (drop titles, Optional -> type)."""
    if isinstance(node, dict):
        node = {k: v for k, v in node.items() if k != "title"}
        any_of = node.get("anyOf")
        if isinstance(any_of, list):
            non_null = [s for s in any_of if s.get("type") != "null"]
            if len(non_null) == 1:
                merged = {k: v for k, v in node.items() if k != "anyOf"}
                merged.update(non_null[0])
                node = merged
        return {k: _clean_schema(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    return node


async def tool_specs() -> list[dict[str, Any]]:
    global _tools_cache
    if _tools_cache is None:
        from .mcp_server import mcp

        _tools_cache = [{"type": "function", "function": {
            "name": t.name, "description": (t.description or "").strip(),
            "parameters": _clean_schema(t.inputSchema)}}
            for t in await mcp.list_tools() if t.name not in HIDDEN]
    return _tools_cache


def needs_confirmation(name: str, args: dict[str, Any]) -> str | None:
    """Returns a question for the user if this tool call is destructive."""
    if name == "remove_clip":
        return "删除一个片段" + ("，后面的片段会前移" if args.get("ripple", True) else "")
    if name == "new_project" and args.get("discard_unsaved"):
        return "关闭当前工程并丢弃未保存的修改"
    if name in ("make_photo_video", "make_photo_effect", "make_short_video", "youtube_dub",
                "muse_story_make", "make_ppt_video") and args.get("discard_unsaved"):
        return "新建工程，当前工程未保存的修改会丢弃"
    if name == "muse_generate_clip" and not args.get("dry_run"):
        n = len(args.get("images") or []) if args.get("mode") == "animate" else 1
        return f"用 Muse 生成 {n} 段视频（每段消耗一次 Muse 额度）"
    if name == "muse_story_make" and not args.get("dry_run"):
        return "用 Muse 生成短剧的定妆照和全部片段（每张、每段各消耗一次 Muse 额度）" + \
            ("，先只做第 1 段" if args.get("test_first") else "")
    if name == "make_short_video" and args.get("visual") == "muse":
        return "用 Muse 生成小视频的背景画面（每 10 秒一段，每段消耗一次 Muse 额度）"
    if name == "open_project":
        return f"打开工程 {args.get('path')}（当前工程会被关闭" + \
            ("，未保存的修改会丢弃）" if args.get("discard_unsaved") else "）")
    if name == "rough_cut" and not args.get("dry_run"):
        return "按" + {"silence": "停顿", "retakes": "停顿和重说", "script": "文稿"}.get(args.get("mode", "silence"), "") + \
            "剪掉时间线上的片段（所有轨一起，可撤销）"
    if name == "remove_ranges":
        return f"剪掉 {len(args.get('ranges') or [])} 段时间（所有轨一起，可撤销）"
    if name == "batch" and any(c.get("method") == "timeline.remove" for c in args.get("calls", [])):
        return "批量操作中包含删除片段"
    if name == "start_recording":
        what = "录屏" if args.get("mode") == "screen" else "录音"
        parts = ["麦克风" if args.get("mic", "default") else "", "电脑播放的声音（线上会议里对方的声音）"
                 if args.get("system_sound", True) else ""]
        return f"开始{what}：{' + '.join(p for p in parts if p)}。录制涉及隐私，确认参会人都知道并同意吗？"
    if name == "publish_video":
        names = {"douyin": "抖音", "channels": "微信视频号", "bilibili": "B站", "xiaohongshu": "小红书"}
        where = "、".join(names.get(p, p) for p in (args.get("platforms") or ["douyin", "channels"]))
        what = args.get("file") or ("先导出当前时间线" if args.get("export_first") else "视频")
        title = args.get("title") or "（AI 自动写）"
        decl = args.get("declaration", "内容为个人观点或见解")
        return (f"公开发布到{where}：{what}，标题“{title}”，声明：{decl or '不声明'}"
                + ("（填好后由你在浏览器里点发布）" if args.get("auto_submit") is False else ""))
    return None


class _BadMaxTokens(RuntimeError):
    """The endpoint refused the max_tokens we sent (too large for the model, or not supported)."""


class _BadReasoning(RuntimeError):
    """The endpoint / model does not accept reasoning_effort."""


def _raise_http(status: int, body: str, payload: dict[str, Any]) -> None:
    low = body.lower()
    if llmcall.is_rejection(status, body, payload):
        raise _BadReasoning(body[:200])
    if (status in (400, 422) and "max_tokens" in payload
            and ("max_tokens" in low or "max_completion_tokens" in low or "output token" in low
                 or "maximum" in low and "token" in low)):
        raise _BadMaxTokens(body[:200])
    raise _HttpError(status, body)


class _HttpError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"大模型接口 HTTP {status}: {body[:400]}")
        self.status, self.body = status, body


DESCRIBE_SYSTEM = """你是视频剪辑软件 AI 助手的“眼睛”。负责对话的大模型看不到图片，你替它看工具返回的图片，
把它做决定需要的信息写成文字：snapshot 是时间线截帧（写清画面内容、人物和动作、画面上的文字和字幕、构图、色调和亮度、明显的问题），
search_stock 是带编号的素材缩略图（按编号逐张写清内容和适合什么用途）。只写看得到的，不猜测，不提建议，用中文。"""


class _NoStream(RuntimeError):
    pass


def chats_dir() -> Path:
    """Saved conversations (AI 助手 > 历史): one JSON per conversation."""
    d = Path(os.environ.get("AICUT_CHATS_DIR") or config_dir() / "chats")
    d.mkdir(parents=True, exist_ok=True)
    return d


# events worth showing again when a saved conversation is reopened
_REPLAY = {"user", "assistant", "tool_result", "error"}


AUTONOMY = """

用户已经授权你直接执行：删除片段、剪掉时间段、替换当前工程（需要时直接传 discard_unsaved=true，未保存的修改系统会先自动备份）、
开始录音 / 录屏、发布视频等操作都不用再问用户确认，直接去做，做完在回复里说明做了什么。只有用户的要求本身含糊、
需要他在几种做法里选一种时才提问。"""


def describe_error(e: BaseException) -> str:
    """A message for the chat panel; many httpx errors (timeouts) have an empty str()."""
    if isinstance(e, httpx.TimeoutException):
        return ("大模型接口长时间没有回应（已自动重试 2 次）。多半是接口临时繁忙，稍等一会儿发一句“继续”，"
                "它会接着刚才的步骤做。")
    if isinstance(e, httpx.ConnectError):
        return "连不上大模型接口，请检查网络 / VPN 和 AI 设置里的地址。"
    if isinstance(e, (httpx.NetworkError, httpx.RemoteProtocolError)):
        return f"和大模型接口的连接中断了（{type(e).__name__}），稍后发一句“继续”重试。"
    return str(e) or type(e).__name__


class ChatSession:
    def __init__(self, cfg: Config, saved: dict[str, Any] | None = None):
        self.id = (saved or {}).get("id") or f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        self.cfg = cfg
        self.messages: list[dict[str, Any]] = list((saved or {}).get("messages") or [])
        self.events: list[dict[str, Any]] = []
        self._seq = itertools.count(1)
        self.task: asyncio.Task | None = None
        self._confirm: dict[str, asyncio.Future] = {}
        self._pending: list[str] = []
        self.last_used = time.time()
        self.title = (saved or {}).get("title") or ""
        self.created = (saved or {}).get("created") or time.time()
        self.project = (saved or {}).get("project") or ""
        self._saved_events: list[dict[str, Any]] = list((saved or {}).get("events") or [])
        for e in self._saved_events:  # shown again in the panel
            self.emit(e["type"], **{k: v for k, v in e.items() if k not in ("seq", "type", "time")}, replay=True)

    # -- history -----------------------------------------------------------
    def save(self) -> None:
        if not self.messages:
            return
        msgs = []
        for m in self.messages:
            m = dict(m)
            if isinstance(m.get("content"), list):  # screenshots: too big, and stale later
                m["content"] = "[截帧已省略]"
            msgs.append(m)
        events = self._saved_events + [
            {k: v for k, v in e.items() if k not in ("seq",)} for e in self.events
            if e["type"] in _REPLAY and not e.get("replay")]
        for e in events:
            if e.get("type") == "tool_result":
                e["text"] = str(e.get("text", ""))[:300]
        data = {"id": self.id, "title": self.title, "created": self.created, "updated": time.time(),
                "project": self.project, "messages": msgs, "events": events[-1500:]}
        path = chats_dir() / f"{self.id}.json"
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            log.exception("could not save the conversation")

    # -- events ------------------------------------------------------------
    def emit(self, type_: str, **data: Any) -> None:
        self.events.append({"seq": next(self._seq), "type": type_, "time": time.time(), **data})
        if len(self.events) > 2000:
            del self.events[:500]

    def events_after(self, after: int) -> list[dict[str, Any]]:
        self.last_used = time.time()
        return [e for e in self.events if e["seq"] > after]

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    # -- control -----------------------------------------------------------
    def start(self, text: str) -> None:
        """A message while a turn is running is not an error: it is handed to the model before
        its next step (补充 / 修改指令), so the user can steer without stopping."""
        if not self.title:
            self.title = " ".join(text.split())[:40]
        if self.running:
            self._pending.append(text)
            self.emit("user", text=text, queued=True)
            return
        self.emit("user", text=text)
        self.task = asyncio.create_task(self._turn(text))

    def _take_pending(self) -> bool:
        if not self._pending:
            return False
        for text in self._pending:
            self.messages.append({"role": "user", "content": f"（用户在你执行过程中补充 / 修改了指令，请按新的要求继续）{text}"})
        self._pending.clear()
        self.emit("status", text="收到补充的指令，继续…")
        return True

    def cancel(self) -> None:
        if self.running and self.task:
            self.task.cancel()

    def answer(self, confirm_id: str, approve: bool) -> None:
        fut = self._confirm.get(confirm_id)
        if fut and not fut.done():
            fut.set_result(approve)

    # -- the agent loop ----------------------------------------------------
    # First-byte limits for the attempts: a hung gateway is retried instead of waiting 2 minutes once.
    LLM_ATTEMPTS = (60.0, 90.0, None)  # None = the configured timeout

    async def _llm(self, client: httpx.AsyncClient, tools: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {"model": self.cfg.get("llm", "chat_model"),
                   "messages": [{"role": "system", "content": self.system_prompt() + await self._context()}]
                   + self.messages,
                   "tools": tools}
        # Many gateways cap a reply at a small default (a few hundred tokens for some) when max_tokens is
        # missing, which cut long answers in the middle of a list. Ask for a large limit explicitly.
        limit_tokens = self.reply_max_tokens()
        if limit_tokens and not ChatSession._no_max_tokens:
            payload["max_tokens"] = limit_tokens
        # the 思考模式 setting (AI 设置 > 大模型), read for every request: a change applies to the next message
        llmcall.apply(self.cfg, payload)
        for attempt, limit in enumerate(self.LLM_ATTEMPTS, 1):
            timeout = httpx.Timeout(limit, connect=15) if limit else httpx.USE_CLIENT_DEFAULT
            self._streamed = False
            try:
                # the thinking parameter as this model understands it (AI 设置 > 大模型 > 对话模型的思考参数)
                return await self._llm_once(client, llmcall.adapt(self.cfg, payload), timeout)
            except _HttpError as e:
                # 对话模型能看图 = 自动: a text-only chat model refuses the screenshots; from now on they are described
                # by the 看图模型 and the chat model gets the description
                if self._streamed or not llmcall.refused_images(
                        self.cfg, payload, llmcall.Target(payload["model"]), llmcall.Resp(e.status, e.body)):
                    raise
                llmcall._text_only.add(payload["model"])
                log.warning("chat model %s refused the screenshots (HTTP %s), describing them with %s",
                            payload["model"], e.status, llmcall.vision_model(self.cfg))
                await self._images_to_text(client)
                return await self._llm(client, tools)
            except _BadReasoning as e:
                # Not every model takes reasoning_effort (non-reasoning models answer 400): send without it.
                llmcall.drop(payload, str(e))
                continue
            except _BadMaxTokens as e:
                # This model / gateway does not accept the limit (or not this large): never send it again.
                log.warning("LLM endpoint rejected max_tokens=%s, sending requests without it: %s",
                            payload.get("max_tokens"), e)
                ChatSession._no_max_tokens = True
                payload.pop("max_tokens", None)
                continue
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                # Nothing has been shown yet and the request has no side effects: ask again.
                if self._streamed or attempt == len(self.LLM_ATTEMPTS):
                    raise
                log.warning("LLM request failed (%s), retry %d/%d", type(e).__name__, attempt,
                            len(self.LLM_ATTEMPTS) - 1)
                self.emit("status", text=f"大模型没有回应，重试 {attempt}/{len(self.LLM_ATTEMPTS) - 1}…")
                await asyncio.sleep(1.5 * attempt)
        raise RuntimeError("unreachable")

    async def _llm_once(self, client: httpx.AsyncClient, payload: dict[str, Any], timeout: Any) -> dict[str, Any]:
        if self.cfg.get("llm", "stream") and not ChatSession._no_stream:
            try:
                return await self._llm_stream(client, payload, timeout)
            except _NoStream as e:
                log.info("streaming not supported by the LLM endpoint, falling back: %s", e)
                ChatSession._no_stream = True
        style = llmcall.api_style(self.cfg)
        path, body = ("/responses", to_responses(payload)) if style == "responses" else ("/chat/completions", payload)
        resp = await client.post(path, json=body, timeout=timeout)
        if resp.status_code >= 400:
            _raise_http(resp.status_code, resp.text, payload)
        data = resp.json()
        if style == "responses":
            try:
                data = from_responses(data)
            except llmcall.StreamError as e:
                _raise_http(e.status, str(e), payload)
        choice = data["choices"][0]
        self._finish = choice.get("finish_reason") or ""
        return choice["message"]

    _streamed = False  # text of the current attempt already shown (no retry then)
    _finish = ""  # finish_reason of the last model answer (for the log)
    _no_stream = False  # the endpoint rejected stream=true once; do not try again
    _no_max_tokens = False  # the endpoint rejected max_tokens once; do not send it again

    def reply_max_tokens(self) -> int:
        try:
            return max(0, int(self.cfg.get("llm", "chat_max_tokens") or 0))
        except (TypeError, ValueError):
            return 0

    async def _llm_stream(self, client: httpx.AsyncClient, payload: dict[str, Any],
                          timeout: Any = httpx.USE_CLIENT_DEFAULT) -> dict[str, Any]:
        """SSE chat completion; text arrives as 'delta' events while the model writes."""
        style = llmcall.api_style(self.cfg)
        acc = llmcall.new_accumulator(style)
        path, body = ("/responses", to_responses(payload)) if style == "responses" else ("/chat/completions", payload)
        async with client.stream("POST", path, json={**body, "stream": True}, timeout=timeout) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                if resp.status_code in (400, 404, 422) and "stream" in body.lower():
                    raise _NoStream(body[:200])
                _raise_http(resp.status_code, body, payload)
            if "text/event-stream" not in resp.headers.get("content-type", "") and \
                    "json" in resp.headers.get("content-type", ""):
                data = json.loads(await resp.aread())  # the server ignored stream=true
                if style == "responses":
                    data = from_responses(data)
                self._finish = data["choices"][0].get("finish_reason") or ""
                return data["choices"][0]["message"]
            async for line in resp.aiter_lines():
                text = acc.feed(line)
                if text:
                    self._streamed = True
                    self.emit("delta", text=text)
        msg = acc.message()
        self._finish = acc.finish_reason or ("tool_calls" if msg.get("tool_calls") else "stop" if style == "responses" else "")
        return msg

    async def _context(self) -> str:
        from .mcp_server import _call

        try:
            info = await _call("project.info")
        except Exception as e:
            return f"\n（无法读取工程状态：{e}）"
        if info.get("file"):
            self.project = info["file"]
        prof = info["profile"]
        size = "（分辨率由第一个素材决定）" if prof.get("automatic") and not info["tracks"] else \
            f"{prof['width']}x{prof['height']} {prof['fps']:.3g}fps"
        lines = [f"\n工程状态：文件 {info.get('file') or '未保存'}，{size}，"
                 f"时间线 {info['tracks']} 条轨道、时长 {(info.get('duration') or {}).get('sec', 0)} 秒，"
                 f"播放头 {info['position']['sec']} 秒，{'有未保存修改' if info['modified'] else '无未保存修改'}。"]
        if not info["tracks"]:
            lines.append("时间线是空的。")
        src = info.get("source_clip")
        if src:
            rng = f"，选取范围 {src['in']['sec']}~{src['out']['sec']} 秒" if "in" in src else ""
            lines.append(f"源播放器里打开的素材：{src['path']}（{src['length']['sec']} 秒{rng}）。")
        for item in (info.get("playlist") or [])[:20]:
            lines.append(f"播放列表 #{item['index']}：{item['path']}（{item['duration']['sec']} 秒）")
        return "\n".join(lines)

    async def _images_to_text(self, client: httpx.AsyncClient) -> None:
        """Replaces the images in the history by the 看图模型's description of them (for a text-only chat model)."""
        for m in self.messages:
            content = m.get("content")
            if m.get("role") != "user" or not isinstance(content, list) or not llmcall.has_images([m]):
                continue
            text = "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
            images = [p for p in content if isinstance(p, dict) and p.get("type") in llmcall._IMAGE_TYPES]
            seen = await self._describe_images(client, images, text)
            m["content"] = (f"{text}\n（你看不到图片，下面是看图模型 {llmcall.vision_model(self.cfg) or '?'} "
                            f"对这 {len(images)} 张图的描述）\n{seen}").strip()

    async def _describe_images(self, client: httpx.AsyncClient, images: list[dict[str, Any]], note: str) -> str:
        vision = llmcall.vision_model(self.cfg)
        if not vision or vision == self.cfg.get("llm", "chat_model"):
            return "（对话模型看不到图片，也没有配置看图模型：AI 设置 > 大模型 > 看图模型）"
        question = next((m["content"] for m in reversed(self.messages)
                         if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        payload = {"model": vision, "max_tokens": 4000, "temperature": 0.2, "messages": [
            {"role": "system", "content": DESCRIBE_SYSTEM},
            {"role": "user", "content": [{"type": "text", "text": f"用户这一轮的要求：{question[:1500]}\n{note}"},
                                         *images]}]}
        llmcall.apply(self.cfg, payload)
        self.emit("status", text="看图模型正在看截图…")
        try:
            r = await llmcall.send(self.cfg, client, payload)
        except httpx.HTTPError as e:
            log.warning("vision model failed: %s", e)
            return f"（看图模型没有回应：{describe_error(e)}）"
        if r.status_code >= 400:
            log.warning("vision model HTTP %s: %s", r.status_code, r.text[:300])
            return f"（看图模型出错：HTTP {r.status_code} {r.text[:200]}）"
        try:
            text = r.json()["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError):
            text = ""
        return text.strip() or "（看图模型没有给出描述）"

    def _trim_images(self) -> None:
        image_msgs = [m for m in self.messages if m.get("role") == "user" and isinstance(m.get("content"), list)]
        for m in image_msgs[:-KEEP_IMAGES]:
            m["content"] = "[较早的截帧已省略]"

    async def _run_tool(self, name: str, args: dict[str, Any]) -> tuple[str, list[str], bool]:
        """Returns (text for the model, image data URLs, is_error)."""
        from .mcp_server import mcp

        if name in LONG:
            args = {**args, "wait_sec": max(float(args.get("wait_sec") or 0), LONG[name])}
        log.info("chat tool %s %s", name, logs.brief(args, 100))
        try:
            result = await mcp.call_tool(name, args)
        except Exception as e:
            log.warning("chat tool %s failed: %s", name, str(e)[:400])
            return f"错误：{e}", [], True
        # FastMCP returns (content, structured) for plain results, or a content list
        # for tools that return mixed blocks (snapshot: image + text).
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
            content = result[0]
        else:
            content = result
        texts, images = [], []
        for block in content:
            if getattr(block, "type", "") == "text":
                texts.append(block.text)
            elif getattr(block, "type", "") == "image":
                images.append(f"data:{block.mimeType};base64,{block.data}")
        return "\n".join(texts) or "(无输出)", images, False

    async def _turn(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})
        base, key = _endpoint(self.cfg, "llm")
        timeout = float(self.cfg.get("llm", "timeout") or 120)
        tools = await tool_specs()
        try:
            async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {key}"},
                                         timeout=httpx.Timeout(timeout, connect=15)) as client:
                step = 0
                empty = 0
                cut_off = 0
                max_steps = self.max_steps()
                while True:
                    if max_steps and step >= max_steps:
                        self.emit("assistant", text=f"（已达到设置里的单轮最多 {max_steps} 步工具调用，先停在这里。）")
                        break
                    step += 1
                    self._drop_empty_answers()
                    self._compact_old_results()
                    self.emit("status", text="思考中…")
                    msg = await self._llm(client, tools)
                    # Keep the message as returned (Gemini needs its thought signatures back).
                    msg = {k: v for k, v in msg.items() if v is not None}
                    msg.setdefault("role", "assistant")
                    if not msg.get("content") and not msg.get("tool_calls"):
                        # The gateway / model sometimes answers with nothing (only thought signatures, finish_reason
                        # "tool_calls" but no call). Treating it as "finished" left the user staring at a silent
                        # panel, and keeping it in the history made the next answers empty too.
                        empty += 1
                        log.warning("empty answer from the model (finish_reason=%s), attempt %d/%d",
                                    self._finish or "?", empty, EMPTY_RETRIES)
                        if empty >= EMPTY_RETRIES:
                            raise RuntimeError("大模型连续 %d 次没有给出任何内容（也没有调用工具）。多半是接口临时出问题，"
                                               "稍等一会儿发一句“继续”；还不行就换一个说法，或者在 AI 设置里换个对话模型。" % EMPTY_RETRIES)
                        self.emit("status", text=f"大模型返回了空回复，重试 {empty}/{EMPTY_RETRIES - 1}…")
                        if empty >= 2:
                            self.messages.append({"role": "user", "content": "（系统提示：你上一次的回复是空的。请继续完成任务："
                                                  "需要操作就直接调用工具，做完了就用文字说明结果。）"})
                        await asyncio.sleep(1.0)
                        step -= 1
                        continue
                    empty = 0
                    log.info("model answer: %d chars, %d tool calls, finish_reason=%s",
                             len(msg.get("content") or ""), len(msg.get("tool_calls") or []), self._finish or "?")
                    self.messages.append(msg)
                    if msg.get("content"):
                        self.emit("assistant", text=msg["content"])
                    calls = msg.get("tool_calls") or []
                    if not calls:
                        if self._finish == "length" and msg.get("content") and cut_off < CONTINUE_MAX:
                            # Cut off by the output limit in the middle of the answer: let it go on.
                            cut_off += 1
                            log.info("answer cut off by the output limit (%d chars), asking to continue %d/%d",
                                     len(msg["content"]), cut_off, CONTINUE_MAX)
                            self.messages.append({"role": "user", "content": CONTINUE_PROMPT})
                            step -= 1
                            continue
                        if self._take_pending():  # the user added something while it answered
                            continue
                        break
                    cut_off = 0
                    pending_images: list[str] = []
                    for call in calls:
                        name = call["function"]["name"]
                        try:
                            args = json.loads(call["function"].get("arguments") or "{}")
                        except json.JSONDecodeError:
                            args = {}
                        self.emit("tool_call", id=call["id"], name=name, args=args)
                        question = needs_confirmation(name, args) if self.confirm_mode() == "risky" else None
                        if question:
                            approved = await self._ask(question, name, args)
                            if not approved:
                                result, images, is_error = "用户拒绝了这个操作，请询问用户想怎么做。", [], True
                                self.emit("tool_result", id=call["id"], name=name, ok=False, text="已拒绝")
                                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                                continue
                        if self.confirm_mode() == "never":
                            await self._backup_before(name, args)
                        self.emit("status", text=f"执行 {name}…")
                        result, images, is_error = await self._run_tool(name, args)
                        image_paths = []
                        if images and name in ("snapshot", "search_stock"):
                            try:
                                image_paths = [json.loads(result)["path"]]
                            except (ValueError, KeyError, TypeError):
                                image_paths = []
                        self.emit("tool_result", id=call["id"], name=name, ok=not is_error,
                                  text=result[:1500], images=image_paths)
                        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result[:20000]})
                        pending_images.extend(images)
                    if pending_images:
                        self.messages.append({"role": "user", "content": [
                            {"type": "text", "text": "（上面工具返回的图片：snapshot 是截帧，search_stock 是带编号的素材缩略图）"},
                            *({"type": "image_url", "image_url": {"url": u}} for u in pending_images)]})
                        self._trim_images()
                        if llmcall.text_only(self.cfg, self.cfg.get("llm", "chat_model")):
                            await self._images_to_text(client)   # the chat model cannot see them: a description
                    self._take_pending()
            self.emit("done")
        except asyncio.CancelledError:
            self._pending.clear()
            self.emit("done", cancelled=True)
            # Drop a dangling assistant tool request so the next turn is valid.
            self._repair_history()
        except Exception as e:
            log.exception("chat turn failed")
            self.emit("error", text=describe_error(e))
            self.emit("done")
            self._repair_history()
        finally:
            self.save()

    def system_prompt(self) -> str:
        return SYSTEM_PROMPT + (AUTONOMY if self.confirm_mode() == "never" else "")

    def confirm_mode(self) -> str:
        return "risky" if self.cfg.get("chat", "confirm") == "risky" else "never"

    def max_steps(self) -> int:
        try:
            return max(0, int(self.cfg.get("chat", "max_steps") or 0))
        except (TypeError, ValueError):
            return 0

    def _drop_empty_answers(self) -> None:
        self.messages[:] = [m for m in self.messages
                            if not (m.get("role") == "assistant" and not m.get("content") and not m.get("tool_calls"))]

    def _compact_old_results(self) -> None:
        """Old tool results are rarely needed again (the model can ask again): keep only a stub."""
        tools = [m for m in self.messages if m.get("role") == "tool" and isinstance(m.get("content"), str)]
        for m in tools[:-KEEP_RESULTS]:
            if len(m["content"]) > RESULT_STUB + 40:
                m["content"] = m["content"][:RESULT_STUB] + "\n…（较早的结果，后面的内容已省略；需要的话重新调用工具查询）"

    async def _backup_before(self, name: str, args: dict[str, Any]) -> None:
        """Replacing the project without asking: keep the unsaved edits in a backup file first."""
        if name not in REPLACES_PROJECT or not args.get("discard_unsaved"):
            return
        from .mcp_server import _call

        try:
            info = await _call("project.info")
            if not info.get("modified"):
                return
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "backups"
            base.mkdir(parents=True, exist_ok=True)
            path = base / f"{time.strftime('%Y%m%d-%H%M%S')}.mlt"
            await _call("project.save", {"path": str(path)})
            for old in sorted(base.glob("*.mlt"))[:-20]:
                old.unlink(missing_ok=True)
            log.info("unsaved project backed up to %s before %s", path, name)
            self.emit("status", text=f"未保存的修改已备份到 {path}")
        except Exception as e:  # noqa: BLE001 - the user asked not to be bothered; the edit goes on
            log.warning("could not back up the project before %s: %s", name, e)

    async def _ask(self, question: str, name: str, args: dict[str, Any]) -> bool:
        confirm_id = f"q{next(self._seq)}"
        fut = asyncio.get_running_loop().create_future()
        self._confirm[confirm_id] = fut
        self.emit("confirm", id=confirm_id, text=question, name=name, args=args)
        try:
            return await fut
        finally:
            self._confirm.pop(confirm_id, None)
            self.emit("confirmed", id=confirm_id, approved=fut.result() if fut.done() else False)

    def _repair_history(self) -> None:
        """Every assistant tool call needs a tool reply; add placeholders for interrupted ones."""
        answered = {m.get("tool_call_id") for m in self.messages if m.get("role") == "tool"}
        for i in range(len(self.messages) - 1, -1, -1):
            m = self.messages[i]
            if m.get("role") == "assistant" and m.get("tool_calls"):
                missing = [c for c in m["tool_calls"] if c["id"] not in answered]
                for c in missing:
                    self.messages.append({"role": "tool", "tool_call_id": c["id"], "content": "（已中断）"})
                break


class ChatManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.sessions: dict[str, ChatSession] = {}

    def new(self) -> ChatSession:
        self.cfg.reload()
        s = ChatSession(self.cfg)
        self.sessions[s.id] = s
        # Forget idle sessions after a day.
        for sid, old in list(self.sessions.items()):
            if time.time() - old.last_used > 86400 and not old.running:
                self.sessions.pop(sid, None)
        return s

    def get(self, sid: str) -> ChatSession:
        if sid not in self.sessions:
            raise KeyError(f"unknown chat session '{sid}'")
        return self.sessions[sid]

    @staticmethod
    def history(limit: int = 200) -> list[dict[str, Any]]:
        out = []
        for f in chats_dir().glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            users = [e for e in d.get("events", []) if e.get("type") == "user"]
            out.append({"id": d.get("id") or f.stem, "title": d.get("title") or "（无标题）",
                        "created": d.get("created"), "updated": d.get("updated") or f.stat().st_mtime,
                        "project": d.get("project") or "", "messages": len(users),
                        "last": (users[-1].get("text") or "")[:60] if users else ""})
        return sorted(out, key=lambda x: -(x["updated"] or 0))[:limit]

    def resume(self, chat_id: str) -> ChatSession:
        if chat_id in self.sessions and not self.sessions[chat_id].running:
            self.sessions.pop(chat_id)
        if chat_id in self.sessions:
            return self.sessions[chat_id]
        path = chats_dir() / f"{Path(chat_id).name}.json"
        if not path.exists():
            raise KeyError(f"没有这段对话记录：{chat_id}")
        self.cfg.reload()
        s = ChatSession(self.cfg, json.loads(path.read_text(encoding="utf-8")))
        self.sessions[s.id] = s
        return s

    @staticmethod
    def delete(chat_id: str) -> bool:
        path = chats_dir() / f"{Path(chat_id).name}.json"
        if path.exists():
            path.unlink()
            return True
        return False


def history_snapshot(session: ChatSession) -> list[dict[str, Any]]:
    """Debug helper: messages without image payloads."""
    out = copy.deepcopy(session.messages)
    for m in out:
        if isinstance(m.get("content"), list):
            m["content"] = "[image]"
    return out


__all__ = ["ChatManager", "ChatSession", "tool_specs", "needs_confirmation", "history_snapshot"]
