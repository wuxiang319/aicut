"""A text-only chat model (GLM) next to a multimodal 看图模型 (Muse): which model each request goes to, how the thinking
setting is told to each model, and the AI assistant's screenshots for a chat model that cannot see them.

The integration tests run the real code paths (Writer.ask_json, OpenAICompat.chat, the assistant's turn, llmcall's
streaming) against a fake OpenAI-compatible gateway (httpx.MockTransport) that behaves like the IBM services gateway measured while writing this:
GLM answers any request with images by HTTP 400 "render rejected the request", thinks fully when no
reasoning_effort is sent, and Muse sees images."""
import asyncio
import json

import httpx
import pytest

from aicut_agent import agent, llmcall
from aicut_agent.ai.llm import OpenAICompat
from aicut_agent.commentary import writer as W
from aicut_agent.config import SCHEMA, Config

GLM = "rits/zai-org/glm-5-3"
MUSE = "rits/meta-models/Muse-Spark-Open-816B-A42B-NVFP4"
IMG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """The module remembers refusals for the life of the process; every test starts clean."""
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_text_only", set())
    monkeypatch.setattr(llmcall, "_no_stream", False)
    monkeypatch.setenv("AICUT_LLM_API_KEY", "main-key")


def cfg_of(tmp_path, **llm):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": "https://gw.example/v1", **llm}})
    return c


def glm_muse(tmp_path, **more):
    return cfg_of(tmp_path, chat_model=GLM, vision_model=MUSE, chat_vision="no", **more)


# ---------------------------------------------------------------------------------------------- fake gateway

class Gateway:
    def __init__(self):
        self.requests: list[dict] = []
        self.scripts: dict[str, list[dict]] = {}   # model -> assistant messages to answer, in order
        self.reject_effort: set[str] = set()        # models that answer 400 to reasoning_effort

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model, images = body["model"], llmcall.has_images(body["messages"])
        self.requests.append({"model": model, "host": request.url.host, "auth": request.headers.get("authorization"),
                              "effort": body.get("reasoning_effort"), "images": images, "body": body})
        if "glm" in model and images:
            return httpx.Response(400, json={"error": {"message": "litellm.BadRequestError: Hosted_vllmException - "
                                                                  "render rejected the request: HTTP 400"}})
        if model in self.reject_effort and "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "reasoning_effort is not supported by this model"}})
        script = self.scripts.get(model)
        msg = script.pop(0) if script else {"content": json.dumps({"model": model}, ensure_ascii=False)}
        msg = {"role": "assistant", **msg}
        if body.get("stream"):
            chunk = {"choices": [{"delta": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}]}
            if msg.get("tool_calls"):
                chunk["choices"][0]["delta"] = {**msg, "tool_calls": [{"index": i, **c} for i, c in
                                                                      enumerate(msg["tool_calls"])]}
            text = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())
        return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "stop"}], "usage": {}})

    def to(self, model):
        return [r for r in self.requests if r["model"] == model]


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


# ---------------------------------------------------------------------------------------------- settings

def test_the_settings_exist_and_default_to_the_old_behaviour(tmp_path):
    llm = {f.key: f for f in next(s for s in SCHEMA if s.id == "llm").fields}
    for key in ("chat_vision", "chat_thinking_style", "vision_model", "vision_base_url", "vision_api_key",
                "vision_thinking_style"):
        assert key in llm
    assert llm["vision_api_key"].type == "secret" and "AICUT_VISION_API_KEY" in llm["vision_api_key"].env
    c = Config(tmp_path / "config.toml")
    assert c.get("llm", "chat_vision") == "auto" and c.get("llm", "chat_thinking_style") == "auto"
    assert not llmcall.text_only(c, c.get("llm", "chat_model"))          # an image-capable chat model, as before
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert 'chat_vision = "auto"' in text and 'vision_api_key = ""' in text


def test_has_images():
    assert llmcall.has_images([{"role": "user", "content": [{"type": "text", "text": "x"}, IMG]}])
    assert not llmcall.has_images([{"role": "user", "content": "x"}, {"role": "user", "content": [{"type": "text"}]}])
    assert not llmcall.has_images([{"role": "user", "content": [{"type": "video_url", "video_url": {"url": "u"}}]}])
    assert not llmcall.has_images(None)


