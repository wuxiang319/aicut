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
