"""Tokens and cost per episode / film (usage.py): the price rules of gpt-6-luna, the run tracker, and the requests of the
real code paths (llmcall.send, Writer.ask_json) counted against a fake gateway.

Prices of gpt-6-luna (US dollars per million tokens): input 0.10, cached input 0.01, output 0.50. A request with more than
272 000 input tokens is charged as a whole at 2x input and cached-input and 1.5x output (0.20 / 0.02 / 0.75), not only the
part above 272 000."""
import asyncio
import json

import httpx
import pytest

from aicut_agent import llmcall, usage
from aicut_agent.commentary import series, writer as W
from aicut_agent.commentary.timing import Stages
from aicut_agent.config import Config

LUNA = "gpt-6-luna"
GLM = "rits/zai-org/glm-5-3"
LUNA_RATES = usage.Rates(0.10, 0.01, 0.50, 272_000, 2.0, 1.5)


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(llmcall, "_rejected", set())
    monkeypatch.setattr(llmcall, "_dropped", set())
    monkeypatch.setattr(llmcall, "_no_stream", False)
    monkeypatch.setattr(llmcall, "_no_stream_responses", False)
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")


def luna_cfg(tmp_path, **more):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"profile": "llm2"},
              "llm2": {"base_url": "https://wx.example/openai/v1", "api_key": "k2", "api_style": "responses", "chat_model": LUNA,
                       "chat_vision": "yes", "price_in": 0.10, "price_cached": 0.01, "price_out": 0.50, "long_ctx_tokens": 272000,
                       "long_in_mult": 2, "long_out_mult": 1.5, **more}})
    return c


# ---------------------------------------------------------------------------------------------- the price rules

def approx(a, b):
    return abs(a - b) < 1e-9


def test_a_short_request_is_charged_at_the_normal_prices():
    cost, long = LUNA_RATES.cost(100_000, 40_000, 2_000)
    assert not long and approx(cost, 60_000 * 0.10 / 1e6 + 40_000 * 0.01 / 1e6 + 2_000 * 0.50 / 1e6)     # 0.0074


def test_a_long_request_is_charged_as_a_whole_at_the_higher_prices():
    cost, long = LUNA_RATES.cost(300_000, 100_000, 4_000)
    assert long
    assert approx(cost, 200_000 * 0.20 / 1e6 + 100_000 * 0.02 / 1e6 + 4_000 * 0.75 / 1e6)               # 0.045
    # not tiered: the first 272 000 tokens do not keep the normal price
    tiered = (172_000 * 0.10 + 100_000 * 0.01 + 28_000 * 0.20) / 1e6 + 4_000 * 0.50 / 1e6
    assert cost > tiered


def test_the_threshold_is_more_than_272000_input_tokens():
    assert LUNA_RATES.cost(272_000, 0, 0)[1] is False and LUNA_RATES.cost(272_001, 0, 0)[1] is True
    assert approx(LUNA_RATES.cost(272_000, 0, 0)[0], 272_000 * 0.10 / 1e6)
    assert approx(LUNA_RATES.cost(272_001, 0, 0)[0], 272_001 * 0.20 / 1e6)
    assert usage.Rates(0.1, 0.01, 0.5).cost(1_000_000, 0, 0)[1] is False       # no threshold set: never a surcharge


def test_odd_numbers_do_not_break_the_cost():
    assert LUNA_RATES.cost(0, 0, 0) == (0.0, False)
    assert approx(LUNA_RATES.cost(1_000, 5_000, 0)[0], 1_000 * 0.01 / 1e6)      # cached cannot be more than the input
    assert not usage.Rates().priced and LUNA_RATES.priced


def test_normalize_reads_both_apis():
    assert usage.normalize({"prompt_tokens": 10, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 6},
                            "completion_tokens_details": {"reasoning_tokens": 3}}) == (10, 6, 4, 3)
    assert usage.normalize({"input_tokens": 9, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 1},
                            "output_tokens_details": {"reasoning_tokens": 1}}) == (9, 1, 2, 1)
    assert usage.normalize({}) is None and usage.normalize(None) is None and usage.normalize({"total_tokens": 5}) is None