def test_think_style(tmp_path):
    c = glm_muse(tmp_path)
    assert llmcall.think_style(c, GLM) == "switch"          # auto: GLM only has on / off
    assert llmcall.think_style(c, MUSE) == "effort"
    assert llmcall.think_style(c, "nvidia/nemotron") == "effort"
    assert llmcall.think_style(None, GLM) == "switch"
    c.update({"llm": {"chat_thinking_style": "effort", "vision_thinking_style": "never"}})
    assert llmcall.think_style(c, GLM) == "effort" and llmcall.think_style(c, MUSE) == "never"


def test_adapt_translates_the_effort_for_each_model(tmp_path):
    c = glm_muse(tmp_path)
    for e, sent in (("high", None), ("medium", None), ("low", "low"), ("minimal", "minimal"), ("none", "none"),
                    ("disable", "disable")):
        assert llmcall.adapt(c, {"model": GLM, "reasoning_effort": e}).get("reasoning_effort") == sent
        assert llmcall.adapt(c, {"model": MUSE, "reasoning_effort": e})["reasoning_effort"] == e
    p = {"model": GLM, "reasoning_effort": "high"}
    assert llmcall.adapt(c, p) is not p and p["reasoning_effort"] == "high"     # a copy: the caller's payload stays
    c.update({"llm": {"vision_thinking_style": "never"}})
    assert "reasoning_effort" not in llmcall.adapt(c, {"model": MUSE, "reasoning_effort": "low"})


def test_a_refused_effort_is_remembered_per_model(tmp_path):
    c = glm_muse(tmp_path)
    llmcall.drop({"model": MUSE, "reasoning_effort": "low"})
    assert "reasoning_effort" not in llmcall.adapt(c, {"model": MUSE, "reasoning_effort": "low"})
    assert llmcall.adapt(c, {"model": GLM, "reasoning_effort": "low"})["reasoning_effort"] == "low"   # low = off
    c.update({"llm": {"thinking": "low"}})
    assert "reasoning_effort" not in llmcall.apply(c, {"model": MUSE})  # thinking=low, refused by Muse
    assert llmcall.apply(c, {"model": GLM})["reasoning_effort"] == "low"


def test_quiet_turns_off_a_model_that_thinks_unless_told_not_to(tmp_path):
    c = glm_muse(tmp_path)
    assert llmcall.quiet(c, {"model": GLM})["reasoning_effort"] == "none"
    assert "reasoning_effort" not in llmcall.quiet(c, {"model": MUSE})
    assert "reasoning_effort" not in llmcall.quiet(c, {"model": "gpt-4o-mini"})


def test_route(tmp_path):
    with_img = [{"role": "user", "content": [IMG]}]
    text = [{"role": "user", "content": "x"}]
    c = glm_muse(tmp_path)
    assert llmcall.route(c, {"model": GLM, "messages": text}) == llmcall.Target(GLM)
    t = llmcall.route(c, {"model": GLM, "messages": with_img})
    assert (t.model, t.routed, t.base) == (MUSE, True, None)
    assert llmcall.route(c, {"model": MUSE, "messages": with_img}) == llmcall.Target(MUSE)
    assert llmcall.route(c, {"model": "nvidia/nemotron", "messages": with_img}).model == "nvidia/nemotron"
    c.update({"llm": {"chat_vision": "yes"}})
    assert llmcall.route(c, {"model": GLM, "messages": with_img}).model == GLM
    c.update({"llm": {"chat_vision": "no", "vision_model": ""}})
    assert "看图模型" in llmcall.route(c, {"model": GLM, "messages": with_img}).error


def test_vision_endpoint(tmp_path):
    c = glm_muse(tmp_path)
    assert llmcall.vision_endpoint(c) == (None, None)
    c.update({"llm": {"vision_base_url": "https://gw.example/v1/"}})
    assert llmcall.vision_endpoint(c) == (None, None)                    # the same address: the same client
    c.update({"llm": {"vision_base_url": "https://vision.example/v1"}})
    assert llmcall.vision_endpoint(c) == ("https://vision.example/v1", "main-key")
    c.update({"llm": {"vision_api_key": "vkey"}})
    assert llmcall.vision_endpoint(c) == ("https://vision.example/v1", "vkey")
    t = llmcall.route(c, {"model": GLM, "messages": [{"role": "user", "content": [IMG]}]})
    assert (t.model, t.base, t.key) == (MUSE, "https://vision.example/v1", "vkey")
    c.update({"llm": {"vision_base_url": ""}})
    assert llmcall.vision_endpoint(c) == ("https://gw.example/v1", "vkey")   # same address, another key


