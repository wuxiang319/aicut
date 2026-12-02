"""The quota of tokens per minute of the Azure deployment (gpt-6-luna: 125 000 tokens and 125 requests per minute).

Episode 4 was stopped twice in the stage that looks at the wordless pictures: six picture requests at once used up the quota,
Azure answered with an error event inside the 200 stream ("rate_limit_exceeded ... exceeded token rate limit", sometimes with
the message and the code empty), AICut took that for a server error, asked again two to six seconds later, three times, and
gave the batch up; with more than 3% of the batches lost the stage stops. Now such an error is a 429: the caller waits as long
as a quota needs (15, 30, 60 s ... or what the service asks), and the number of requests on their way at once is halved until
the answers come back."""
import asyncio
import json

import httpx
import pytest

from aicut_agent import llmcall
from aicut_agent.commentary import writer as W
from aicut_agent.config import Config

LUNA = "gpt-6-luna"
RATE = {"type": None, "code": "rate_limit_exceeded",
        "message": "Your requests to gpt-6-luna for gpt-6-luna in eastus have exceeded token rate limit.", "param": None}
BLANK = {"message": None, "code": None}


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_dropped", set())
    monkeypatch.setattr(llmcall, "_throttles", {})
    monkeypatch.setattr(llmcall, "_no_stream_responses", False)
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")


def luna_cfg(tmp_path, **more):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"profile": "llm2"},
              "llm2": {"base_url": "https://wx.example/openai/v1", "api_key": "k2", "api_style": "responses", "chat_model": LUNA,
                       "chat_vision": "yes", "thinking": "low", **more}})
    return c


# ---------------------------------------------------------------------------------------------- what the error means

def test_a_rate_limit_inside_a_200_stream_is_a_429():
    assert llmcall.StreamError(RATE).status == 429
    assert llmcall.StreamError({"code": "429", "message": "x"}).status == 429
    assert llmcall.StreamError({"code": None, "message": "Too many requests, slow down"}).status == 429
    assert llmcall.StreamError(BLANK).status == 429                      # nothing said, in the same bursts: congestion
    assert llmcall.StreamError({"code": "server_error", "message": "boom"}).status == 500
    assert llmcall.StreamError({"code": "503", "message": "x"}).status == 503


def test_what_is_a_token_quota_and_what_the_service_asks_for():
    assert llmcall.is_token_rate_limit(str(RATE)) and llmcall.is_token_rate_limit("rate_limit_exceeded")
    assert not llmcall.is_token_rate_limit("quota") and not llmcall.is_token_rate_limit("HTTP 500 boom")
    assert llmcall.is_rate_limit("Too Many Requests") and not llmcall.is_rate_limit("max_tokens is too large")
    assert llmcall.retry_hint("Please retry after 20 seconds.") == 20.0 and llmcall.retry_hint("Retry-After: 7") == 7.0
    assert llmcall.retry_hint("quota") is None


# ---------------------------------------------------------------------------------------------- the throttle

def test_a_rate_limit_halves_the_requests_at_once_and_answers_give_them_back():
    th = llmcall._Throttle()
    assert th.limit is None                                  # nothing limited: requests go out as before
    th.peak = 6
    th.hit()
    assert th.limit == 3
    th.hit()
    assert th.limit == 1
    th.hit()
    assert th.limit == 1                                     # never below one
    for _ in range(8):
        th.success()
    assert th.limit == 2
    for _ in range(8 * 40):
        th.success()
    assert th.limit is None                                  # back to unlimited


def test_the_ceiling_of_the_plan_is_kept():
    th = llmcall._Throttle(4)
    assert th.limit == 4
    th.hit()
    assert th.limit == 2
    for _ in range(8 * 5):
        th.success()
    assert th.limit == 4                                     # recovers up to the ceiling and stops there


def test_max_parallel_of_the_plan_limits_the_requests_on_their_way(tmp_path, monkeypatch):
    c = luna_cfg(tmp_path, max_parallel=2)
    seen = {"now": 0, "max": 0}

    async def post(client, payload, stream=True):
        seen["now"] += 1
        seen["max"] = max(seen["max"], seen["now"])
        await asyncio.sleep(0.02)
        seen["now"] -= 1
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(llmcall, "post_responses", post)

    async def run():
        await asyncio.gather(*(llmcall.send(c, None, {"model": LUNA, "messages": []}) for _ in range(8)))
    asyncio.run(run())
    assert seen["max"] == 2


def test_without_a_ceiling_nothing_waits_until_a_rate_limit_happens(tmp_path, monkeypatch):
    c = luna_cfg(tmp_path)
    seen = {"now": 0, "max": 0}
    answers = []

    async def post(client, payload, stream=True):
        seen["now"] += 1
        seen["max"] = max(seen["max"], seen["now"])
        await asyncio.sleep(0.02)
        seen["now"] -= 1
        answers.append(1)
        if len(answers) == 6:
            return llmcall.Resp(429, "rate_limit_exceeded: exceeded token rate limit")
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(llmcall, "post_responses", post)

    async def run():
        first = await asyncio.gather(*(llmcall.send(c, None, {"model": LUNA, "messages": []}) for _ in range(6)))
        return first
    first = asyncio.run(run())
    assert seen["max"] == 6 and sorted(r.status_code for r in first) == [200] * 5 + [429]
    assert llmcall._throttles[LUNA].limit == 3               # the next requests go out three at a time


