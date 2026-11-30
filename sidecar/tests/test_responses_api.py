"""The Responses API (POST /responses, Azure OpenAI v1: gpt-6-luna) behind the Chat Completions shapes, and the two 大模型方案.

Conversions are unit tests; the integration tests run the real code paths (Writer.ask_json, OpenAICompat.chat, the AI
assistant's _llm, llmcall.send) against a fake gateway (httpx.MockTransport) that answers like the real one did when it
was measured: temperature is refused with HTTP 400, the effort levels are none / low / medium / high (no minimal), the
answer is a list of output items (reasoning, message, function_call) and the stream sends typed events."""
import asyncio
import json

import httpx
import pytest

from aicut_agent import agent, llmcall
from aicut_agent import responses_api as R
from aicut_agent.ai.llm import OpenAICompat
from aicut_agent.commentary import writer as W
from aicut_agent.config import PROFILES, SCHEMA, Config

LUNA = "gpt-6-luna"
GLM = "rits/zai-org/glm-5-3"
MUSE = "rits/meta-models/Muse-Spark-Open-816B-A42B-NVFP4"
IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_text_only", set())
    monkeypatch.setattr(llmcall, "_dropped", set())
    monkeypatch.setattr(llmcall, "_no_stream", False)
    monkeypatch.setattr(llmcall, "_no_stream_responses", False)
    monkeypatch.setenv("AICUT_LLM_API_KEY", "main-key")


def luna_cfg(tmp_path, **more):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"profile": "llm2"},
              "llm2": {"base_url": "https://wx.example/openai/v1", "api_key": "luna-key", "api_style": "responses",
                       "chat_model": LUNA, "chat_vision": "yes", "thinking": "low", **more}})
    return c


# ---------------------------------------------------------------------------------------------- conversions

def test_to_responses_messages_images_and_tool_history():
    payload = {"model": LUNA, "max_tokens": 4000, "reasoning_effort": "high", "temperature": 0.2, "messages": [
        {"role": "system", "content": "你是剪辑助手"},
        {"role": "user", "content": [{"type": "text", "text": "看这帧"}, IMG]},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
                                                               "function": {"name": "snapshot", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{\"path\": \"a.png\"}"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "继续"}]}
    b = R.to_responses(payload)
    assert b["model"] == LUNA and b["store"] is False and b["max_output_tokens"] == 4000
    assert b["reasoning"] == {"effort": "high"} and b["temperature"] == 0.2 and "stream" not in b
    assert b["input"] == [
        {"role": "system", "content": "你是剪辑助手"},
        {"role": "user", "content": [{"type": "input_text", "text": "看这帧"},
                                     {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]},
        {"type": "function_call", "call_id": "c1", "name": "snapshot", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{\"path\": \"a.png\"}"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "继续"}]


def test_to_responses_tools_limits_and_effort_levels():
    tools = [{"type": "function", "function": {"name": "get_timeline", "description": "读取时间线",
                                               "parameters": {"type": "object", "properties": {"track": {"type": "integer"}}}}}]
    b = R.to_responses({"model": LUNA, "messages": [{"role": "user", "content": "x"}], "tools": tools, "max_tokens": 3,
                        "tool_choice": {"type": "function", "function": {"name": "get_timeline"}}})
    assert b["tools"] == [{"type": "function", "name": "get_timeline", "description": "读取时间线",
                           "parameters": {"type": "object", "properties": {"track": {"type": "integer"}}}}]
    assert b["tool_choice"] == {"type": "function", "name": "get_timeline"}
    assert b["max_output_tokens"] == R.MIN_OUTPUT               # below the least the API takes
    assert "reasoning" not in b and "temperature" not in b
    for given, sent in (("minimal", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"), ("none", "none"),
                        ("disable", "none"), ("xhigh", "xhigh")):
        assert R.to_responses({"model": LUNA, "messages": [], "reasoning_effort": given})["reasoning"]["effort"] == sent
    assert R.to_responses({"model": LUNA, "messages": [], "max_completion_tokens": 900})["max_output_tokens"] == 900


def test_to_responses_drops_what_has_no_place_in_it():
    parts = [{"type": "text", "text": "a"}, {"type": "video_url", "video_url": {"url": "v"}}]
    b = R.to_responses({"model": LUNA, "messages": [{"role": "user", "content": parts}, {"role": "tool", "tool_call_id": "c", "content": {"a": 1}}]})
    assert b["input"][0] == {"role": "user", "content": [{"type": "input_text", "text": "a"}]}
    assert b["input"][1]["output"] == '{"a": 1}'


def test_from_responses_text_tool_calls_usage_and_status():
    msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "好"}]}
    usage = {"input_tokens": 15, "output_tokens": 45, "total_tokens": 60, "output_tokens_details": {"reasoning_tokens": 30}}
    d = R.from_responses({"status": "completed", "output": [{"type": "reasoning", "content": [], "encrypted_content": "x"}, msg], "usage": usage})
    assert d["choices"][0] == {"message": {"role": "assistant", "content": "好"}, "finish_reason": "stop"}
    assert d["usage"] == {"prompt_tokens": 15, "completion_tokens": 45, "total_tokens": 60,
                          "prompt_tokens_details": {"cached_tokens": 0}, "completion_tokens_details": {"reasoning_tokens": 30}}
    call = {"type": "function_call", "call_id": "call_1", "name": "get_timeline", "arguments": "{\"track\":0}"}
    d = R.from_responses({"status": "completed", "output": [call]})
    assert d["choices"][0]["message"] == {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "get_timeline", "arguments": "{\"track\":0}"}}]}
    assert d["choices"][0]["finish_reason"] == "tool_calls"
    cut = R.from_responses({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []})
    assert cut["choices"][0]["finish_reason"] == "length" and cut["choices"][0]["message"]["content"] is None