# ---------------------------------------------------------------------------------------------- commentary writer

def test_writer_text_goes_to_glm_and_it_thinks_only_when_the_call_asks_for_high(tmp_path, gw):
    w = W.Writer(glm_muse(tmp_path))
    assert asyncio.run(w.ask_json("s", "写大纲", think=W.THINK_WRITE)) == {"model": GLM}      # 写作和规划 = high
    assert asyncio.run(w.ask_json("s", "事件链", think=W.THINK_EVENTS)) == {"model": GLM}     # 事件链 = low
    first, second = gw.to(GLM)
    assert first["effort"] is None and "reasoning_effort" not in first["body"]               # high: nothing sent = thinks
    assert second["effort"] == "low"                                                         # 事件链 = low: GLM does not think
    assert not any(llmcall.LIGHT in r["body"] for r in gw.requests)                          # the private marker never leaves
    assert not gw.to(MUSE)


def test_writer_image_calls_go_to_the_vision_model_and_glm_never_sees_an_image(tmp_path, gw):
    w = W.Writer(glm_muse(tmp_path))
    content = [{"type": "text", "text": "这一帧里是谁"}, IMG]
    assert asyncio.run(w.ask_json("s", content, vision=True)) == {"model": MUSE}
    assert asyncio.run(w.ask_json("s", content)) == {"model": MUSE}     # images but no vision=True (subocr, playscene)
    assert asyncio.run(w.ask_json("s", "纯文字")) == {"model": GLM}
    assert len(gw.to(MUSE)) == 2 and all(r["images"] for r in gw.to(MUSE))
    assert [r["images"] for r in gw.to(GLM)] == [False]


def test_auto_learns_that_the_chat_model_cannot_see_images(tmp_path, gw):
    c = cfg_of(tmp_path, chat_model=GLM, vision_model=MUSE)          # 对话模型能看图 = 自动
    w = W.Writer(c)
    content = [{"type": "text", "text": "看图"}, IMG]
    assert asyncio.run(w.ask_json("s", content)) == {"model": MUSE}
    assert asyncio.run(w.ask_json("s", content)) == {"model": MUSE}
    assert [r["images"] for r in gw.to(GLM)] == [True]                  # refused once, then never asked again
    assert len(gw.to(MUSE)) == 2 and llmcall.text_only(c, GLM)


def test_auto_without_a_vision_model_reports_the_refusal(tmp_path, gw):
    w = W.Writer(cfg_of(tmp_path, chat_model=GLM))
    with pytest.raises(W.LlmError, match="HTTP 400"):
        asyncio.run(w.ask_json("s", [IMG]))
    assert len(gw.requests) == 1


def test_no_vision_model_set_is_a_clear_error_without_a_request(tmp_path, gw):
    w = W.Writer(cfg_of(tmp_path, chat_model=GLM, chat_vision="no"))
    with pytest.raises(W.LlmError, match="看图模型"):
        asyncio.run(w.ask_json("s", [IMG]))
    assert not gw.requests


def test_the_vision_model_on_its_own_endpoint(tmp_path, gw):
    c = glm_muse(tmp_path, vision_base_url="https://vision.example/v1", vision_api_key="vkey")
    w = W.Writer(c)
    asyncio.run(w.ask_json("s", [IMG], vision=True))
    asyncio.run(w.ask_json("s", [IMG]))
    asyncio.run(w.ask_json("s", "文字"))
    assert {(r["model"], r["host"], r["auth"]) for r in gw.requests} == {
        (MUSE, "vision.example", "Bearer vkey"), (GLM, "gw.example", "Bearer main-key")}


def test_an_effort_refused_by_the_vision_model_is_left_out_only_for_it(tmp_path, gw):
    c = glm_muse(tmp_path, thinking="low")
    gw.reject_effort.add(MUSE)
    w = W.Writer(c)
    assert asyncio.run(w.ask_json("s", [IMG], vision=True)) == {"model": MUSE}
    assert asyncio.run(w.ask_json("s", [IMG], vision=True)) == {"model": MUSE}
    assert asyncio.run(w.ask_json("s", "文字")) == {"model": GLM}
    assert [r["effort"] for r in gw.to(MUSE)] == ["low", None, None]     # refused once, then left out
    assert [r["effort"] for r in gw.to(GLM)] == ["low"]                   # a call without a kind, thinking low: GLM off


