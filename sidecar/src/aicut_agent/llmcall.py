"""Shared pieces for every call to the OpenAI-compatible chat endpoint.

* thinking: the 思考模式 setting (AI 设置 > 大模型) is sent as reasoning_effort by every caller. The setting is read
  on every request, so a change applies to the next call without restarting anything. A model / gateway that does
  not accept the parameter answers 400; the value is then remembered as rejected and left out.
* post_chat: the request is streamed (SSE) and collected into the usual non-streamed response shape. A high
  thinking effort can keep the model silent for minutes, and gateways drop an idle non-streamed connection after
  about 2 minutes (RemoteProtocolError); with a stream, chunks keep arriving while it thinks.
* StreamAccumulator: builds the assistant message from the SSE lines (also used by the AI assistant).
* send: post_chat with the model routing of AI 设置 > 大模型 — a request with images whose model cannot see them goes
  to the 看图模型 (and its endpoint), and the thinking setting is translated into what each model understands
  (think_style)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from . import usage as usage_lib

log = logging.getLogger("aicut.llm")

_rejected: set[tuple[str, str]] = set()  # (model, reasoning_effort value) pairs the endpoint answered 400 to
_text_only: set[str] = set()  # chat models that refused a request with images (setting 对话模型能看图 = 自动)
_dropped: set[tuple[str, str]] = set()  # (model, parameter) the model refused (temperature on a reasoning model): left out from then on
_throttles: dict[str, "_Throttle"] = {}  # per model: how many requests may be on their way at once (see _Throttle)
_no_stream = False  # the endpoint refused stream=true once
_no_stream_responses = False  # the same for the /responses endpoint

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
    model = str(payload.get("model") or "")
    user = effort(cfg)
    e = raised(user, at_least) if at_least else user
    if force and user not in ("none", "disable"):   # a setting of the feature itself (commentary/tuning.py)
        e = force
    if e != user and (model, e) in _rejected:
        e = user
    if e and (model, e) not in _rejected:
        payload["reasoning_effort"] = e
    return payload


def is_rejection(status: int, body: str, payload: dict[str, Any]) -> bool:
    low = (body or "").lower()
    return (status in (400, 422) and "reasoning_effort" in payload
            and ("reasoning" in low or "thinking" in low))


def drop(payload: dict[str, Any], why: str = "") -> None:
    """The endpoint refused reasoning_effort: never send this value to this model again, and remove it from this
    request (another model may well take it: the chat and the vision model are asked separately)."""
    value = str(payload.pop("reasoning_effort", ""))
    if value:
        _rejected.add((str(payload.get("model") or ""), value))
        log.warning("LLM endpoint rejected reasoning_effort=%s for %s, sending requests without it: %s",
                    value, payload.get("model"), why[:200])


# --- models: who sees the images, how each one is told how much to think ---------------------------

THINK_STYLES = ("effort", "switch", "never")
_IMAGE_TYPES = ("image_url", "image", "input_image")


def _setting(cfg: Any, key: str) -> str:
    try:
        return str(cfg.get("llm", key) or "").strip()
    except (AttributeError, KeyError, StopIteration):   # no config at hand (tests), or an older schema
        return ""


def api_style(cfg: Any) -> str:
    """'chat' (POST /chat/completions) or 'responses' (POST /responses): the 接口类型 of the 大模型方案 in use."""
    return "responses" if _setting(cfg, "api_style").lower() == "responses" else "chat"


def vision_api_style(cfg: Any) -> str:
    """The 接口类型 of a 看图模型 that has an address of its own."""
    return "responses" if _setting(cfg, "vision_api_style").lower() == "responses" else "chat"


def has_images(messages: Any) -> bool:
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") in _IMAGE_TYPES for p in content):
            return True
    return False


def chat_vision(cfg: Any) -> str:
    v = _setting(cfg, "chat_vision").lower()
    return v if v in ("yes", "no") else "auto"


def vision_model(cfg: Any) -> str:
    """The model that is sent the requests with images when the chat model cannot see them ('' = none set)."""
    return _setting(cfg, "vision_model")


def text_only(cfg: Any, model: str) -> bool:
    """True when `model` must not be sent images: it is the chat model and 对话模型能看图 is 不能, or it refused a
    request with images before (setting 自动)."""
    if not model:
        return False
    if model in _text_only:
        return True
    return model == _setting(cfg, "chat_model") and chat_vision(cfg) == "no"


def think_style(cfg: Any, model: str) -> str:
    """How the thinking effort is told to `model`: 'effort' (reasoning_effort as it is), 'switch' (the model only has
    on and off: it thinks fully when nothing is sent, and next to nothing for any reasoning_effort — GLM behind the
    gateway), 'never' (nothing is sent)."""
    chat, vision = _setting(cfg, "chat_model"), vision_model(cfg)
    style = ""
    if model and model == chat:
        style = _setting(cfg, "chat_thinking_style").lower()
    elif model and model == vision:
        style = _setting(cfg, "vision_thinking_style").lower()
    if style in THINK_STYLES:
        return style
    return "switch" if "glm" in (model or "").lower() else "effort"


OFF = ("none", "disable")
LIGHT = "_aicut_light"   # private marker in a payload: a call that does not need a thinking model's full thinking (outline)
DEFAULT_THINK_BUDGET = 30   # minutes


def thinks_fully(cfg: Any, payload: dict[str, Any]) -> bool:
    """Whether a 'switch' model (GLM: only on and off) is left to think as much as it likes for this payload: the
    effort of the call (the 思考模式, or the setting of its kind in 一键解说) is 中 or 高, and the call is not marked
    LIGHT. Low / minimal / off = no thinking. Thinking is 10 to 50 times slower (renaming 40 picture descriptions: 30 s
    without, 15 to 20 minutes with; the outline: 50 s against 9 minutes), so it is for what gains from it (the storyline).
    Any other model (Gemini, Muse, ...) is never affected: its effort goes out as it is."""
    model, e = str(payload.get("model") or ""), str(payload.get("reasoning_effort") or "")
    if think_style(cfg, model) != "switch" or e not in ("medium", "high"):
        return False
    return not payload.get(LIGHT)


def think_budget(cfg: Any) -> float:
    """Minutes a thinking call of a 'switch' model may take before it is asked again without thinking (0 = no limit)."""
    try:
        raw = cfg.get("llm", "think_budget")   # 0 is a value (no limit): not read through _setting, which drops it
        return max(0.0, float(DEFAULT_THINK_BUDGET if raw in (None, "") else raw))
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        return float(DEFAULT_THINK_BUDGET)


def adapt(cfg: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as `payload["model"]` is to receive it (a copy): reasoning_effort translated by think_style, and
    left out where this model refused the value before. 'effort' models (Gemini, Muse, GPT) get it as it is. A 'switch'
    model gets nothing (= full thinking) where thinks_fully says so, else its reasoning_effort (low / minimal / none
    switch the thinking off; a LIGHT call at 中 / 高 is sent as low)."""
    out = dict(payload)
    model = str(out.get("model") or "")
    e = str(out.get("reasoning_effort") or "")
    full = thinks_fully(cfg, out)
    out.pop(LIGHT, None)
    for k in ("temperature", "top_p"):
        if (model, k) in _dropped:
            out.pop(k, None)
    if (model, "max_tokens") in _dropped and "max_tokens" in out:    # newer models: max_completion_tokens
        out["max_completion_tokens"] = out.pop("max_tokens")
    if e:
        style = think_style(cfg, model)
        if style == "never" or full or (model, e) in _rejected:
            out.pop("reasoning_effort", None)
        elif style == "switch" and e in ("medium", "high"):
            out["reasoning_effort"] = "low"
    return out

