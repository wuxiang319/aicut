"""ask_json and the model's thinking: the limit a caller names is for the answer, the thinking gets room on top, and an
answer that was cut off is asked again with more room."""
import asyncio

from aicut_agent import llmcall
from aicut_agent.commentary import writer as W
from aicut_agent.config import Config


class Fake:
    def __init__(self, answers):
        self.answers = list(answers)
        self.sent = []

    async def __call__(self, client, payload, stream=True):
        self.sent.append({"max_tokens": payload.get("max_tokens"), "effort": payload.get("reasoning_effort"),
                          "n": len(payload["messages"])})
        status, content, finish = self.answers.pop(0)
        if status != 200:
            return llmcall.Resp(status, content)
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": content}, "finish_reason": finish}]})


def writer(tmp_path, monkeypatch, answers, effort="high"):
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")
    cfg = Config(tmp_path / "none.toml")
    w = W.Writer(cfg)
    fake = Fake(answers)
    monkeypatch.setattr(llmcall, "post_chat", fake)
    monkeypatch.setattr(llmcall, "effort", lambda _c: effort)
    return w, fake


def test_thinking_gets_room_on_top_of_the_limit_of_the_caller(tmp_path, monkeypatch):
    w, fake = writer(tmp_path, monkeypatch, [(200, '{"a": 1}', "stop")])
    assert asyncio.run(w.ask_json("s", "u", max_tokens=6000, think="high")) == {"a": 1}
    assert fake.sent[0]["max_tokens"] == 6000 + W.THINK_ROOM["high"]


def test_no_thinking_no_extra_room(tmp_path, monkeypatch):
    w, fake = writer(tmp_path, monkeypatch, [(200, '{"a": 1}', "stop")], effort="none")
    asyncio.run(w.ask_json("s", "u", max_tokens=6000))
    assert fake.sent[0]["max_tokens"] == 6000


def test_an_answer_cut_off_by_the_limit_is_asked_again_with_more_room(tmp_path, monkeypatch):
    # a cut-off answer can hold a valid fragment (the events list): it must not pass for the answer
    w, fake = writer(tmp_path, monkeypatch, [(200, '{"lines": [{"events": ["E001"]', "length"), (200, '{"lines": []}', "stop")])
    assert asyncio.run(w.ask_json("s", "u", max_tokens=6000, think="high")) == {"lines": []}
    assert fake.sent[1]["max_tokens"] == 2 * fake.sent[0]["max_tokens"] and fake.sent[1]["n"] == fake.sent[0]["n"]


def test_a_json_that_does_not_parse_is_asked_again_with_more_room_and_the_hint(tmp_path, monkeypatch):
    w, fake = writer(tmp_path, monkeypatch, [(200, '{"lines": [{"text": "cut', "stop"), (200, '{"ok": true}', "stop")])
    assert asyncio.run(w.ask_json("s", "u", max_tokens=1000, think="high")) == {"ok": True}
    assert fake.sent[1]["max_tokens"] == 2 * fake.sent[0]["max_tokens"] and fake.sent[1]["n"] == 4


def test_a_model_with_a_smaller_limit_gets_the_callers_number(tmp_path, monkeypatch):
    w, fake = writer(tmp_path, monkeypatch, [(400, "max_tokens is too large: 8192", ""), (200, '{"a": 1}', "stop")])
    assert asyncio.run(w.ask_json("s", "u", max_tokens=6000, think="high")) == {"a": 1}
    assert [s["max_tokens"] for s in fake.sent] == [6000 + W.THINK_ROOM["high"], 6000]

# ---------------------------------------------------------------------------------------------- rate limits
def _no_sleep(monkeypatch):
    slept = []

    async def fake_sleep(sec):
        slept.append(sec)
    monkeypatch.setattr(W.asyncio, "sleep", fake_sleep)
    return slept


def test_a_rate_limit_is_waited_out_and_costs_no_retry(tmp_path, monkeypatch):
    slept = _no_sleep(monkeypatch)
    w, fake = writer(tmp_path, monkeypatch, [(429, "quota", ""), (429, "quota", ""), (429, "quota", ""),
                                             (500, "boom", ""), (500, "boom", ""), (200, '{"a": 1}', "stop")])
    assert asyncio.run(w.ask_json("s", "u", max_tokens=1000)) == {"a": 1}
    assert slept[:3] == [4.0, 8.0, 16.0] and len(fake.sent) == 6     # 3 waits for the limit, 2 failures, then the answer


def test_a_limit_that_does_not_end_gives_up(tmp_path, monkeypatch):
    _no_sleep(monkeypatch)
    w, fake = writer(tmp_path, monkeypatch, [(429, "quota", "")] * 10)
    import pytest
    with pytest.raises(W.LlmError):
        asyncio.run(w.ask_json("s", "u", max_tokens=1000))
    assert len(fake.sent) == W.RATE_RETRIES + 1 + 2     # the waits, then the usual retries