def test_the_connection_test_style_call_tells_glm_not_to_think(tmp_path, gw):
    async def run():
        async with OpenAICompat(glm_muse(tmp_path), "llm") as api:
            return await api.chat([{"role": "user", "content": "回复“好”"}], GLM, max_tokens=800, thinking=False)
    assert json.loads(asyncio.run(run())) == {"model": GLM}
    assert gw.requests[0]["effort"] == "none"


def test_openai_compat_routes_images(tmp_path, gw):
    async def run():
        async with OpenAICompat(glm_muse(tmp_path), "llm") as api:
            return await api.chat([{"role": "user", "content": [IMG]}], GLM)
    assert json.loads(asyncio.run(run())) == {"model": MUSE}


def test_the_probe_image_is_a_png():
    import base64
    from aicut_agent import pipelines
    url = pipelines._probe_image()["image_url"]["url"]
    assert base64.b64decode(url.split(",", 1)[1]).startswith(b"\x89PNG\r\n\x1a\n")


# ---------------------------------------------------------------------------------------------- AI assistant

def _session(cfg, monkeypatch, tool_images):
    s = agent.ChatSession(cfg)

    async def no_context():
        return ""

    async def specs():
        return [{"type": "function", "function": {"name": "snapshot", "parameters": {"type": "object"}}}]

    async def run_tool(name, args):
        return json.dumps({"path": "C:/x.png"}), tool_images, False

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(s, "_context", no_context)
    monkeypatch.setattr(agent, "tool_specs", specs)
    monkeypatch.setattr(s, "_run_tool", run_tool)
    monkeypatch.setattr(s, "_backup_before", nothing)
    monkeypatch.setattr(s, "save", lambda: None)
    return s


def test_assistant_screenshots_are_described_for_a_text_only_chat_model(tmp_path, gw, monkeypatch):
    s = _session(glm_muse(tmp_path), monkeypatch, ["data:image/png;base64,AAAA"])
    gw.scripts[GLM] = [
        {"content": None, "tool_calls": [{"id": "c1", "type": "function",
                                          "function": {"name": "snapshot", "arguments": "{}"}}]},
        {"content": "画面里是一位穿红衣的女孩。"}]
    gw.scripts[MUSE] = [{"content": "截帧：一位穿红衣的女孩站在雨中，画面偏暗。"}]
    asyncio.run(s._turn("看看现在的画面"))
    assert [r["model"] for r in gw.requests] == [GLM, MUSE, GLM]
    assert not any(r["images"] for r in gw.to(GLM))
    described = gw.to(GLM)[1]["body"]["messages"][-1]["content"]
    assert isinstance(described, str) and "穿红衣的女孩站在雨中" in described and MUSE in described
    assert "看看现在的画面" in gw.to(MUSE)[0]["body"]["messages"][1]["content"][0]["text"]   # the question goes along
    assert [e["text"] for e in s.events if e["type"] == "assistant"] == ["画面里是一位穿红衣的女孩。"]
    assert not any(e["type"] == "error" for e in s.events)


def test_assistant_keeps_sending_images_to_a_chat_model_that_sees_them(tmp_path, gw, monkeypatch):
    s = _session(cfg_of(tmp_path, chat_model="gemini-3.7-flash", chat_vision="yes", vision_model=MUSE),
                 monkeypatch, ["data:image/png;base64,AAAA"])
    gw.scripts["gemini-3.7-flash"] = [
        {"content": None, "tool_calls": [{"id": "c1", "type": "function",
                                          "function": {"name": "snapshot", "arguments": "{}"}}]},
        {"content": "好"}]
    asyncio.run(s._turn("看画面"))
    assert [r["model"] for r in gw.requests] == ["gemini-3.7-flash"] * 2 and gw.requests[1]["images"]


