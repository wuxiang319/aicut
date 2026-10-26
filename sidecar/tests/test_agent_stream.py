"""Offline tests: streamed chat completions are put back together, and messages sent while a
turn runs reach the model before its next step."""

import asyncio
import json

from aicut_agent import agent
from aicut_agent.config import Config


def sse(obj):
    return "data: " + json.dumps(obj)


def test_stream_accumulator_text_and_tool_calls():
    acc = agent.StreamAccumulator()
    lines = [
        sse({"choices": [{"delta": {"role": "assistant", "content": "好的，"}}]}),
        sse({"choices": [{"delta": {"content": "我来加标题。"}}]}),
        sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                     "function": {"name": "add_text", "arguments": "{\"te"}}]}}]}),
        sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "xt\": \"标题\"}"}}]}}]}),
        sse({"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "snapshot",
                                                                                           "arguments": "{}"}}]}}]}),
        ": keep-alive", "", "data: [DONE]",
    ]
    shown = "".join(acc.feed(x) for x in lines)
    msg = acc.message()
    assert shown == "好的，我来加标题。" and msg["content"] == shown and msg["role"] == "assistant"
    assert [c["function"]["name"] for c in msg["tool_calls"]] == ["add_text", "snapshot"]
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"text": "标题"}
    assert msg["tool_calls"][0]["id"] == "c1"


def test_stream_error_chunk_raises():
    acc = agent.StreamAccumulator()
    try:
        acc.feed(sse({"error": {"message": "quota"}}))
        assert False
    except RuntimeError as e:
        assert "quota" in str(e)


def test_message_while_running_is_queued_for_the_next_step(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "config.toml")
    s = agent.ChatSession(cfg)

    async def run():
        async def slow_turn(_text):
            await asyncio.sleep(0.05)

        s.task = asyncio.create_task(slow_turn("x"))
        s.start("标题改成红色")
        assert s._pending == ["标题改成红色"]
        assert s._take_pending() and "标题改成红色" in s.messages[-1]["content"] and not s._pending
        assert not s._take_pending()
        await s.task

    asyncio.run(run())
    queued = [e for e in s.events if e["type"] == "user"]
    assert queued and queued[0].get("queued")


def test_describe_error_is_never_empty():
    import httpx

    assert "没有回应" in agent.describe_error(httpx.ReadTimeout(""))
    assert "连不上" in agent.describe_error(httpx.ConnectError(""))
    assert agent.describe_error(RuntimeError("")) == "RuntimeError"
    assert agent.describe_error(RuntimeError("quota")) == "quota"


def test_hung_llm_request_is_retried(tmp_path, monkeypatch):
    """The gateway sometimes never answers (ReadTimeout after two minutes): ask again."""
    import httpx

    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    calls = []

    async def fake_context():
        return ""

    async def fake_once(client, payload, timeout):
        calls.append(timeout)
        if len(calls) < 3:
            raise httpx.ReadTimeout("")
        return {"role": "assistant", "content": "好了"}

    async def no_sleep(_):
        return None

    monkeypatch.setattr(s, "_context", fake_context)
    monkeypatch.setattr(s, "_llm_once", fake_once)
    monkeypatch.setattr(agent.asyncio, "sleep", no_sleep)
    msg = asyncio.run(s._llm(None, []))
    assert msg["content"] == "好了" and len(calls) == 3
    assert calls[0].read == 60 and calls[1].read == 90 and calls[2] is httpx.USE_CLIENT_DEFAULT
    assert [e["text"] for e in s.events if e["type"] == "status"] == ["大模型没有回应，重试 1/2…", "大模型没有回应，重试 2/2…"]


def test_llm_gives_up_after_the_last_attempt_and_after_text_was_shown(tmp_path, monkeypatch):
    import httpx
    import pytest

    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    n = []

    async def fake_context():
        return ""

    async def always_hung(client, payload, timeout):
        n.append(1)
        raise httpx.ReadTimeout("")

    async def hung_midway(client, payload, timeout):
        n.append(1)
        s._streamed = True  # some text already reached the panel: a retry would show it twice
        raise httpx.ReadTimeout("")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(s, "_context", fake_context)
    monkeypatch.setattr(agent.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(s, "_llm_once", always_hung)
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(s._llm(None, []))
    assert len(n) == 3
    n.clear()
    monkeypatch.setattr(s, "_llm_once", hung_midway)
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(s._llm(None, []))
    assert len(n) == 1
