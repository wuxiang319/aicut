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


def test_chat_defaults_do_not_ask_and_do_not_limit(tmp_path):
    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    assert s.confirm_mode() == "never" and s.max_steps() == 0
    assert "直接执行" in s.system_prompt() and "discard_unsaved=true" in s.system_prompt()


def test_risky_mode_keeps_the_confirmation_prompt_out_of_autonomy(tmp_path):
    cfg = Config(tmp_path / "config.toml")
    cfg._data.setdefault("chat", {})["confirm"] = "risky"
    s = agent.ChatSession(cfg)
    assert s.confirm_mode() == "risky" and "直接执行" not in s.system_prompt()


def test_a_turn_can_use_more_than_thirty_tools_without_asking(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_LLM_API_KEY", "test")
    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    monkeypatch.setattr(s, "save", lambda: None)
    calls = {"llm": 0, "tools": 0, "asked": 0}

    async def fake_llm(client, tools):
        calls["llm"] += 1
        if calls["llm"] <= 45:  # more than the old limit of 30
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{calls['llm']}", "type": "function",
                 "function": {"name": "remove_clip", "arguments": "{\"clip_uuid\": \"x\"}"}}]}
        return {"role": "assistant", "content": "全部做完了"}

    async def fake_tool(name, args):
        calls["tools"] += 1
        return "{\"ok\": true}", [], False

    async def fake_ask(*a, **k):
        calls["asked"] += 1
        return True

    monkeypatch.setattr(s, "_llm", fake_llm)
    monkeypatch.setattr(s, "_run_tool", fake_tool)
    monkeypatch.setattr(s, "_ask", fake_ask)
    asyncio.run(s._turn("把没用的片段都删掉"))
    assert calls == {"llm": 46, "tools": 45, "asked": 0}  # remove_clip normally needs a confirmation
    assert [e["text"] for e in s.events if e["type"] == "assistant"] == ["全部做完了"]
    assert s.events[-1]["type"] == "done"


def test_max_steps_setting_still_works_and_risky_mode_asks(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "config.toml")
    monkeypatch.setenv("AICUT_LLM_API_KEY", "test")
    cfg._data.setdefault("chat", {}).update({"confirm": "risky", "max_steps": 3})
    s = agent.ChatSession(cfg)
    monkeypatch.setattr(s, "save", lambda: None)
    asked = []

    async def fake_llm(client, tools):
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{len(s.messages)}", "type": "function",
             "function": {"name": "remove_clip", "arguments": "{\"clip_uuid\": \"x\"}"}}]}

    async def fake_tool(name, args):
        return "{}", [], False

    async def fake_ask(question, name, args):
        asked.append(name)
        return True

    monkeypatch.setattr(s, "_llm", fake_llm)
    monkeypatch.setattr(s, "_run_tool", fake_tool)
    monkeypatch.setattr(s, "_ask", fake_ask)
    asyncio.run(s._turn("删"))
    assert asked == ["remove_clip"] * 3
    assert "单轮最多 3 步" in [e["text"] for e in s.events if e["type"] == "assistant"][-1]


def test_old_tool_results_are_shortened_but_the_newest_stay_whole(tmp_path):
    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    big = "x" * 5000
    s.messages = [{"role": "tool", "tool_call_id": f"c{i}", "content": big} for i in range(30)]
    s._compact_old_results()
    lengths = [len(m["content"]) for m in s.messages]
    assert all(n < 700 for n in lengths[:10]) and all(n == 5000 for n in lengths[10:])
    s._compact_old_results()  # a second pass changes nothing
    assert [len(m["content"]) for m in s.messages] == lengths


def test_project_is_backed_up_before_it_is_replaced(tmp_path, monkeypatch):
    import aicut_agent.mcp_server as mcp_server

    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    saved = []

    async def fake_call(method, params=None):
        if method == "project.info":
            return {"modified": True}
        saved.append((method, params))
        return {}

    monkeypatch.setattr(mcp_server, "_call", fake_call)
    asyncio.run(s._backup_before("new_project", {"discard_unsaved": True}))
    assert len(saved) == 1 and saved[0][0] == "project.save"
    assert saved[0][1]["path"].startswith(str(tmp_path / "aicut" / "backups")) and saved[0][1]["path"].endswith(".mlt")
    saved.clear()
    asyncio.run(s._backup_before("new_project", {}))  # nothing would be lost
    asyncio.run(s._backup_before("add_media", {"discard_unsaved": True}))  # does not replace the project
    assert saved == []


def _turn_session(tmp_path, monkeypatch, answers):
    monkeypatch.setenv("AICUT_LLM_API_KEY", "test")
    s = agent.ChatSession(Config(tmp_path / "config.toml"))
    monkeypatch.setattr(s, "save", lambda: None)
    seen = {"requests": []}
    it = iter(answers)

    async def fake_llm(client, tools):
        seen["requests"].append([dict(m) for m in s.messages])
        return next(it)

    async def fake_tool(name, args):
        return "{}", [], False

    async def no_sleep(_):
        return None

    monkeypatch.setattr(s, "_llm", fake_llm)
    monkeypatch.setattr(s, "_run_tool", fake_tool)
    monkeypatch.setattr(agent.asyncio, "sleep", no_sleep)
    return s, seen


EMPTY = {"role": "assistant", "content": None, "provider_specific_fields": {"thought_signatures": ["x"]}}


def test_an_empty_model_answer_is_retried_and_never_kept(tmp_path, monkeypatch):
    call = {"id": "c1", "type": "function", "function": {"name": "get_timeline", "arguments": "{}"}}
    s, seen = _turn_session(tmp_path, monkeypatch, [
        EMPTY, EMPTY, {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "assistant", "content": "已经处理好了"}])
    asyncio.run(s._turn("把人名打码"))
    assert [e["text"] for e in s.events if e["type"] == "assistant"] == ["已经处理好了"]
    assert not [e for e in s.events if e["type"] == "error"] and s.events[-1]["type"] == "done"
    assert [e["text"] for e in s.events if e["type"] == "status" and "空回复" in e["text"]] == [
        "大模型返回了空回复，重试 1/2…", "大模型返回了空回复，重试 2/2…"]
    # no empty assistant message in the history, and the second retry carries a nudge
    assert all(m["role"] != "assistant" or m.get("content") or m.get("tool_calls") for m in s.messages)
    assert any(m["role"] == "user" and "回复是空的" in str(m["content"]) for m in seen["requests"][2])
    assert not any("回复是空的" in str(m["content"]) for m in seen["requests"][1])


def test_three_empty_answers_in_a_row_are_reported_not_swallowed(tmp_path, monkeypatch):
    s, _ = _turn_session(tmp_path, monkeypatch, [EMPTY, EMPTY, EMPTY])
    asyncio.run(s._turn("继续"))
    errors = [e["text"] for e in s.events if e["type"] == "error"]
    assert len(errors) == 1 and "连续 3 次没有给出任何内容" in errors[0]
    assert s.events[-1]["type"] == "done"
    assert all(m["role"] != "assistant" or m.get("content") or m.get("tool_calls") for m in s.messages)


def test_empty_answers_saved_by_older_versions_are_dropped_before_asking(tmp_path, monkeypatch):
    s, seen = _turn_session(tmp_path, monkeypatch, [{"role": "assistant", "content": "好"}])
    s.messages = [{"role": "user", "content": "a"}, dict(EMPTY), {"role": "user", "content": "继续"}, dict(EMPTY)]
    asyncio.run(s._turn("？？"))
    assert [m["role"] for m in seen["requests"][0]] == ["user", "user", "user"]