def test_assistant_auto_falls_back_to_descriptions_when_the_chat_model_refuses_images(tmp_path, gw, monkeypatch):
    c = cfg_of(tmp_path, chat_model=GLM, vision_model=MUSE)        # 自动
    s = _session(c, monkeypatch, [])
    s.messages = [{"role": "user", "content": "看画面"},
                  {"role": "user", "content": [{"type": "text", "text": "（截帧）"}, IMG]}]
    gw.scripts[MUSE] = [{"content": "一片海。"}]
    gw.scripts[GLM] = [{"content": "是海边。"}]

    async def run():
        async with httpx.AsyncClient(base_url="https://gw.example/v1") as client:
            return await s._llm(client, [])
    assert asyncio.run(run())["content"] == "是海边。"
    assert [(r["model"], r["images"]) for r in gw.requests] == [(GLM, True), (MUSE, True), (GLM, False)]
    assert "一片海。" in s.messages[1]["content"] and llmcall.text_only(c, GLM)


def test_assistant_glm_thinks_fully_on_high(tmp_path, gw, monkeypatch):
    s = _session(glm_muse(tmp_path, thinking="high"), monkeypatch, [])
    gw.scripts[GLM] = [{"content": "好"}]
    asyncio.run(s._turn("你好"))
    assert gw.requests[0]["effort"] is None


def test_glm_thinks_at_high_and_medium_only_and_is_not_capped_in_tokens(tmp_path, gw):
    """Renaming 40 picture descriptions took GLM 15 to 20 minutes with thinking and 30 seconds without: the level of the
    call decides (高 / 中 = thinks, 低 / 最少 / 关闭 = does not)."""
    c = glm_muse(tmp_path, thinking="low")
    w = W.Writer(c)
    asyncio.run(w.ask_json("s", "写大纲", think=W.THINK_WRITE, max_tokens=3000))        # 写作和规划 = high
    assert gw.requests[0]["effort"] is None
    assert "max_tokens" not in gw.requests[0]["body"]          # GLM thinking is bounded by time, not by tokens: a limit empties the answer
    asyncio.run(w.ask_json("s", "事件链", think=W.THINK_EVENTS, max_tokens=3000))      # 事件链 = low
    assert gw.requests[1]["effort"] == "low" and gw.requests[1]["body"]["max_tokens"] == 3000
    asyncio.run(w.ask_json("s", "改称呼", max_tokens=3000))                             # no kind, 思考模式 = 低
    assert gw.requests[2]["effort"] == "low"
    c.update({"llm": {"thinking": "medium"}})                                           # no kind, 中: now it thinks
    asyncio.run(w.ask_json("s", "改称呼", max_tokens=3000))
    assert gw.requests[3]["effort"] is None and "max_tokens" not in gw.requests[3]["body"]
    c.update({"llm": {"thinking": "none"}})                                             # 思考模式 = 关闭: nothing thinks
    asyncio.run(w.ask_json("s", "写大纲", think=W.THINK_WRITE, max_tokens=3000))
    assert gw.requests[4]["effort"] == "none" and gw.requests[4]["body"]["max_tokens"] == 3000


def test_the_outline_does_not_make_glm_think_but_the_kind_settings_still_apply(tmp_path, gw):
    """Its plot points are replaced by the event chain, and thinking took 9 minutes against 50 seconds."""
    c = glm_muse(tmp_path)
    w = W.Writer(c)
    asyncio.run(w.ask_json("s", "大纲", think=W.THINK_WRITE, light=True))
    assert gw.requests[0]["effort"] == "low"                         # high -> low: no thinking
    asyncio.run(w.ask_json("s", "故事线", think=W.THINK_WRITE))
    assert gw.requests[1]["effort"] is None                          # the same kind, not light: thinks
    import inspect
    assert "light=True" in inspect.getsource(W.Writer.outline)


def test_thinks_fully():
    c = Config.__new__(Config)
    c.get = lambda s, k: {"chat_model": GLM, "vision_model": MUSE}.get(k, "")
    P = lambda model, e, light=False: {"model": model, "reasoning_effort": e, **({llmcall.LIGHT: True} if light else {})}
    assert llmcall.thinks_fully(c, P(GLM, "high")) and llmcall.thinks_fully(c, P(GLM, "medium"))
    assert not llmcall.thinks_fully(c, P(GLM, "low")) and not llmcall.thinks_fully(c, P(GLM, "none"))
    assert not llmcall.thinks_fully(c, P(GLM, "high", light=True))
    assert not llmcall.thinks_fully(c, P(MUSE, "high")) and not llmcall.thinks_fully(c, {"model": GLM})