def test_a_failed_response_raises_with_its_status():
    with pytest.raises(llmcall.StreamError) as e:
        R.from_responses({"status": "failed", "error": {"code": "429", "message": "rate limited"}})
    assert e.value.status == 429
    with pytest.raises(llmcall.StreamError) as e:
        R.from_responses({"status": "failed", "error": {"code": "server_error", "message": "boom"}})
    assert e.value.status == 500


def sse(**d):
    return "data: " + json.dumps(d, ensure_ascii=False)


def test_accumulator_text_stream():
    acc = R.ResponsesAccumulator()
    lines = ["event: response.created", sse(type="response.created", response={}),
             sse(type="response.output_item.added", output_index=0, item={"type": "reasoning", "content": []}),
             sse(type="response.output_item.added", output_index=1, item={"type": "message", "content": []}),
             sse(type="response.output_text.delta", delta="一,二,"), "", sse(type="response.output_text.delta", delta="三"),
             sse(type="response.output_item.done", output_index=1, item={"type": "message", "content": [{"type": "output_text", "text": "一,二,三"}]}),
             sse(type="response.completed", response={"status": "completed", "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}}),
             "data: [DONE]"]
    shown = "".join(acc.feed(x) for x in lines)
    assert shown == "一,二,三" and acc.message() == {"role": "assistant", "content": "一,二,三"}
    assert acc.finish_reason == "stop" and acc.usage["prompt_tokens"] == 3


def test_accumulator_function_call_stream():
    acc = R.ResponsesAccumulator()
    lines = [sse(type="response.output_item.added", output_index=0,
                 item={"id": "fc_1", "type": "function_call", "call_id": "call_9", "name": "get_timeline", "arguments": ""}),
             sse(type="response.function_call_arguments.delta", output_index=0, delta="{\""),
             sse(type="response.function_call_arguments.delta", output_index=0, delta="track\":0}"),
             sse(type="response.function_call_arguments.done", output_index=0, arguments="{\"track\":0}"),
             sse(type="response.output_item.done", output_index=0,
                 item={"type": "function_call", "call_id": "call_9", "name": "get_timeline", "arguments": "{\"track\":0}"}),
             sse(type="response.completed", response={"status": "completed"})]
    assert "".join(acc.feed(x) for x in lines) == ""
    m = acc.message()
    assert m["content"] is None and m["tool_calls"] == [{"id": "call_9", "type": "function",
                                                         "function": {"name": "get_timeline", "arguments": "{\"track\":0}"}}]
    assert acc.finish_reason == "tool_calls"


def test_accumulator_text_that_only_arrives_in_the_done_item_and_errors():
    acc = R.ResponsesAccumulator()
    assert acc.feed(sse(type="response.output_item.done", output_index=0,
                        item={"type": "message", "content": [{"type": "output_text", "text": "整句"}]})) == "整句"
    assert acc.message()["content"] == "整句"
    with pytest.raises(llmcall.StreamError) as e:
        acc.feed(sse(type="response.failed", response={"error": {"code": "500", "message": "upstream broke"}}))
    assert e.value.status == 500
    with pytest.raises(llmcall.StreamError):
        acc.feed(sse(type="error", code="server_error", message="x"))


# ---------------------------------------------------------------------------------------------- fake gateway

class Gateway:
    """Answers POST /responses (and /chat/completions) like the real deployment did."""

    def __init__(self):
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.answers: list = []        # each: ("text", str) | ("call", name, args) | ("raw", Response) | ("stream_error",)
        self.refuse_stream = False
        self.refuse_temperature = True
        self.efforts = ("none", "low", "medium", "high", "xhigh", "max")

    def _output(self, answer):
        if answer[0] == "call":
            return [{"id": "fc_1", "type": "function_call", "status": "completed", "call_id": "call_abc", "name": answer[1], "arguments": answer[2]}]
        return [{"id": "rs_1", "type": "reasoning", "content": [], "encrypted_content": "x"},
                {"id": "msg_1", "type": "message", "status": "completed", "role": "assistant",
                 "content": [{"type": "output_text", "annotations": [], "text": answer[1]}]}]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.paths.append(request.url.path)
        if request.url.path.endswith("/chat/completions"):
            if "max_tokens" in body:
                return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. "
                                                                      "Use 'max_completion_tokens' instead.", "param": "max_tokens"}})
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "chat ok"}, "finish_reason": "stop"}]})
        if self.refuse_stream and body.get("stream"):
            return httpx.Response(400, json={"error": {"message": "stream is not supported for this deployment"}})
        if self.refuse_temperature and "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'temperature' is not supported with this model.",
                                                       "type": "invalid_request_error", "param": "temperature", "code": None}})
        effort = (body.get("reasoning") or {}).get("effort")
        if effort and effort not in self.efforts:
            return httpx.Response(400, json={"error": {"message": f"Unsupported value: '{effort}' is not supported", "param": "reasoning.effort"}})
        answer = self.answers.pop(0) if self.answers else ("text", json.dumps({"model": body["model"]}))
        if answer[0] == "raw":
            return answer[1]
        if body.get("stream"):
            if answer[0] == "stream_error":
                text = sse(type="response.output_text.delta", delta="想") + "\n\n" + sse(type="error", code="500", message="Response payload is not completed") + "\n\n"
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())
            events = []
            if answer[0] == "call":
                events += [sse(type="response.output_item.added", output_index=0, item={"type": "function_call", "call_id": "call_abc", "name": answer[1], "arguments": ""}),
                           sse(type="response.function_call_arguments.delta", output_index=0, delta=answer[2]),
                           sse(type="response.function_call_arguments.done", output_index=0, arguments=answer[2])]
            else:
                events += [sse(type="response.output_text.delta", delta=answer[1][:5]), sse(type="response.output_text.delta", delta=answer[1][5:])]
            events.append(sse(type="response.completed", response={"status": "completed", "usage": {"input_tokens": 9, "output_tokens": 3, "total_tokens": 12}}))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=("\n\n".join(events) + "\n\n").encode())
        return httpx.Response(200, json={"id": "resp_1", "status": "completed", "output": self._output(answer),
                                         "usage": {"input_tokens": 9, "output_tokens": 3, "total_tokens": 12, "output_tokens_details": {"reasoning_tokens": 1}}})


