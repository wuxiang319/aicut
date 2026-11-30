"""The OpenAI Responses API (POST /responses: Azure OpenAI v1, OpenAI's newer interface) behind the shapes the rest of AICut
already speaks.

Every caller builds a Chat Completions request (messages, tools, max_tokens, reasoning_effort) and reads a Chat
Completions answer (choices[0].message with content / tool_calls, finish_reason, usage). llmcall.post_chat converts both
ways here when the 大模型方案 has the 接口类型 "Responses", so the writers, the picture checks and the AI assistant do not
change:

  to_responses    request:  messages -> input items, tools -> flat function tools, max_tokens -> max_output_tokens,
                            reasoning_effort -> reasoning.effort (a level the model has: 最少 is sent as low)
  from_responses  answer:   output items -> one assistant message (text + tool_calls), status -> finish_reason, usage
  ResponsesAccumulator      the server-sent events of a streamed answer, with the interface of llmcall.StreamAccumulator

Measured on gpt-6-luna (Azure, 2026-09-22): temperature is refused (llmcall learns that and leaves it out), effort levels
are none / low / medium / high / xhigh / max (no minimal), a tool result needs no reasoning item to be sent back."""

from __future__ import annotations

import json
from typing import Any

from .llmcall import StreamError

EFFORT_MAP = {"minimal": "low", "disable": "none"}     # AICut's levels -> the ones the Responses models have
MIN_OUTPUT = 16                                         # max_output_tokens below this is refused
_TEXT = ("text", "input_text", "output_text")


def _flat_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict) and p.get("type") in _TEXT)


def _user_content(content: Any) -> Any:
    if isinstance(content, str) or content is None:
        return content or ""
    parts: list[dict[str, Any]] = []
    for p in content:
        if not isinstance(p, dict):
            continue
        kind = p.get("type")
        if kind in _TEXT:
            parts.append({"type": "input_text", "text": str(p.get("text") or "")})
        elif kind in ("image_url", "input_image"):
            url = p.get("image_url")
            url = url.get("url") if isinstance(url, dict) else url
            if url:
                parts.append({"type": "input_image", "image_url": url})
        # anything else (video_url ...) has no place in a Responses request
    return parts or ""


def _tool_choice(choice: Any) -> Any:
    if isinstance(choice, dict):
        name = (choice.get("function") or {}).get("name") or choice.get("name")
        return {"type": "function", "name": name} if name else "auto"
    return choice


def to_responses(payload: dict[str, Any]) -> dict[str, Any]:
    """A Chat Completions request as a Responses request (without `stream`: the caller decides)."""
    items: list[dict[str, Any]] = []
    for m in payload.get("messages") or []:
        role = m.get("role")
        if role in ("system", "developer"):
            items.append({"role": "system", "content": _flat_text(m.get("content"))})
        elif role == "user":
            items.append({"role": "user", "content": _user_content(m.get("content"))})
        elif role == "assistant":
            text = _flat_text(m.get("content"))
            if text:
                items.append({"role": "assistant", "content": text})
            for n, tc in enumerate(m.get("tool_calls") or []):
                fn = tc.get("function") or {}
                items.append({"type": "function_call", "call_id": tc.get("id") or f"call_{n}", "name": fn.get("name") or "",
                              "arguments": fn.get("arguments") or "{}"})
        elif role == "tool":
            out = m.get("content")
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id") or "",
                          "output": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)})
    body: dict[str, Any] = {"model": payload.get("model"), "input": items, "store": False}
    tools = []
    for t in payload.get("tools") or []:
        fn = t.get("function") if t.get("type") == "function" and "function" in t else t
        tools.append({"type": "function", "name": fn.get("name"), "description": fn.get("description") or "",
                      "parameters": fn.get("parameters") or {"type": "object", "properties": {}}})
    if tools:
        body["tools"] = tools
        if payload.get("tool_choice") is not None:
            body["tool_choice"] = _tool_choice(payload["tool_choice"])
    limit = payload.get("max_tokens") or payload.get("max_completion_tokens") or payload.get("max_output_tokens")
    if limit:
        body["max_output_tokens"] = max(MIN_OUTPUT, int(limit))
    effort = str(payload.get("reasoning_effort") or "")
    if effort:
        body["reasoning"] = {"effort": EFFORT_MAP.get(effort, effort)}
    for k in ("temperature", "top_p"):
        if payload.get(k) is not None:
            body[k] = payload[k]
    return body