def test_the_prices_come_from_the_plan_in_use_and_only_for_its_chat_model(tmp_path):
    c = luna_cfg(tmp_path)
    r = usage.rates_for(c, LUNA)
    assert (r.price_in, r.price_cached, r.price_out, r.long_ctx, r.long_in_mult, r.long_out_mult) == (0.10, 0.01, 0.50, 272000, 2.0, 1.5)
    assert usage.rates_for(c, "another-model") is None and usage.rates_for(None, LUNA) is None
    assert usage.prices_set(c)
    c.update({"llm": {"profile": "llm"}})                  # plan 1 has no prices: tokens only
    assert usage.rates_for(c, c.get("llm", "chat_model")) is None and not usage.prices_set(c)
    c.update({"llm": {"profile": "llm2"}})
    c.update({"llm2": {"price_in": 0, "price_cached": 0, "price_out": 0}})
    assert usage.rates_for(c, LUNA) is None


# ---------------------------------------------------------------------------------------------- the tracker

def test_the_tracker_adds_requests_per_model_and_per_stage(tmp_path):
    c = luna_cfg(tmp_path)
    tr = usage.Tracker("episode")
    tr.stage = "故事线"
    tr.record(c, LUNA, {"prompt_tokens": 300_000, "completion_tokens": 4_000, "prompt_tokens_details": {"cached_tokens": 100_000},
                        "completion_tokens_details": {"reasoning_tokens": 3_000}})
    tr.stage = "写解说"
    tr.record(c, LUNA, {"prompt_tokens": 100_000, "completion_tokens": 2_000, "prompt_tokens_details": {"cached_tokens": 40_000}})
    tr.record(c, GLM, {"prompt_tokens": 50_000, "completion_tokens": 1_000})          # not priced
    tr.record(c, LUNA, None)                                                           # no usage reported
    rep = tr.report()
    assert (rep["requests"], rep["input_tokens"], rep["cached_tokens"], rep["output_tokens"], rep["reasoning_tokens"]) == (
        3, 450_000, 140_000, 7_000, 3_000)
    assert rep["requests_without_usage"] == 1 and rep["long_requests"] == 1
    assert rep["cost_usd"] == pytest.approx(0.045 + 0.0074, abs=1e-9)                 # the unpriced model adds nothing
    assert rep["by_model"][LUNA]["cost_usd"] == pytest.approx(0.0524, abs=1e-9) and rep["by_model"][GLM]["cost_usd"] is None
    assert rep["by_model"][LUNA]["rates"]["long_over_tokens"] == 272000 and rep["unpriced_models"] == [GLM]
    assert rep["by_stage"]["故事线"]["cost_usd"] == pytest.approx(0.045) and rep["by_stage"]["写解说"]["requests"] == 2
    json.dumps(rep)                                                                    # it goes into report.json


def test_without_prices_only_tokens_are_counted(tmp_path):
    c = Config(tmp_path / "config.toml")
    tr = usage.Tracker()
    tr.record(c, c.get("llm", "chat_model"), {"prompt_tokens": 10, "completion_tokens": 5})
    rep = tr.report()
    assert rep["input_tokens"] == 10 and rep["cost_usd"] is None
    assert "没有设置单价" in usage.summary_text(rep) and "费用" not in usage.summary_text(rep)


def test_summary_text_and_lines(tmp_path):
    c = luna_cfg(tmp_path)
    tr = usage.Tracker("x")
    tr.stage = "故事线"
    tr.record(c, LUNA, {"prompt_tokens": 300_000, "completion_tokens": 4_000, "prompt_tokens_details": {"cached_tokens": 100_000}})
    tr.stage = "写解说"
    tr.record(c, LUNA, {"prompt_tokens": 100_000, "completion_tokens": 2_000, "prompt_tokens_details": {"cached_tokens": 40_000}})
    tr.record(c, LUNA, None)
    text = usage.summary_line(tr.report())
    assert "大模型用量（gpt-6-luna）" in text and "请求 2 次" in text and "输入 400,000 token（其中缓存 140,000）" in text
    assert "费用约 $0.0524" in text and "1 次请求输入超过长上下文门槛，整单按加价算" in text
    assert "1 次请求没有返回用量" in text and "用量最多的步骤：故事线 输入 300,000 / 输出 4,000 ≈ $0.0450" in text
    assert usage.summary_line(None) == "" and usage.summary_line(usage.Tracker().report()) == ""
    assert (usage.money(None), usage.money(0.0074), usage.money(0.5), usage.money(12.345)) == ("—", "$0.0074", "$0.500", "$12.35")


