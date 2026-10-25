"""Chat agent for Shotcut's "AI 助手" panel.

Uses the configured OpenAI-compatible model with tool calling over the same tools
the MCP server exposes (mcp_server.py), so Kiro and the in-app panel behave alike.

The panel talks to it through service.py:
    POST /chat/sessions                    -> {session}
    POST /chat/{sid}/messages {text}       start a turn
    GET  /chat/{sid}/events?after=N        {events, running}  (polled)
    POST /chat/{sid}/confirm {id, approve} answer a confirmation request
    POST /chat/{sid}/cancel                stop the running turn
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import logging
import time
from typing import Any

import httpx

from .ai.llm import _endpoint
from .config import Config

log = logging.getLogger("aicut.agent")

MAX_STEPS = 30
KEEP_IMAGES = 2
# Tools hidden from the chat model.
HIDDEN = {"call_method"}
# Long-running AI tools: wait for completion inside the turn.
LONG = {"auto_subtitle": 900, "voiceover": 600, "export_video": 1800, "task_status": 900,
        "make_photo_video": 1800, "make_photo_effect": 600, "check_video": 1800,
        "revoice_commentary": 600}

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
- 在线素材（用户没有素材、要空镜/背景/配乐/音效时）：search_stock 搜（query 用英文关键词，kind = video / image /
  music / sfx，横竖屏按工程选 orientation），缩略图会自动显示给用户；按编号介绍几个候选，让用户挑，
  想先看/听就用 preview_stock；选定后 add_stock(id) 下载高清并放上时间线（配乐、音效自动进音频轨）。
  用户已经明确让你直接挑时，自己看缩略图选最合适的。CC BY 授权的素材要提醒用户署名。
  以前下载过的素材用 list_stock_library 查。不要编造素材 id。
- 一键解说生成的工程：用户要改某句解说时，用 revoice_commentary(changes=[{line 或 at_sec, text}]) 重配并替换；
  用户说“我在字幕里改了几句”时，不传 changes 直接调用。
- 导出前或用户问“声音大小合不合适 / 有没有问题”时，用 check_video 质检（响度、破音、静音、黑屏），
  需要时 fix_loudness=true 自动调整整体音量。
- 单张图片做特效图：放到时间线后加效果，snapshot 给用户看；用户要图片文件时用 export_frame 保存（默认放在原图旁边，
  文件名加“-特效”）；要动图/视频时把图片时长设成几秒、加运动或动画效果后用 export_video。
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
    if name in ("make_photo_video", "make_photo_effect") and args.get("discard_unsaved"):
        return "新建工程，当前工程未保存的修改会丢弃"
    if name == "open_project":
        return f"打开工程 {args.get('path')}（当前工程会被关闭" + \
            ("，未保存的修改会丢弃）" if args.get("discard_unsaved") else "）")
    if name == "batch" and any(c.get("method") == "timeline.remove" for c in args.get("calls", [])):
        return "批量操作中包含删除片段"
    return None


class ChatSession:
    _ids = itertools.count(1)

    def __init__(self, cfg: Config):
        self.id = f"c{next(self._ids)}"
        self.cfg = cfg
        self.messages: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self._seq = itertools.count(1)
        self.task: asyncio.Task | None = None
        self._confirm: dict[str, asyncio.Future] = {}
        self.last_used = time.time()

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
        if self.running:
            raise RuntimeError("上一条消息还在处理中")
        self.emit("user", text=text)
        self.task = asyncio.create_task(self._turn(text))

    def cancel(self) -> None:
        if self.running and self.task:
            self.task.cancel()

    def answer(self, confirm_id: str, approve: bool) -> None:
        fut = self._confirm.get(confirm_id)
        if fut and not fut.done():
            fut.set_result(approve)

    # -- the agent loop ----------------------------------------------------
    async def _llm(self, client: httpx.AsyncClient, tools: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {"model": self.cfg.get("llm", "chat_model"),
                   "messages": [{"role": "system", "content": SYSTEM_PROMPT + await self._context()}]
                   + self.messages,
                   "tools": tools}
        resp = await client.post("/chat/completions", json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"大模型接口 HTTP {resp.status_code}: {resp.text[:400]}")
        choice = resp.json()["choices"][0]
        return choice["message"]

    async def _context(self) -> str:
        from .mcp_server import _call

        try:
            info = await _call("project.info")
        except Exception as e:
            return f"\n（无法读取工程状态：{e}）"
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

    def _trim_images(self) -> None:
        image_msgs = [m for m in self.messages if m.get("role") == "user" and isinstance(m.get("content"), list)]
        for m in image_msgs[:-KEEP_IMAGES]:
            m["content"] = "[较早的截帧已省略]"

    async def _run_tool(self, name: str, args: dict[str, Any]) -> tuple[str, list[str], bool]:
        """Returns (text for the model, image data URLs, is_error)."""
        from .mcp_server import mcp

        if name in LONG:
            args = {**args, "wait_sec": max(float(args.get("wait_sec") or 0), LONG[name])}
        try:
            result = await mcp.call_tool(name, args)
        except Exception as e:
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
                for step in range(MAX_STEPS):
                    self.emit("status", text="思考中…")
                    msg = await self._llm(client, tools)
                    # Keep the message as returned (Gemini needs its thought signatures back).
                    msg = {k: v for k, v in msg.items() if v is not None}
                    msg.setdefault("role", "assistant")
                    self.messages.append(msg)
                    if msg.get("content"):
                        self.emit("assistant", text=msg["content"])
                    calls = msg.get("tool_calls") or []
                    if not calls:
                        break
                    pending_images: list[str] = []
                    for call in calls:
                        name = call["function"]["name"]
                        try:
                            args = json.loads(call["function"].get("arguments") or "{}")
                        except json.JSONDecodeError:
                            args = {}
                        self.emit("tool_call", id=call["id"], name=name, args=args)
                        question = needs_confirmation(name, args)
                        if question:
                            approved = await self._ask(question, name, args)
                            if not approved:
                                result, images, is_error = "用户拒绝了这个操作，请询问用户想怎么做。", [], True
                                self.emit("tool_result", id=call["id"], name=name, ok=False, text="已拒绝")
                                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
                                continue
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
                else:
                    self.emit("assistant", text=f"（已达到单轮最多 {MAX_STEPS} 步工具调用，先停在这里。）")
            self.emit("done")
        except asyncio.CancelledError:
            self.emit("done", cancelled=True)
            # Drop a dangling assistant tool request so the next turn is valid.
            self._repair_history()
        except Exception as e:
            log.exception("chat turn failed")
            self.emit("error", text=str(e))
            self.emit("done")
            self._repair_history()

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


def history_snapshot(session: ChatSession) -> list[dict[str, Any]]:
    """Debug helper: messages without image payloads."""
    out = copy.deepcopy(session.messages)
    for m in out:
        if isinstance(m.get("content"), list):
            m["content"] = "[image]"
    return out


__all__ = ["ChatManager", "ChatSession", "tool_specs", "needs_confirmation", "history_snapshot"]