def quiet(cfg: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """A tiny call (connection test, keyword translation) that should not think: a 'switch' model thinks fully unless
    it is told not to, so it gets reasoning_effort=none; other models get nothing, as before."""
    model = str(payload.get("model") or "")
    if think_style(cfg, model) == "switch" and (model, "none") not in _rejected:
        payload["reasoning_effort"] = "none"
    return payload


@dataclass
class Target:
    model: str
    base: str | None = None   # None = the endpoint of the client at hand
    key: str | None = None
    routed: bool = False      # the request had images and was moved off a model that cannot see them
    error: str = ""
    style: str = "chat"       # the API of the endpoint: chat | responses


def vision_endpoint(cfg: Any) -> tuple[str | None, str | None]:
    """(base URL, key) of the 看图模型 when it is set apart from [llm] base_url / api_key; (None, None) = the same."""
    base, key = _setting(cfg, "vision_base_url").rstrip("/"), _setting(cfg, "vision_api_key")
    main = _setting(cfg, "base_url").rstrip("/")
    if (not base or base == main) and not key:
        return None, None
    return (base or main or None), (key or _setting(cfg, "api_key") or None)


def route(cfg: Any, payload: dict[str, Any]) -> Target:
    """Where a chat request goes: a request with images whose model cannot see them goes to the 看图模型; a request for
    the 看图模型 goes to its own endpoint when one is set."""
    model = str(payload.get("model") or "")
    routed = False
    if has_images(payload.get("messages")) and text_only(cfg, model):
        vision = vision_model(cfg)
        if not vision or vision == model:
            return Target(model, error=f"对话模型 {model} 不能看图，这一步要看图：请在 AI 设置 > 大模型 > 看图模型 "
                                       "填一个多模态模型（例如 rits/meta-models/Muse-Spark-Open-816B-A42B-NVFP4）")
        model, routed = vision, True
    base, key = vision_endpoint(cfg) if model and model == vision_model(cfg) else (None, None)
    return Target(model, base, key, routed, style=vision_api_style(cfg) if base is not None else api_style(cfg))


def refused_images(cfg: Any, payload: dict[str, Any], target: Target, resp: "Resp") -> bool:
    """Setting 自动: the chat model answered a request with images by a client error (GLM: 400 "render rejected the
    request"); worth asking the 看图模型 instead. Errors about tokens (context, max_tokens) are not about images."""
    if target.routed or chat_vision(cfg) != "auto" or resp.status_code not in (400, 415, 422):
        return False
    vision = vision_model(cfg)
    if not vision or vision == target.model or target.model != _setting(cfg, "chat_model"):
        return False
    low = (resp.text or "").lower()
    return has_images(payload.get("messages")) and "token" not in low and "rate" not in low


async def _post(client: httpx.AsyncClient, target: Target, body: dict[str, Any], stream: bool) -> "Resp":
    async def go(c: httpx.AsyncClient) -> "Resp":
        # chat: post_chat exactly as before (the tests replace it); responses: its own function
        return await post_responses(c, body, stream) if target.style == "responses" else await post_chat(c, body, stream)

    if target.base is None:
        return await go(client)
    async with httpx.AsyncClient(base_url=target.base, headers={"Authorization": f"Bearer {target.key or ''}"},
                                 timeout=client.timeout) as other:
        return await go(other)


async def _timed(cfg: Any, client: httpx.AsyncClient, target: Target, payload: dict[str, Any], body: dict[str, Any],
                 stream: bool) -> "Resp":
    """_post; a thinking call of a 'switch' model that is still silent after the 思考最长等待 (it sometimes thinks for 50
    minutes and more without an answer) is stopped and asked again without thinking."""
    minutes = think_budget(cfg) if thinks_fully(cfg, {**payload, "model": target.model}) else 0
    if not minutes:
        return await _post(client, target, body, stream)
    try:
        return await asyncio.wait_for(_post(client, target, body, stream), minutes * 60)
    except asyncio.TimeoutError:
        log.warning("%s was still thinking after %.1f min, asking again without thinking", target.model, minutes)
        return await _post(client, target, {**body, "reasoning_effort": "none"}, stream)


def is_rate_limit(text: str) -> bool:
    low = (text or "").lower()
    return "rate_limit" in low or "rate limit" in low or "too many requests" in low or "tokens per minute" in low


def is_token_rate_limit(text: str) -> bool:
    """A quota of tokens per minute (Azure: "exceeded token rate limit"): it refills within a minute, so the wait is long."""
    low = (text or "").lower()
    return is_rate_limit(low) and ("token" in low or "rate_limit_exceeded" in low)


def retry_hint(text: str) -> float | None:
    """Seconds the service asked to wait ("Please retry after 20 seconds"), None when it did not say."""
    m = re.search(r"retry[- ]after[^0-9]{0,12}(\d+(?:\.\d+)?)", text or "", re.I)
    return float(m.group(1)) if m else None


class _Throttle:
    """How many requests of one model may be on their way at once. 'max_parallel' of the plan sets the ceiling (0 = none); a
    rate limit halves what is allowed (a quota of tokens per minute is shared by all the requests of a stage), and every 8
    answers in a row allow one more again, up to the ceiling. Nothing here when nothing was limited: the requests go out as
    before."""

    def __init__(self, ceiling: int = 0):
        self.ceiling = ceiling
        self.limit: int | None = ceiling or None
        self.active = 0
        self.peak = 0      # the most requests that were on their way at once since the last rate limit
        self.ok = 0

    def hit(self) -> None:
        self.limit = max(1, (self.limit or max(self.peak, 2)) // 2)
        self.peak = 0
        self.ok = 0

    def success(self) -> None:
        self.ok += 1
        if self.limit is not None and self.ok >= 8:
            self.ok = 0
            self.limit += 1
            if self.limit >= (self.ceiling or 16):
                self.limit = self.ceiling or None


def _throttle(cfg: Any, model: str) -> "_Throttle":
    try:
        ceiling = max(0, int(float(cfg.get("llm", "max_parallel") or 0)))
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        ceiling = 0
    th = _throttles.get(model)
    if th is None or th.ceiling != ceiling:
        th = _throttles[model] = _Throttle(ceiling)
    return th


def refused_param(status: int, body: str, request: dict[str, Any]) -> str:
    """The optional parameter of `request` that the model answered 400 "Unsupported parameter" to ('' = none): temperature
    on a reasoning model, or max_tokens where max_completion_tokens is the name (Azure OpenAI)."""
    if status not in (400, 422):
        return ""
    low = (body or "").lower()
    for k in ("temperature", "top_p"):
        if k in request and f"'{k}'" in low and "unsupported" in low:
            return k
    if "max_tokens" in request and "max_completion_tokens" in low and ("unsupported" in low or "not supported" in low):
        return "max_tokens"
    return ""


def _record(cfg: Any, model: str, resp: "Resp") -> None:
    """The usage of an answer goes to the run in progress (usage.py)."""
    try:
        usage_lib.record(cfg, model, resp.json().get("usage"))
    except (ValueError, AttributeError, TypeError):   # an answer without JSON: nothing to count
        usage_lib.record(cfg, model, None)


async def send(cfg: Any, client: httpx.AsyncClient, payload: dict[str, Any], stream: bool = True) -> "Resp":
    """post_chat for the model that should answer this payload (route) with the thinking parameter it understands
    (adapt). A reasoning_effort this model refuses is remembered for it and the request asked again without; with
    对话模型能看图 = 自动, a chat model that refuses images is remembered as text-only and the request goes to the
    看图模型. `payload` itself is not changed, so the callers' own retries keep working on it."""
    resp: Resp | None = None
    for _ in range(5):
        target = route(cfg, payload)
        if target.error:
            return Resp(400, json.dumps({"error": {"message": target.error}}, ensure_ascii=False))
        body = adapt(cfg, {**payload, "model": target.model})
        if target.style == "chat" and stream and usage_lib.prices_set(cfg):
            body = {**body, "stream_options": {"include_usage": True}}    # a chat stream reports no usage unless asked
        th = _throttle(cfg, target.model)
        while th.limit is not None and th.active >= th.limit:
            await asyncio.sleep(0.25)
        th.active += 1
        th.peak = max(th.peak, th.active)
        try:
            resp = await _timed(cfg, client, target, payload, body, stream)
        finally:
            th.active -= 1
        if resp.status_code == 429:
            th.hit()
            log.warning("%s is rate limited, at most %d requests at once from now on: %s", target.model, th.limit, resp.text[:160])
        elif resp.status_code < 400:
            th.success()
        if resp.status_code < 400:
            _record(cfg, target.model, resp)
            return resp
        if is_rejection(resp.status_code, resp.text, body):
            _rejected.add((target.model, str(body.get("reasoning_effort"))))
            log.warning("LLM endpoint rejected reasoning_effort=%s for %s, sending requests without it: %s",
                        body.get("reasoning_effort"), target.model, resp.text[:200])
            continue
        bad = refused_param(resp.status_code, resp.text, body)
        if bad and (target.model, bad) not in _dropped:
            _dropped.add((target.model, bad))
            log.warning("%s does not take %s, sending requests without it: %s", target.model, bad, resp.text[:200])
            continue
        if refused_images(cfg, payload, target, resp):
            _text_only.add(target.model)
            log.warning("chat model %s refused a request with images (HTTP %s); images go to %s from now on: %s",
                        target.model, resp.status_code, vision_model(cfg), resp.text[:200])
            continue
        return resp
    return resp  # type: ignore[return-value]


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


class StreamError(RuntimeError):
    """The gateway sent an error inside the stream (after the 200): the upstream connection broke while the model was
    writing (litellm APIConnectionError / TransferEncodingError after minutes of thinking). `status` is the code it
    names (500 when none): post_chat turns it into a response of that status, which the callers retry like any 5xx."""

    def __init__(self, error: Any):
        super().__init__(f"大模型接口出错：{str(error)[:300]}")
        code = error.get("code") if isinstance(error, dict) else None
        self.status = int(code) if str(code).isdigit() and 400 <= int(code) <= 599 else 500
        blank = isinstance(error, dict) and not (error.get("message") or error.get("code"))
        if self.status == 500 and (is_rate_limit(str(error)) or blank):
            # "rate_limit_exceeded ... exceeded token rate limit" inside a 200 stream: wait, do not hammer. An error event with
            # no message and no code arrived in the same bursts (episode 4: dozens of them next to the named ones): a
            # congested deployment, not a broken request, so it is waited out the same way (4, 8, 16 s), with fewer requests at once
            self.status = 429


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
            raise StreamError(chunk["error"])
        if chunk.get("usage"):
            self.usage = chunk["usage"]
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
    usage: dict[str, Any] | None = None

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


def new_accumulator(style: str = "chat") -> Any:
    """The accumulator of the streamed answers of this API (feed(line) -> visible text, message(), finish_reason)."""
    if style == "responses":
        from .responses_api import ResponsesAccumulator
        return ResponsesAccumulator()
    return StreamAccumulator()


async def post_responses(client: httpx.AsyncClient, payload: dict[str, Any], stream: bool = True) -> Resp:
    """POST /responses for a Chat Completions payload (responses_api.to_responses); the result has the shape of a Chat
    Completions answer, with "usage" ("prompt_tokens" ...) in both the streamed and the plain case."""
    global _no_stream_responses
    from . import responses_api as R

    body = R.to_responses(payload)
    if stream and not _no_stream_responses:
        acc = R.ResponsesAccumulator()
        async with client.stream("POST", "/responses", json={**body, "stream": True}) as resp:
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")
                if resp.status_code in (400, 404, 422) and "stream" in text.lower() and "reasoning" not in text.lower():
                    _no_stream_responses = True
                    log.info("streaming not supported by the /responses endpoint, falling back: %s", text[:200])
                else:
                    return Resp(resp.status_code, text)
            elif "text/event-stream" not in resp.headers.get("content-type", "") and "json" in resp.headers.get("content-type", ""):
                text = (await resp.aread()).decode("utf-8", "replace")      # the server ignored stream=true
                try:
                    return Resp(200, "", R.from_responses(json.loads(text)))
                except StreamError as e:
                    return Resp(e.status, str(e))
                except ValueError:
                    return Resp(resp.status_code, text)
            else:
                try:
                    async for line in resp.aiter_lines():
                        acc.feed(line)
                except StreamError as e:   # a broken connection / a failed response is asked again by the caller
                    log.warning("LLM stream broke after the 200: %s", e)
                    return Resp(e.status, str(e))
                msg = acc.message()
                finish = acc.finish_reason or ("tool_calls" if msg.get("tool_calls") else "stop")
                return Resp(200, "", {"choices": [{"message": msg, "finish_reason": finish}], "usage": acc.usage or {}})
    r = await client.post("/responses", json=body)
    if r.status_code >= 400:
        return Resp(r.status_code, r.text)
    try:
        return Resp(200, "", R.from_responses(r.json()))
    except StreamError as e:
        return Resp(e.status, str(e))
    except ValueError:
        return Resp(502, r.text)


async def post_chat(client: httpx.AsyncClient, payload: dict[str, Any], stream: bool = True, style: str = "chat") -> Resp:
    """POST /chat/completions as a stream; the result has the shape of a non-streamed answer
    ({"choices": [{"message": {...}, "finish_reason": "stop"}]}). Raises httpx errors like client.post.
    stream=False: one plain request, whose answer also has "usage" (the streamed shape does not keep it).
    style "responses": POST /responses instead (post_responses), the answer in the same shape."""
    global _no_stream
    if style == "responses":
        return await post_responses(client, payload, stream)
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
                try:
                    async for line in resp.aiter_lines():
                        acc.feed(line)
                except StreamError as e:   # a broken upstream connection is not the end of the task: the caller asks again
                    log.warning("LLM stream broke after the 200: %s", e)
                    return Resp(e.status, str(e))
                return Resp(200, "", {"choices": [{"message": acc.message(), "finish_reason": acc.finish_reason}],
                                      **({"usage": acc.usage} if acc.usage else {})})
    r = await client.post("/chat/completions", json={k: v for k, v in payload.items() if k != "stream_options"})
    return Resp(r.status_code, r.text)