@pytest.fixture
def gw(monkeypatch):
    g = Gateway()
    transport = httpx.MockTransport(g.handler)
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *a, **kw):
            kw["transport"] = transport
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    return g


# ---------------------------------------------------------------------------------------------- post_responses

def _post(payload, stream=True):
    async def run():
        async with httpx.AsyncClient(base_url="https://wx.example/openai/v1") as c:
            return await llmcall.post_responses(c, payload, stream)
    return asyncio.run(run())


def test_post_responses_streamed_and_plain_give_the_same_shape(gw):
    payload = {"model": LUNA, "messages": [{"role": "user", "content": "x"}]}
    gw.answers = [("text", "一二三四五六七")]
    r = _post(payload, stream=True)
    assert r.status_code == 200 and r.json()["choices"][0] == {"message": {"role": "assistant", "content": "一二三四五六七"}, "finish_reason": "stop"}
    assert r.json()["usage"]["prompt_tokens"] == 9
    gw.answers = [("text", "一二三四五六七")]
    r = _post(payload, stream=False)
    assert r.json()["choices"][0]["message"]["content"] == "一二三四五六七" and r.json()["usage"]["completion_tokens_details"]["reasoning_tokens"] == 1
    assert gw.paths == ["/openai/v1/responses"] * 2 and gw.requests[0]["stream"] is True and "stream" not in gw.requests[1]