# ---------------------------------------------------------------------------------------------- Gemini comes back

GEMINI = "gemini-3.7-flash"


def test_with_gemini_every_request_is_what_it_was_before_these_settings_existed(tmp_path, gw):
    """Setting the models back (chat model Gemini, 看图模型 empty, 对话模型能看图 自动) restores the old logic: the effort
    of a call goes out as llmcall.apply set it, nothing is rerouted, nothing is stripped, and no time limit applies."""
    c = cfg_of(tmp_path, chat_model=GEMINI, thinking="low")
    w = W.Writer(c)
    expected = []
    for think, light, content in ((W.THINK_WRITE, False, "x"), (W.THINK_WRITE, True, "x"), (W.THINK_EVENTS, False, "x"),
                                  (W.THINK_OTHER, False, "x"), (None, False, "x"), (None, False, [IMG])):
        want = llmcall.apply(c, {"model": GEMINI}, None, __import__("aicut_agent.commentary.tuning", fromlist=["x"]).think_force(c, think[1:]) if think else None)
        expected.append(want.get("reasoning_effort"))
        asyncio.run(w.ask_json("s", content, think=think, light=light))
    assert [r["model"] for r in gw.requests] == [GEMINI] * 6                      # images too: nothing is rerouted
    assert [r["effort"] for r in gw.requests] == expected == ["high", "high", "low", "low", "low", "low"]
    assert gw.requests[5]["images"] and not any(llmcall.LIGHT in r["body"] for r in gw.requests)
    assert llmcall.think_style(c, GEMINI) == "effort" and not llmcall.thinks_fully(c, {"model": GEMINI, "reasoning_effort": "high"})
    assert llmcall.adapt(c, {"model": GEMINI, "reasoning_effort": "high"}) == {"model": GEMINI, "reasoning_effort": "high"}
    assert llmcall.route(c, {"model": GEMINI, "messages": [{"role": "user", "content": [IMG]}]}) == llmcall.Target(GEMINI)
    assert llmcall.quiet(c, {"model": GEMINI}) == {"model": GEMINI}               # tiny calls: nothing added, as before


def test_a_thinking_call_of_gemini_has_no_time_limit(tmp_path, monkeypatch):
    c = cfg_of(tmp_path, chat_model=GEMINI, think_budget=1)
    monkeypatch.setattr(llmcall, "think_budget", lambda _c: 0.001)                # even a limit that would trip at once
    calls = []

    async def slow(client, payload, stream=True):
        calls.append(payload.get("reasoning_effort"))
        await asyncio.sleep(0.05)
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(llmcall, "post_chat", slow)
    r = asyncio.run(llmcall.send(c, None, {"model": GEMINI, "messages": [], "reasoning_effort": "high"}))
    assert r.status_code == 200 and calls == ["high"]


# ---------------------------------------------------------------------------------------------- the time limit

def test_a_thinking_call_that_takes_too_long_is_asked_again_without_thinking(tmp_path, monkeypatch):
    c = glm_muse(tmp_path)
    seen = []

    async def post(client, payload, stream=True):
        seen.append(payload.get("reasoning_effort"))
        if "reasoning_effort" not in payload:           # thinking: never answers
            await asyncio.sleep(30)
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(llmcall, "post_chat", post)
    monkeypatch.setattr(llmcall, "think_budget", lambda _c: 0.02 / 60)           # 20 ms
    r = asyncio.run(llmcall.send(c, None, {"model": GLM, "messages": [], "reasoning_effort": "high"}))
    assert r.status_code == 200 and seen == [None, "none"]


def test_no_time_limit_for_calls_that_do_not_think_or_when_it_is_off(tmp_path, monkeypatch):
    c = glm_muse(tmp_path)
    seen = []

    async def post(client, payload, stream=True):
        seen.append(payload.get("reasoning_effort"))
        await asyncio.sleep(0.05)
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
    monkeypatch.setattr(llmcall, "post_chat", post)
    monkeypatch.setattr(llmcall, "think_budget", lambda _c: 0.001 / 60)
    asyncio.run(llmcall.send(c, None, {"model": GLM, "messages": [], "reasoning_effort": "low"}))     # not thinking
    assert seen == ["low"]
    monkeypatch.setattr(llmcall, "think_budget", lambda _c: 0.0)                                      # limit off
    asyncio.run(llmcall.send(c, None, {"model": GLM, "messages": [], "reasoning_effort": "high"}))
    assert seen == ["low", None]


