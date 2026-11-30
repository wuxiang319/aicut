"""Live check of the 大模型方案 2 (GPT-6 Luna over the Responses API) through the real gateway.

Skipped unless AICUT_LIVE_LLM=1. Reads the base URL, key and model of [llm2] from %APPDATA%\\aicut\\config.toml (nothing
is written, nothing is printed):  set AICUT_LIVE_LLM=1 && .venv\\Scripts\\python -m pytest tests\\test_responses_live.py"""
import asyncio
import os

import httpx
import pytest

from aicut_agent import agent, llmcall, pipelines
from aicut_agent.ai.llm import OpenAICompat
from aicut_agent.commentary import writer as W
from aicut_agent.config import Config

pytestmark = pytest.mark.skipif(os.environ.get("AICUT_LIVE_LLM") != "1", reason="live gateway test (AICUT_LIVE_LLM=1)")


def plan2(tmp_path):
    real = Config()
    if not real._data.get("llm2", {}).get("api_key"):
        pytest.skip("方案 2 is not configured in config.toml")
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"profile": "llm2"}, "llm2": {k: v for k, v in real._data["llm2"].items()}})
    return c


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_dropped", set())


def test_json_with_temperature_and_a_limit(tmp_path):
    w = W.Writer(plan2(tmp_path))
    got = asyncio.run(w.ask_json("只输出 JSON。", '把“甲、乙、丙”放进 {"names": [...]}', temperature=0.2, max_tokens=300))
    assert got == {"names": ["甲", "乙", "丙"]}


def test_a_picture(tmp_path):
    w = W.Writer(plan2(tmp_path))
    content = [{"type": "text", "text": '这张图主要是什么颜色？输出 {"color": "中文颜色名"}'}, pipelines._probe_image()]
    assert "红" in str(asyncio.run(w.ask_json("只输出 JSON。", content, vision=True, max_tokens=500)).get("color"))


def test_the_connection_test_call(tmp_path):
    async def run():
        async with OpenAICompat(plan2(tmp_path), "llm") as api:
            return await api.chat([{"role": "user", "content": "回复“好”"}], "gpt-6-luna", max_tokens=800, thinking=False)
    assert "好" in asyncio.run(run())


def test_the_assistant_calls_a_tool_and_reads_its_result(tmp_path):
    c = plan2(tmp_path)
    s = agent.ChatSession(c)
    tools = [{"type": "function", "function": {"name": "get_timeline", "description": "读取时间线",
                                               "parameters": {"type": "object", "properties": {"track": {"type": "integer"}}}}}]

    async def run():
        async with httpx.AsyncClient(base_url=c.get("llm", "base_url").rstrip("/"),
                                     headers={"Authorization": f"Bearer {c.get('llm', 'api_key')}"}, timeout=120) as client:
            async def ctx():
                return ""
            s._context = ctx
            s.messages.append({"role": "user", "content": "看看时间线第 0 轨有什么"})
            m = await s._llm(client, tools)
            assert m["tool_calls"] and m["tool_calls"][0]["function"]["name"] == "get_timeline" and s._finish == "tool_calls"
            s.messages.append({k: v for k, v in m.items() if v is not None})
            s.messages.append({"role": "tool", "tool_call_id": m["tool_calls"][0]["id"], "content": '{"clips": [{"name": "a.mp4"}]}'})
            return await s._llm(client, tools)
    final = asyncio.run(run())
    assert "a.mp4" in (final.get("content") or "")