# ---------------------------------------------------------------------------------------------- the whole path

class Gateway:
    """Over its quota for the first `limited` requests: an error event inside the stream, like the real one."""

    def __init__(self, limited, error=RATE):
        self.limited, self.error, self.n = limited, error, 0
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.n += 1
        body = json.loads(request.content)
        self.requests.append(body)
        if self.n <= self.limited:
            text = "data: " + json.dumps({"type": "error", "error": self.error}) + "\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())
        events = [{"type": "response.output_text.delta", "delta": '{"ok": true}'},
                  {"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 9, "output_tokens": 3}}}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=("".join(f"data: {json.dumps(e)}\n\n" for e in events)).encode())


def patch_gateway(monkeypatch, gw):
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(gw.handler)
            super().__init__(*a, **kw)
    monkeypatch.setattr(httpx, "AsyncClient", Patched)


def no_sleep(monkeypatch):
    slept = []
    real_sleep = asyncio.sleep

    async def fake(sec):
        slept.append(sec)
        await real_sleep(0)                  # still gives the other tasks their turn
    monkeypatch.setattr(W.asyncio, "sleep", fake)
    monkeypatch.setattr(llmcall.asyncio, "sleep", fake)
    return slept


def test_a_token_quota_is_waited_out_for_as_long_as_a_quota_needs(tmp_path, monkeypatch):
    gw = Gateway(limited=4)
    patch_gateway(monkeypatch, gw)
    slept = no_sleep(monkeypatch)
    w = W.Writer(luna_cfg(tmp_path))
    assert asyncio.run(w.ask_json("s", "u")) == {"ok": True}
    assert [s for s in slept if s >= 15] == [15.0, 30.0, 60.0, 60.0]       # not 2, 4, 6 seconds
    assert len(gw.requests) == 5                                           # four waits and the answer: a quota costs no retry


def test_the_service_can_say_how_long_to_wait(tmp_path, monkeypatch):
    gw = Gateway(limited=1, error={"code": "rate_limit_exceeded", "message": "exceeded token rate limit. Please retry after 40 seconds."})
    patch_gateway(monkeypatch, gw)
    slept = no_sleep(monkeypatch)
    assert asyncio.run(W.Writer(luna_cfg(tmp_path)).ask_json("s", "u")) == {"ok": True}
    assert [s for s in slept if s >= 15] == [41.0]


def test_a_blank_error_is_waited_out_like_a_busy_service(tmp_path, monkeypatch):
    gw = Gateway(limited=2, error=BLANK)
    patch_gateway(monkeypatch, gw)
    slept = no_sleep(monkeypatch)
    w = W.Writer(luna_cfg(tmp_path))
    assert asyncio.run(w.ask_json("s", "u")) == {"ok": True} and w.calls == 3
    assert [s for s in slept if s >= 4] == [4.0, 8.0]                        # the ordinary 429 waits


def test_an_ordinary_429_keeps_its_short_waits(tmp_path, monkeypatch):
    gw = Gateway(limited=3, error={"code": "429", "message": "quota"})
    patch_gateway(monkeypatch, gw)
    slept = no_sleep(monkeypatch)
    assert asyncio.run(W.Writer(luna_cfg(tmp_path)).ask_json("s", "u")) == {"ok": True}
    assert [s for s in slept if s >= 4] == [4.0, 8.0, 16.0]


def test_six_batches_at_once_get_through_a_quota_that_only_takes_two(tmp_path, monkeypatch):
    """The stage of episode 4: six requests at once, a quota for two. Every one of them must end with an answer."""
    gw = Gateway(limited=0)
    state = {"active": 0, "refused": 0}
    real = gw.handler

    def handler(request):
        if state["active"] >= 2:
            state["refused"] += 1
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=("data: " + json.dumps({"type": "error", "error": RATE}) + "\n\n").encode())
        return real(request)
    gw.handler = handler
    patch_gateway(monkeypatch, gw)
    slept = no_sleep(monkeypatch)
    c = luna_cfg(tmp_path)
    original = llmcall._post

    async def counted(client, target, body, stream):
        state["active"] += 1
        try:
            await asyncio.sleep(0)
            return await original(client, target, body, stream)
        finally:
            state["active"] -= 1
    monkeypatch.setattr(llmcall, "_post", counted)

    async def run():
        writers = [W.Writer(c) for _ in range(6)]
        return await asyncio.gather(*(w.ask_json("s", f"batch {i}") for i, w in enumerate(writers)))
    got = asyncio.run(run())
    assert got == [{"ok": True}] * 6
    assert state["refused"] > 0 and llmcall._throttles[LUNA].limit is not None        # it did hit the quota, and slowed down
