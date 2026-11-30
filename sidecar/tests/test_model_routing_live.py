"""Live check of GLM (text) + Muse (images) through the real gateway of %APPDATA%\\aicut\\config.toml.

Skipped unless AICUT_LIVE_LLM=1. Uses the base URL and key of the real config, with the models set here, so the
user's own config is not changed:  set AICUT_LIVE_LLM=1 && .venv\\Scripts\\python -m pytest tests\\test_model_routing_live.py
Model names can be overridden with AICUT_LIVE_CHAT / AICUT_LIVE_VISION."""
import asyncio
import os

import pytest

from aicut_agent import llmcall, pipelines
from aicut_agent.ai.llm import OpenAICompat
from aicut_agent.commentary import writer as W
from aicut_agent.config import Config

pytestmark = pytest.mark.skipif(os.environ.get("AICUT_LIVE_LLM") != "1", reason="live gateway test (AICUT_LIVE_LLM=1)")

CHAT = os.environ.get("AICUT_LIVE_CHAT", "rits/zai-org/glm-5-3")
VISION = os.environ.get("AICUT_LIVE_VISION", "rits/meta-models/Muse-Spark-Open-816B-A42B-NVFP4")


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_text_only", set())


def live_cfg(tmp_path, **llm):
    real = Config()
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": real.get("llm", "base_url"), "api_key": real.get("llm", "api_key"),
                      "chat_model": CHAT, "vision_model": VISION, "timeout": 300, **llm}})
    return c


def test_text_goes_to_the_chat_model_and_returns_json(tmp_path):
    w = W.Writer(live_cfg(tmp_path, chat_vision="no"))
    got = asyncio.run(w.ask_json("只输出 JSON。", '把“甲、乙、丙”三个人名放进 {"names": [...]}', think=W.THINK_EVENTS,
                                 max_tokens=500))
    assert got == {"names": ["甲", "乙", "丙"]}


def test_an_image_call_goes_to_the_vision_model(tmp_path):
    w = W.Writer(live_cfg(tmp_path, chat_vision="no"))
    content = [{"type": "text", "text": '这张图主要是什么颜色？输出 {"color": "中文颜色名"}'}, pipelines._probe_image()]
    got = asyncio.run(w.ask_json("只输出 JSON。", content, max_tokens=1500))   # no vision=True: routed by content
    assert "红" in str(got.get("color"))


def test_auto_learns_that_the_chat_model_cannot_see(tmp_path):
    c = live_cfg(tmp_path, chat_vision="auto")
    w = W.Writer(c)
    content = [{"type": "text", "text": '这张图主要是什么颜色？输出 {"color": "中文颜色名"}'}, pipelines._probe_image()]
    got = asyncio.run(w.ask_json("只输出 JSON。", content, max_tokens=1500))
    assert "红" in str(got.get("color")) and llmcall.text_only(c, CHAT)


def test_the_connection_test_call_answers(tmp_path):
    async def run():
        async with OpenAICompat(live_cfg(tmp_path, chat_vision="no"), "llm") as api:
            return await api.chat([{"role": "user", "content": "回复“好”"}], CHAT, max_tokens=800, thinking=False)
    assert "好" in asyncio.run(run())