def test_think_budget_setting(tmp_path):
    c = glm_muse(tmp_path)
    assert llmcall.think_budget(c) == 30.0
    c.update({"llm": {"think_budget": 12}})
    assert llmcall.think_budget(c) == 12.0
    c.update({"llm": {"think_budget": 0}})
    assert llmcall.think_budget(c) == 0.0
    assert llmcall.think_budget(None) == 30.0

def test_the_three_commentary_modes_use_the_routed_writer():
    """Film / series episodes run commentary.pipeline (one make_commentary per episode), theme runs ThemeWriter:
    both ask through Writer.ask_json, which sends through llmcall.send."""
    import inspect
    from aicut_agent.commentary import series, themewriter
    assert issubclass(themewriter.ThemeWriter, W.Writer)
    assert "make_commentary(" in inspect.getsource(series)
    assert "llmcall.send(" in inspect.getsource(W.Writer.ask_json)

# ---------------------------------------------------------------------------------------------- broken streams

BROKEN = {"error": {"message": "litellm.APIConnectionError: Response payload is not completed: <TransferEncodingError: "
                               "400, message='Not enough data to satisfy transfer length header.'>",
                    "type": None, "param": None, "code": "500"}}


def _sse(*chunks):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks).encode())


def test_an_error_inside_the_stream_becomes_a_response_with_its_status(monkeypatch):
    async def run(code):
        error = {**BROKEN["error"], "code": code}
        t = httpx.MockTransport(lambda r: _sse({"choices": [{"delta": {"content": "x"}}]}, {"error": error}))
        async with httpx.AsyncClient(base_url="https://gw.example/v1", transport=t) as c:
            return await llmcall.post_chat(c, {"model": GLM, "messages": []})
    r = asyncio.run(run("500"))
    assert r.status_code == 500 and "TransferEncodingError" in r.text
    assert asyncio.run(run("429")).status_code == 429
    assert asyncio.run(run(None)).status_code == 500          # no code: a server error
    assert asyncio.run(run("200")).status_code == 500         # not an error code: still an error
    assert isinstance(llmcall.StreamError(BROKEN["error"]), RuntimeError)      # the AI assistant still catches RuntimeError


def test_a_stream_that_breaks_while_the_model_writes_is_asked_again(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")
    answers = [_sse({"choices": [{"delta": {"reasoning_content": "想了很久"}}]}, BROKEN),
               _sse({"choices": [{"delta": {"content": '{"ok": true}'}, "finish_reason": "stop"}]})]
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["model"])
        return answers.pop(0)
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *a, **kw):
            super().__init__(*a, **{**kw, "transport": httpx.MockTransport(handler)})
    monkeypatch.setattr(httpx, "AsyncClient", Patched)

    async def no_sleep(_):
        return None
    monkeypatch.setattr(W.asyncio, "sleep", no_sleep)
    w = W.Writer(glm_muse(tmp_path))
    assert asyncio.run(w.ask_json("s", "u", think=W.THINK)) == {"ok": True}
    assert sent == [GLM, GLM] and w.calls == 2

def test_the_narration_writing_calls_do_not_make_glm_think_but_the_storyline_does():
    """写解说 took 106 minutes with thinking (three acts of about 30 minutes). The storyline and the planning keep it."""
    import inspect
    from aicut_agent.commentary import proofread, storyline, themewriter
    assert "light=True" in inspect.getsource(W.Writer.act_lines)
    assert "light=True" in inspect.getsource(themewriter.ThemeWriter.write_lines) if hasattr(themewriter.ThemeWriter, "write_lines") else True
    assert "light=True" not in inspect.getsource(storyline.build)          # the storyline thinks
    assert "light=True" in inspect.getsource(proofread)                    # the proofreading does not: it hit the limit in 3 of 4 episodes
    assert len([ln for ln in inspect.getsource(themewriter).splitlines() if "light=True" in ln]) == 1

# ---------------------------------------------------------------------------------------------- last try, titles