def _finish(status: str, reason: str, has_calls: bool) -> str:
    if has_calls:
        return "tool_calls"
    if status == "incomplete":
        return "content_filter" if reason == "content_filter" else "length"
    return "stop"


def _usage(u: dict[str, Any] | None) -> dict[str, Any]:
    u = u or {}
    return {"prompt_tokens": u.get("input_tokens", 0), "completion_tokens": u.get("output_tokens", 0),
            "total_tokens": u.get("total_tokens", 0),
            "prompt_tokens_details": {"cached_tokens": (u.get("input_tokens_details") or {}).get("cached_tokens", 0)},
            "completion_tokens_details": {"reasoning_tokens": (u.get("output_tokens_details") or {}).get("reasoning_tokens", 0)}}


def from_responses(data: dict[str, Any]) -> dict[str, Any]:
    """A Responses answer in the shape of a Chat Completions one. A failed response raises StreamError (status from its code)."""
    if data.get("status") == "failed" or (data.get("error") and data.get("status") != "completed"):
        raise StreamError(data.get("error") or "response failed")
    out = data.get("output") or []
    text = "".join(str(c.get("text") or "") for o in out if o.get("type") == "message"
                   for c in o.get("content") or [] if c.get("type") in ("output_text", "text"))
    calls = [{"id": o.get("call_id") or o.get("id") or "", "type": "function",
              "function": {"name": o.get("name") or "", "arguments": o.get("arguments") or "{}"}}
             for o in out if o.get("type") == "function_call"]
    msg: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        msg["tool_calls"] = calls
    reason = str((data.get("incomplete_details") or {}).get("reason") or "")
    return {"choices": [{"message": msg, "finish_reason": _finish(str(data.get("status") or ""), reason, bool(calls))}],
            "usage": _usage(data.get("usage"))}


class ResponsesAccumulator:
    """Builds the assistant message from the server-sent events of a streamed Responses answer ('data: {"type": ...}').
    feed() returns the new visible text of that line, like llmcall.StreamAccumulator."""

    def __init__(self) -> None:
        self._text: list[str] = []
        self._streamed_text = False
        self.calls: dict[int, dict[str, Any]] = {}
        self.finish_reason = ""
        self.usage: dict[str, Any] | None = None

    def _call(self, index: int) -> dict[str, Any]:
        return self.calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})

    def feed(self, line: str) -> str:
        line = line.strip()
        if not line.startswith("data:"):
            return ""
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            return ""
        try:
            d = json.loads(raw)
        except json.JSONDecodeError:
            return ""
        kind = str(d.get("type") or "")
        if kind == "response.output_text.delta":
            delta = str(d.get("delta") or "")
            self._text.append(delta)
            self._streamed_text = True
            return delta
        if kind in ("response.output_item.added", "response.output_item.done"):
            item = d.get("item") or {}
            index = int(d.get("output_index") or 0)
            if item.get("type") == "function_call":
                c = self._call(index)
                c["id"] = item.get("call_id") or c["id"]
                c["function"]["name"] = item.get("name") or c["function"]["name"]
                if kind.endswith("done") and item.get("arguments"):
                    c["function"]["arguments"] = item["arguments"]
            elif item.get("type") == "message" and kind.endswith("done") and not self._streamed_text:
                text = "".join(str(c.get("text") or "") for c in item.get("content") or [] if c.get("type") in ("output_text", "text"))
                self._text.append(text)
                return text
            return ""
        if kind == "response.function_call_arguments.delta":
            self._call(int(d.get("output_index") or 0))["function"]["arguments"] += str(d.get("delta") or "")
            return ""
        if kind == "response.function_call_arguments.done":
            if d.get("arguments") is not None:
                self._call(int(d.get("output_index") or 0))["function"]["arguments"] = d["arguments"]
            return ""
        if kind in ("response.completed", "response.incomplete"):
            r = d.get("response") or {}
            reason = str((r.get("incomplete_details") or {}).get("reason") or "")
            self.finish_reason = _finish("incomplete" if kind.endswith("incomplete") else "completed", reason, bool(self.calls))
            self.usage = _usage(r.get("usage"))
            return ""
        if kind in ("response.failed", "error"):
            raise StreamError((d.get("response") or {}).get("error") or d.get("error") or {"message": d.get("message"), "code": d.get("code")})
        return ""

    def message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(self._text) or None}
        if self.calls:
            msg["tool_calls"] = [self.calls[i] for i in sorted(self.calls)]
            for n, c in enumerate(msg["tool_calls"]):
                c["id"] = c["id"] or f"call_{n}"
        return msg