def test_runs_are_counted_apart_and_the_tasks_of_a_run_share_its_tracker(tmp_path):
    c = luna_cfg(tmp_path)
    u = {"prompt_tokens": 1_000, "completion_tokens": 100}
    seen = {}

    @usage.tracked("episode")
    async def one_episode(n):
        async def worker(i):
            await asyncio.sleep(0)
            usage.record(c, LUNA, u)               # a task the run started: counted in the run's tracker
        await asyncio.gather(*(worker(i) for i in range(n)))
        usage.record(c, LUNA, u)
        seen[n] = usage.snapshot()["requests"]
        return usage.snapshot()

    async def main():
        a = await one_episode(2)                  # an episode after another, like a series
        b = await one_episode(4)
        parallel = await asyncio.gather(one_episode(1), one_episode(3))   # and two at once
        usage.record(c, LUNA, u)                   # outside any run: nothing to count in, no error
        return a, b, parallel
    a, b, (p1, p3) = asyncio.run(main())
    assert (a["requests"], b["requests"], p1["requests"], p3["requests"]) == (3, 5, 2, 4)
    assert usage.snapshot() is None


def test_the_stage_of_a_run_follows_stages_mark(tmp_path):
    c = luna_cfg(tmp_path)

    @usage.tracked("episode")
    async def run():
        st = Stages()
        st.mark("故事线")
        usage.record(c, LUNA, {"prompt_tokens": 10, "completion_tokens": 1})
        st.mark("写解说")
        usage.record(c, LUNA, {"prompt_tokens": 20, "completion_tokens": 2})
        usage.record(c, LUNA, {"prompt_tokens": 30, "completion_tokens": 3})
        return usage.snapshot()
    rep = asyncio.run(run())
    assert {s: b["requests"] for s, b in rep["by_stage"].items()} == {"故事线": 1, "写解说": 2}


def test_the_series_adds_its_episodes_up(tmp_path):
    c = luna_cfg(tmp_path)
    reps = []
    for inp, cached in ((300_000, 100_000), (100_000, 40_000)):
        tr = usage.Tracker()
        tr.record(c, LUNA, {"prompt_tokens": inp, "completion_tokens": 3_000, "prompt_tokens_details": {"cached_tokens": cached}})
        reps.append(tr.report())
    total = usage.combine(reps + [None])
    assert total["requests"] == 2 and total["input_tokens"] == 400_000 and total["cost_usd"] == pytest.approx(reps[0]["cost_usd"] + reps[1]["cost_usd"])
    from pathlib import Path
    eps = [Path("C:/x/01.mp4"), Path("C:/x/02.mp4")]
    rows = [{"label": f"第{i + 1}集", "state": "done", "video": f"C:/x/0{i + 1}-解说.mp4", "minutes": 14.0, "elapsed_min": 90.0, "usage": r}
            for i, r in enumerate(reps)]
    s = series._summary(eps, 2, rows, 0)["summary"]
    assert "第1集：完成" in s and "$0.0442" in s.split("第2集")[0] and "大模型用量（gpt-6-luna）" in s and "输入 400,000 token" in s


def test_the_commentary_and_theme_runs_are_tracked():
    from aicut_agent.commentary import pipeline, theme
    assert hasattr(pipeline.make_commentary, "__wrapped__") and hasattr(theme.make_theme_commentary, "__wrapped__")
    import inspect
    for fn in (pipeline.make_commentary, theme.make_theme_commentary):
        src = inspect.getsource(fn.__wrapped__)
        assert 'report["llm_usage"] = usage_lib.snapshot()' in src and "usage_lib.summary_line" in src and '"llm_usage"' in src