def test_post_responses_tool_call_stream(gw):
    gw.answers = [("call", "get_timeline", "{\"track\":0}")]
    r = _post({"model": LUNA, "messages": [{"role": "user", "content": "x"}]})
    c = r.json()["choices"][0]
    assert c["finish_reason"] == "tool_calls" and c["message"]["tool_calls"][0]["function"] == {"name": "get_timeline", "arguments": "{\"track\":0}"}


def test_post_responses_errors(gw):
    r = _post({"model": LUNA, "messages": [], "temperature": 0.2})
    assert r.status_code == 400 and "temperature" in r.text
    gw.answers = [("stream_error",)]
    r = _post({"model": LUNA, "messages": []})
    assert r.status_code == 500 and "not completed" in r.text            # asked again by the callers like any 5xx
    gw.answers = [("raw", httpx.Response(200, json={"status": "failed", "error": {"code": "429", "message": "slow down"}}))]
    assert _post({"model": LUNA, "messages": []}, stream=False).status_code == 429
    gw.answers = [("raw", httpx.Response(200, headers={"content-type": "application/json"},
                                         json={"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "整段"}]}]}))]
    assert _post({"model": LUNA, "messages": []}).json()["choices"][0]["message"]["content"] == "整段"    # the server ignored stream=true


def test_post_responses_falls_back_to_a_plain_request_when_streaming_is_refused(gw):
    gw.refuse_stream = True
    gw.answers = [("text", "整句")]
    first = _post({"model": LUNA, "messages": []})
    assert first.status_code == 200 and first.json()["choices"][0]["message"]["content"] == "整句" and llmcall._no_stream_responses is True
    second = _post({"model": LUNA, "messages": []})                 # remembered: not tried again
    assert second.status_code == 200 and [bool(r.get("stream")) for r in gw.requests] == [True, False, False]

# ---------------------------------------------------------------------------------------------- the plans

def test_the_defaults_are_the_old_behaviour(tmp_path):
    c = Config(tmp_path / "config.toml")
    assert c.active_llm() == "llm" and c.get("llm", "api_style") == "chat" and llmcall.api_style(c) == "chat"
    assert llmcall.vision_api_style(c) == "chat" and llmcall.api_style(None) == "chat"
    assert PROFILES == ("llm", "llm2", "llm3") and [s.id for s in SCHEMA][:3] == ["llm", "llm2", "llm3"]
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert "[llm]" in text and "[llm2]" in text and 'profile = "llm"' in text and 'api_style = "chat"' in text


def test_the_plan_in_use_answers_every_read_and_the_other_is_kept(tmp_path):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"chat_model": GLM, "base_url": "https://ibm.example/v1", "thinking": "low", "name": "GLM + Muse"},
              "llm2": {"chat_model": LUNA, "base_url": "https://wx.example/openai/v1", "api_style": "responses", "thinking": "high"}})
    assert c.get("llm", "chat_model") == GLM and c.get("llm", "thinking") == "low"          # plan 1 in use
    c.update({"llm": {"profile": "llm2"}})
    assert c.active_llm() == "llm2"
    assert (c.get("llm", "chat_model"), c.get("llm", "base_url"), c.get("llm", "thinking"), c.get("llm", "api_style")) == (
        LUNA, "https://wx.example/openai/v1", "high", "responses")
    assert c.get("llm", "profile") == "llm2" and c.get("llm", "name") == "GLM + Muse"       # the chooser and the name are the section's own
    assert c._data["llm"]["chat_model"] == GLM                                              # plan 1 is still there, untouched
    c.update({"llm": {"profile": "llm"}})
    assert c.get("llm", "chat_model") == GLM and c.get("llm", "api_style") == "chat"
    c.update({"llm": {"profile": "nonsense"}})
    assert c.active_llm() == "llm"                                                          # a bad value falls back to plan 1


def test_the_chooser_shows_the_plans_and_the_settings_page_has_both_sections(tmp_path):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"name": "GLM + Muse", "chat_model": GLM}, "llm2": {"name": "GPT-6 Luna", "chat_model": LUNA, "api_key": "secret-value"}})
    schema = c.schema()
    sections = {s["id"]: s for s in schema["sections"]}
    chooser = next(f for f in sections["llm"]["fields"] if f["key"] == "profile")
    assert chooser["type"] == "choice" and [(x["value"], x["label"]) for x in chooser["choices"]] == [
        ("llm", f"GLM + Muse · {GLM}"), ("llm2", f"GPT-6 Luna · {LUNA}"), ("llm3", "方案 3 · gpt-4o-mini")]
    assert "profile" not in {f["key"] for f in sections["llm2"]["fields"]} | {f["key"] for f in sections["llm3"]["fields"]}
    keys = [f["key"] for f in sections["llm"]["fields"] if f["key"] != "profile"]
    assert keys == [f["key"] for f in sections["llm2"]["fields"]] == [f["key"] for f in sections["llm3"]["fields"]]   # the same in all
    style = next(f for f in sections["llm2"]["fields"] if f["key"] == "api_style")
    assert [x["value"] for x in style["choices"]] == ["chat", "responses"]
    key_field = next(f for f in sections["llm2"]["fields"] if f["key"] == "api_key")
    assert key_field["has_value"] is True and "value" not in key_field and "secret-value" not in json.dumps(schema)