def _writer_with_answers(tmp_path, monkeypatch, model, answers):
    """Writer whose gateway answers `answers` in turn (Resp objects); returns (writer, the efforts it was sent)."""
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")
    c = cfg_of(tmp_path, chat_model=model, thinking="high")
    sent = []

    async def post(client, payload, stream=True):
        sent.append({"effort": payload.get("reasoning_effort"), "max_tokens": payload.get("max_tokens")})
        return answers.pop(0)
    monkeypatch.setattr(llmcall, "post_chat", post)

    async def no_sleep(_):
        return None
    monkeypatch.setattr(W.asyncio, "sleep", no_sleep)
    return W.Writer(c), sent


def _ok(text='{"ok": true}'):
    return llmcall.Resp(200, "", {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


def test_the_last_try_of_a_thinking_call_is_made_without_thinking(tmp_path, monkeypatch):
    """Three streams in a row cut off by the gateway left episode 7 without its storyline."""
    broken = llmcall.Resp(500, "大模型接口出错：APIConnectionError TransferEncodingError")
    w, sent = _writer_with_answers(tmp_path, monkeypatch, GLM, [broken, broken, _ok()])
    assert asyncio.run(w.ask_json("s", "u", think=W.THINK_WRITE, max_tokens=5000)) == {"ok": True}
    assert [s["effort"] for s in sent] == [None, None, "none"]                # thinking, thinking, then not
    assert [s["max_tokens"] for s in sent] == [None, None, 5000]             # the caller's own limit is back


def test_the_last_try_is_not_changed_for_a_model_that_has_levels_or_when_the_call_did_not_think(tmp_path, monkeypatch):
    broken = llmcall.Resp(500, "boom")
    w, sent = _writer_with_answers(tmp_path, monkeypatch, GEMINI, [broken, broken, _ok()])
    asyncio.run(w.ask_json("s", "u", think=W.THINK_WRITE))
    assert [s["effort"] for s in sent] == ["high", "high", "high"]            # Gemini: as before
    w, sent = _writer_with_answers(tmp_path, monkeypatch, GLM, [broken, broken, _ok()])
    asyncio.run(w.ask_json("s", "u", think=W.THINK_EVENTS))                   # 事件链 = low: GLM does not think anyway
    assert [s["effort"] for s in sent] == ["low", "low", "low"]
    w, sent = _writer_with_answers(tmp_path, monkeypatch, GLM, [broken, _ok()])
    asyncio.run(w.ask_json("s", "u", think=W.THINK_WRITE))                    # answered on the second try: no change
    assert [s["effort"] for s in sent] == [None, None]


def test_clean_title():
    from aicut_agent.commentary.storyline import clean_title
    assert clean_title({"title": "《皇后与假笔友》"}) == "皇后与假笔友"
    assert clean_title(' "逃奴含泪跪求皇帝" ') == "逃奴含泪跪求皇帝"
    assert clean_title("皇后/与:假*笔友") == "皇后 与 假 笔友"
    for bad in ("", "本片", "未知", "片名", "我", None, {"title": ""}):
        assert clean_title(bad) == ""
    assert len(clean_title("很" * 30)) == 24


def test_episode_title_is_named_from_the_storyline():
    from aicut_agent.commentary.storyline import episode_title
    asked = []

    class FakeWriter:
        async def ask_json(self, system, user, **kw):
            asked.append((user, kw))
            return {"title": "《皇后与蓝玫瑰》"}
    assert asyncio.run(episode_title(FakeWriter(), "皇后收到神秘的蓝玫瑰", "单线叙事", "再婚皇后")) == "皇后与蓝玫瑰"
    assert "皇后收到神秘的蓝玫瑰" in asked[0][0] and "再婚皇后" in asked[0][0] and asked[0][1]["max_tokens"] == 300
    assert "think" not in asked[0][1] and "light" not in asked[0][1]          # follows the 思考模式: no thinking for GLM at 低

    class Broken:
        async def ask_json(self, *a, **kw):
            raise RuntimeError("down")
    assert asyncio.run(episode_title(Broken(), "有剧情")) == ""              # the file name stays the title
    assert asyncio.run(episode_title(FakeWriter(), "  ")) == "" and len(asked) == 1     # nothing to name it from: no call


def test_the_pipeline_names_an_episode_when_the_outline_says_本片():
    import inspect
    from aicut_agent.commentary import pipeline
    src = inspect.getsource(pipeline.make_commentary)
    assert "storyline_lib.NO_TITLE" in src and "episode_title(" in src and "title = src.stem" in src