# ---------------------------------------------------------------------------------------------- the real code paths

class Gateway:
    def __init__(self, input_tokens=300_000, cached=100_000, output=4_000):
        self.usage = {"input_tokens": input_tokens, "output_tokens": output, "total_tokens": input_tokens + output,
                      "input_tokens_details": {"cached_tokens": cached}, "output_tokens_details": {"reasoning_tokens": output // 2}}
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if request.url.path.endswith("/responses"):
            if body.get("stream"):
                ev = [{"type": "response.output_text.delta", "delta": '{"ok": true}'},
                      {"type": "response.completed", "response": {"status": "completed", "usage": self.usage}}]
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=("".join(f"data: {json.dumps(e)}\n\n" for e in ev)).encode())
            return httpx.Response(200, json={"status": "completed", "usage": self.usage,
                                             "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"ok": true}'}]}]})
        usage_chunk = {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 200}}}
        chunks = [{"choices": [{"delta": {"content": '{"ok": true}'}, "finish_reason": "stop"}]}] + ([usage_chunk] if body.get("stream_options") else [])
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=("".join(f"data: {json.dumps(e)}\n\n" for e in chunks) + "data: [DONE]\n\n").encode())


@pytest.fixture
def gw(monkeypatch):
    g = Gateway()
    real = httpx.AsyncClient

    class Patched(real):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(g.handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Patched)
    return g


def test_a_run_over_the_responses_api_counts_its_requests_and_the_cost(tmp_path, gw):
    c = luna_cfg(tmp_path)

    @usage.tracked("episode")
    async def run():
        w = W.Writer(c)
        st = Stages()
        st.mark("故事线")
        await w.ask_json("s", "u", max_tokens=300)
        st.mark("写解说")
        await w.ask_json("s", "u", max_tokens=300)
        return usage.snapshot()
    rep = asyncio.run(run())
    assert rep["requests"] == 2 and rep["input_tokens"] == 600_000 and rep["cached_tokens"] == 200_000 and rep["output_tokens"] == 8_000
    assert rep["reasoning_tokens"] == 4_000 and rep["long_requests"] == 2
    assert rep["cost_usd"] == pytest.approx(2 * 0.045) and set(rep["by_stage"]) == {"故事线", "写解说"}


def test_a_chat_stream_reports_its_usage_when_prices_are_set(tmp_path, gw):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": "https://wx.example/v1", "chat_model": LUNA, "chat_vision": "yes", "price_in": 0.10, "price_out": 0.50}})

    @usage.tracked("film")
    async def run():
        await W.Writer(c).ask_json("s", "u")
        return usage.snapshot()
    rep = asyncio.run(run())
    assert gw.requests[-1][1]["stream_options"] == {"include_usage": True}
    assert rep["input_tokens"] == 1000 and rep["cached_tokens"] == 200 and rep["output_tokens"] == 50
    assert rep["cost_usd"] == pytest.approx(800 * 0.10 / 1e6 + 200 * 0.0 + 50 * 0.50 / 1e6)     # no cached price set: the cached part is free


def test_a_plan_without_prices_asks_for_nothing_extra(tmp_path, gw):
    c = Config(tmp_path / "config.toml")
    c.update({"llm": {"base_url": "https://wx.example/v1", "chat_model": GLM, "chat_vision": "no"}})
    asyncio.run(W.Writer(c).ask_json("s", "u"))
    assert "stream_options" not in gw.requests[-1][1]                    # the requests of GLM / Gemini are as they were


def test_the_usage_of_every_answer_is_in_the_shape_of_the_chat_api(tmp_path, gw):
    c = luna_cfg(tmp_path)

    async def run(stream):
        async with httpx.AsyncClient(base_url="https://wx.example/openai/v1") as client:
            return await llmcall.send(c, client, {"model": LUNA, "messages": [{"role": "user", "content": "x"}]}, stream)
    for stream in (True, False):
        u = asyncio.run(run(stream)).json()["usage"]
        assert u["prompt_tokens"] == 300_000 and u["prompt_tokens_details"]["cached_tokens"] == 100_000 and u["completion_tokens"] == 4_000