def test_the_environment_keys_of_the_two_plans_are_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_LLM2_API_KEY", "key-two")
    monkeypatch.setenv("AICUT_LLM_API_KEY", "key-one")
    c = Config(tmp_path / "config.toml")
    assert c.get("llm", "api_key") == "key-one"
    c.update({"llm": {"profile": "llm2"}})
    assert c.get("llm", "api_key") == "key-two"
    c.update({"llm2": {"api_key": "from-file"}})
    assert c.get("llm", "api_key") == "from-file"


def test_what_this_version_does_not_know_stays_in_the_file(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[llm]\nchat_model = "x"\nfuture_key = "keep me"\n\n[future_section]\nvalue = 3\nflag = true\n', encoding="utf-8")
    c = Config(p)
    c.update({"llm": {"thinking": "low"}})        # saves
    text = p.read_text(encoding="utf-8")
    assert 'future_key = "keep me"' in text and "[future_section]" in text and "value = 3" in text and "flag = true" in text
    again = Config(p)
    assert again.get("llm", "chat_model") == "x" and again._data["future_section"] == {"value": 3, "flag": True}


def test_route_gives_a_vision_model_with_its_own_address_its_own_api(tmp_path):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": "https://a.example/v1", "chat_model": GLM, "chat_vision": "no", "vision_model": MUSE,
                      "vision_base_url": "https://b.example/openai/v1", "vision_api_style": "responses"}})
    t = llmcall.route(c, {"model": GLM, "messages": [{"role": "user", "content": [IMG]}]})
    assert (t.model, t.base, t.style) == (MUSE, "https://b.example/openai/v1", "responses")
    assert llmcall.route(c, {"model": GLM, "messages": [{"role": "user", "content": "x"}]}).style == "chat"
    c.update({"llm": {"vision_base_url": "", "api_style": "responses"}})
    assert llmcall.route(c, {"model": GLM, "messages": [{"role": "user", "content": [IMG]}]}).style == "responses"   # the same address


# ---------------------------------------------------------------------------------------------- the code paths over /responses

def test_writer_reads_json_from_the_responses_api_and_learns_that_temperature_is_refused(tmp_path, gw):
    w = W.Writer(luna_cfg(tmp_path))
    assert asyncio.run(w.ask_json("s", "u", temperature=0.2, max_tokens=300)) == {"model": LUNA}
    assert asyncio.run(w.ask_json("s", "u", temperature=0.2, max_tokens=300)) == {"model": LUNA}
    assert ["temperature" in r for r in gw.requests] == [True, False, False]              # refused once, then left out
    assert all(p.endswith("/responses") for p in gw.paths)
    assert gw.requests[1]["max_output_tokens"] >= 300 and "max_tokens" not in gw.requests[1] and gw.requests[1]["store"] is False
    assert (LUNA, "temperature") in llmcall._dropped


