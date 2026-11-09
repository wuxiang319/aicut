"""Shared pieces for every call to the OpenAI-compatible chat endpoint.

* thinking: the 思考模式 setting (AI 设置 > 大模型) is sent as reasoning_effort by every caller. The setting is read
  on every request, so a change applies to the next call without restarting anything. A model / gateway that does
  not accept the parameter answers 400; the value is then remembered as rejected and left out.
* post_chat: the request is streamed (SSE) and collected into the usual non-streamed response shape. A high
  thinking effort can keep the model silent for minutes, and gateways drop an idle non-streamed connection after
  about 2 minutes (RemoteProtocolError); with a stream, chunks keep arriving while it thinks.
* StreamAccumulator: builds the assistant message from the SSE lines (also used by the AI assistant)."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

log = logging.getLogger("aicut.llm")

_rejected: set[str] = set()  # reasoning_effort values the endpoint answered 400 to
_no_stream = False  # the endpoint refused stream=true once

VALID_EFFORTS = ("minimal", "low", "medium", "high", "none", "disable")


# --- thinking ---------------------------------------------------------------------------------

def effort(cfg: Any) -> str:
    """reasoning_effort to send ('' = do not send: setting 'default')."""
    try:
        v = str(cfg.get("llm", "thinking") or "").strip().lower()
    except (KeyError, StopIteration):
        return ""
    return "" if v in ("", "default") else v


_RANK = {"minimal": 0, "low": 1, "medium": 2, "high": 3}


def raised(user: str, wanted: str) -> str:
    """The effort for a call that needs at least `wanted`: the higher of that and the user's setting.
    A user who switched thinking off ('none' / 'disable', e.g. because the model has none) is not overridden;
    the setting 'default' (nothing sent) gets `wanted`."""
    if user in ("none", "disable") or wanted not in _RANK:
        return user
    if user not in _RANK:
        return wanted
    return user if _RANK[user] >= _RANK[wanted] else wanted


def apply(cfg: Any, payload: dict[str, Any], at_least: str | None = None, force: str | None = None) -> dict[str, Any]:
    """Sets reasoning_effort from the 思考模式 setting. at_least: the call depends on the model's own ability (reading a
    whole film, planning, writing the narration), so it never runs below this level; if the endpoint refused that
    value before, the user's setting is used instead."""
    user = effort(cfg)
    e = raised(user, at_least) if at_least else user
    if force and user not in ("none", "disable"):   # a setting of the feature itself (commentary/tuning.py)
        e = force
    if e != user and e in _rejected:
        e = user
    if e and e not in _rejected:
        payload["reasoning_effort"] = e
    return payload


def is_rejection(status: int, body: str, payload: dict[str, Any]) -> bool:
    low = (body or "").lower()
    return (status in (400, 422) and "reasoning_effort" in payload
            and ("reasoning" in low or "thinking" in low))


def drop(payload: dict[str, Any], why: str = "") -> None:
    """The endpoint refused reasoning_effort: never send this value again, and remove it from this request."""
    value = str(payload.pop("reasoning_effort", ""))
    if value:
        _rejected.add(value)
        log.warning("LLM endpoint rejected reasoning_effort=%s, sending requests without it: %s", value, why[:200])


# --- streaming --------------------------------------------------------------------------------

def _merge_delta(dst: dict[str, Any], src: dict[str, Any]) -> None:
    """Streaming deltas: strings are appended, dicts merged, everything else replaced."""
    for k, v in src.items():
        if v is None:
            continue
        if isinstance(v, str) and isinstance(dst.get(k), str) and k not in ("id", "type", "role", "name"):
            dst[k] += v
        elif isinstance(v, dict):
            _merge_delta(dst.setdefault(k, {}), v)
        else:
            dst[k] = v


class StreamAccumulator:
    """Builds the assistant message from OpenAI-style SSE lines ('data: {...}').
    feed() returns the new visible text of that line."""

    def __init__(self):
        self.msg: dict[str, Any] = {"role": "assistant"}
        self.calls: dict[int, dict[str, Any]] = {}

    def feed(self, line: str) -> str:
        line = line.strip()
        if not line.startswith("data:"):
            return ""
        data = line[5:].strip()
        if not data or data == "[DONE]":
            return ""
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            return ""
        if chunk.get("error"):
            raise RuntimeError(f"大模型接口出错：{str(chunk['error'])[:300]}")
        text = ""
        for choice in chunk.get("choices") or []:
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
            delta = choice.get("delta") or choice.get("message") or {}
            for tc in delta.get("tool_calls") or []:
                idx = int(tc.get("index", len(self.calls)))
                _merge_delta(self.calls.setdefault(idx, {"type": "function", "function": {"name": "", "arguments": ""}}),
                             {k: v for k, v in tc.items() if k != "index"})
            rest = {k: v for k, v in delta.items() if k != "tool_calls"}
            if isinstance(rest.get("content"), str):
                text += rest["content"]
            _merge_delta(self.msg, rest)
        return text

    finish_reason = ""

    def message(self) -> dict[str, Any]:
        msg = dict(self.msg)
        if self.calls:
            msg["tool_calls"] = [self.calls[i] for i in sorted(self.calls)]
            for n, c in enumerate(msg["tool_calls"]):
                c.setdefault("id", f"call_{n}")
        if not msg.get("content"):
            msg["content"] = msg.get("content") or None
        return msg


class Resp:
    """What post_chat returns: the parts of httpx.Response the callers use."""

    def __init__(self, status_code: int, text: str = "", data: dict[str, Any] | None = None):
        self.status_code, self.text, self._data = status_code, text, data

    def json(self) -> dict[str, Any]:
        if self._data is None:
            self._data = json.loads(self.text)
        return self._data


async def post_chat(client: httpx.AsyncClient, payload: dict[str, Any], stream: bool = True) -> Resp:
    """POST /chat/completions as a stream; the result has the shape of a non-streamed answer
    ({"choices": [{"message": {...}, "finish_reason": "stop"}]}). Raises httpx errors like client.post.
    stream=False: one plain request, whose answer also has "usage" (the streamed shape does not keep it)."""
    global _no_stream
    if stream and not _no_stream:
        acc = StreamAccumulator()
        async with client.stream("POST", "/chat/completions", json={**payload, "stream": True}) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                if resp.status_code in (400, 404, 422) and "stream" in body.lower() and "reasoning" not in body.lower():
                    _no_stream = True
                    log.info("streaming not supported by the LLM endpoint, falling back: %s", body[:200])
                else:
                    return Resp(resp.status_code, body)
            elif "text/event-stream" not in resp.headers.get("content-type", "") and \
                    "json" in resp.headers.get("content-type", ""):
                text = (await resp.aread()).decode("utf-8", "replace")  # the server ignored stream=true
                return Resp(resp.status_code, text)
            else:
                async for line in resp.aiter_lines():
                    acc.feed(line)
                return Resp(200, "", {"choices": [{"message": acc.message(), "finish_reason": acc.finish_reason}]})
    r = await client.post("/chat/completions", json=payload)
    return Resp(r.status_code, r.text)