def test_the_thinking_level_goes_as_reasoning_effort_and_minimal_as_low(tmp_path, gw):
    c = luna_cfg(tmp_path, thinking="minimal")
    w = W.Writer(c)
    gw.refuse_temperature = False
    asyncio.run(w.ask_json("s", "u"))
    asyncio.run(w.ask_json("s", "u", think=W.THINK_WRITE))                                  # 写作和规划 = high
    c.update({"llm2": {"thinking": "none"}})
    asyncio.run(w.ask_json("s", "u"))
    c.update({"llm2": {"thinking": "default"}})
    asyncio.run(w.ask_json("s", "u"))
    assert [(r.get("reasoning") or {}).get("effort") for r in gw.requests] == ["low", "high", "none", None]


def test_images_go_to_the_same_model_when_it_sees_them(tmp_path, gw):
    w = W.Writer(luna_cfg(tmp_path))
    asyncio.run(w.ask_json("s", [{"type": "text", "text": "看图"}, IMG], vision=True))
    sent = gw.requests[-1]["input"][1]["content"]
    assert sent == [{"type": "input_text", "text": "看图"}, {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]
    assert {r["model"] for r in gw.requests} == {LUNA}


def test_a_broken_stream_is_asked_again(tmp_path, gw, monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(W.asyncio, "sleep", no_sleep)
    gw.refuse_temperature = False
    gw.answers = [("stream_error",), ("text", '{"ok": true}')]
    w = W.Writer(luna_cfg(tmp_path))
    assert asyncio.run(w.ask_json("s", "u")) == {"ok": True} and w.calls == 2


def test_openai_compat_chat_over_responses(tmp_path, gw):
    async def run():
        async with OpenAICompat(luna_cfg(tmp_path), "llm") as api:
            return await api.chat([{"role": "user", "content": "回复“好”"}], LUNA, max_tokens=800, thinking=False, temperature=0)
    gw.answers = [("text", "好")]
    assert asyncio.run(run()) == "好"
    assert gw.paths[-1].endswith("/responses") and "temperature" not in gw.requests[-1] and gw.requests[-1]["max_output_tokens"] == 800


def test_chat_completions_of_azure_takes_max_completion_tokens(tmp_path, gw):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": "https://wx.example/openai/v1", "chat_model": LUNA, "chat_vision": "yes"}})      # api_style chat
    async def run():
        async with OpenAICompat(c, "llm") as api:
            return await api.chat([{"role": "user", "content": "x"}], LUNA, max_tokens=100)
    assert asyncio.run(run()) == "chat ok"
    assert [("max_tokens" in r, "max_completion_tokens" in r) for r in gw.requests] == [(True, False), (False, True)]
    assert all(p.endswith("/chat/completions") for p in gw.paths) and (LUNA, "max_tokens") in llmcall._dropped


# ---------------------------------------------------------------------------------------------- the AI assistant

def _session(cfg, monkeypatch, tool_images=()):
    s = agent.ChatSession(cfg)

    async def no_context():
        return ""

    async def specs():
        return [{"type": "function", "function": {"name": "snapshot", "description": "截帧", "parameters": {"type": "object"}}}]

    async def run_tool(name, args):
        return json.dumps({"path": "C:/x.png"}), list(tool_images), False

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(s, "_context", no_context)
    monkeypatch.setattr(agent, "tool_specs", specs)
    monkeypatch.setattr(s, "_run_tool", run_tool)
    monkeypatch.setattr(s, "_backup_before", nothing)
    monkeypatch.setattr(s, "save", lambda: None)
    return s


@pytest.mark.parametrize("stream", [True, False])
def test_assistant_tool_loop_over_responses(tmp_path, gw, monkeypatch, stream):
    c = luna_cfg(tmp_path, stream=stream)
    s = _session(c, monkeypatch, ["data:image/png;base64,AAAA"])
    gw.answers = [("call", "snapshot", "{}"), ("text", "画面里是红色。")]
    asyncio.run(s._turn("看看现在的画面"))
    assert [e["text"] for e in s.events if e["type"] == "assistant"] == ["画面里是红色。"]
    assert not any(e["type"] == "error" for e in s.events)
    first, second = gw.requests
    assert all(p.endswith("/responses") for p in gw.paths) and first["tools"][0]["name"] == "snapshot"
    kinds = [i.get("type") or i["role"] for i in second["input"]]
    assert kinds == ["system", "user", "function_call", "function_call_output", "user"]       # the screenshot comes back as a user message
    assert second["input"][3]["call_id"] == "call_abc" and second["input"][4]["content"][1]["type"] == "input_image"
    assert gw.requests[0].get("stream") is (True if stream else None)


def test_assistant_sends_no_temperature_and_a_reply_limit(tmp_path, gw, monkeypatch):
    s = _session(luna_cfg(tmp_path), monkeypatch)
    gw.answers = [("text", "你好")]
    asyncio.run(s._turn("你好"))
    assert gw.requests[0]["max_output_tokens"] == 16000 and "temperature" not in gw.requests[0]
    assert gw.requests[0]["reasoning"] == {"effort": "low"}


def test_none_of_the_glm_muse_logic_touches_gpt_6_luna(tmp_path, gw, monkeypatch):
    """GLM's on / off thinking, the 30-minute limit, the last try without thinking, the outline that does not think and the
    routing of pictures to a 看图模型 are for the models that need them: gpt-6-luna has levels and sees pictures."""
    c = luna_cfg(tmp_path)
    assert llmcall.think_style(c, LUNA) == "effort" and not llmcall.text_only(c, LUNA)
    assert not llmcall.thinks_fully(c, {"model": LUNA, "reasoning_effort": "high"})
    monkeypatch.setattr(llmcall, "think_budget", lambda _c: 0.0001)             # a limit that would trip at once
    gw.refuse_temperature = False
    gw.answers = [("text", "{}")]
    w = W.Writer(c)
    asyncio.run(w.ask_json("s", [IMG], think=W.THINK_WRITE, light=True, max_tokens=500))
    body = gw.requests[0]
    assert body["reasoning"] == {"effort": "high"}                               # light changes nothing for it
    assert body["max_output_tokens"] == 500 + W.THINK_ROOM["high"]               # room for the thinking, as for Gemini
    assert body["input"][1]["content"][0]["type"] == "input_image" and body["model"] == LUNA and len(gw.requests) == 1
    assert llmcall._no_stream_responses is False and not any(k.startswith("_aicut") for k in body)


def test_switching_the_plan_back_restores_glm_and_muse(tmp_path, gw):
    c = luna_cfg(tmp_path)
    c.update({"llm": {"chat_model": GLM, "vision_model": MUSE, "chat_vision": "no", "chat_thinking_style": "switch"}})   # plan 1
    assert c.get("llm", "chat_model") == LUNA and llmcall.api_style(c) == "responses"
    c.update({"llm": {"profile": "llm"}})
    assert (c.get("llm", "chat_model"), llmcall.api_style(c), llmcall.vision_model(c)) == (GLM, "chat", MUSE)
    assert llmcall.text_only(c, GLM) and llmcall.think_style(c, GLM) == "switch"
    assert llmcall.route(c, {"model": GLM, "messages": [{"role": "user", "content": [IMG]}]}).model == MUSE

def test_a_third_plan_for_gemini_is_kept_next_to_the_other_two(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_LLM3_API_KEY", "key-three")
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"chat_model": GLM, "profile": "llm3"}, "llm2": {"chat_model": LUNA, "api_style": "responses"},
              "llm3": {"name": "Gemini 3.7 Flash", "chat_model": "gemini-3.7-flash", "thinking": "low"}})
    assert c.active_llm() == "llm3" and c.get("llm", "chat_model") == "gemini-3.7-flash" and c.get("llm", "api_style") == "chat"
    assert c.get("llm", "api_key") == "key-three" and c.plan_label("llm3") == "Gemini 3.7 Flash · gemini-3.7-flash"
    assert llmcall.think_style(c, "gemini-3.7-flash") == "effort"
    for plan, model in (("llm", GLM), ("llm2", LUNA)):
        c.update({"llm": {"profile": plan}})
        assert c.get("llm", "chat_model") == model                                       # each plan keeps its own settings