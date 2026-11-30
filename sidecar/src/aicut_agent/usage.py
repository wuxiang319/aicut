"""Tokens and cost of the large-model calls of one commentary run (an episode, a film, a theme commentary).

Every request that goes through llmcall.send reports its usage here (llmcall.send -> record). A run is wrapped with
@tracked: the tracker lives in a contextvar, so the requests of every task the run starts (the parallel checks, the poster
task) land in the same tracker, and an episode of a series gets its own. The result is written to report.json
("llm_usage"), put in the summary of the run, and added up for a series.

Prices are the 单价 fields of the 大模型方案 in use (AI 设置 > 大模型 > 单价…), in US dollars per million tokens, for its
对话模型; a model without prices (GLM, Muse, Gemini ...) is counted in tokens only.

The surcharge of gpt-6-luna: a request whose input is longer than 272K tokens is charged as a whole at 2x the input and
cached-input price and 1.5x the output price (not only the part above 272K). That is why the cost is worked out request by
request here, never from the totals.

Output tokens include the thinking (reasoning) tokens: that is how the API bills them. Requests that failed half-way (a
broken stream) report no usage and are not in the numbers; the count of requests without a usage report says how many."""

from __future__ import annotations

import contextvars
import functools
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

log = logging.getLogger("aicut.usage")

_current: contextvars.ContextVar["Tracker | None"] = contextvars.ContextVar("aicut_usage_tracker", default=None)
PER = 1_000_000


@dataclass(frozen=True)
class Rates:
    """US dollars per million tokens, and the surcharge of a long request."""
    price_in: float = 0.0
    price_cached: float = 0.0
    price_out: float = 0.0
    long_ctx: int = 0              # a request with more input tokens than this is a long one (0 = no surcharge)
    long_in_mult: float = 2.0      # input and cached-input price of the whole long request
    long_out_mult: float = 1.5     # output price of the whole long request

    @property
    def priced(self) -> bool:
        return self.price_in > 0 or self.price_cached > 0 or self.price_out > 0

    def cost(self, input_tokens: int, cached_tokens: int, output_tokens: int) -> tuple[float, bool]:
        """(US dollars, whether the request was a long one). input_tokens includes the cached ones."""
        cached = max(0, min(cached_tokens, input_tokens))
        fresh = max(0, input_tokens - cached)
        long = bool(self.long_ctx) and input_tokens > self.long_ctx
        m_in = self.long_in_mult if long else 1.0
        m_out = self.long_out_mult if long else 1.0
        return (fresh * self.price_in * m_in + cached * self.price_cached * m_in + output_tokens * self.price_out * m_out) / PER, long

    def as_dict(self) -> dict[str, Any]:
        return {"input": self.price_in, "cached": self.price_cached, "output": self.price_out, "long_over_tokens": self.long_ctx,
                "long_input_x": self.long_in_mult, "long_output_x": self.long_out_mult, "per": "million tokens, USD"}


def _num(cfg: Any, key: str, default: float = 0.0) -> float:
    try:
        v = cfg.get("llm", key)
        return float(default if v in (None, "") else v)
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        return default


def rates_for(cfg: Any, model: str) -> Rates | None:
    """The prices of the 大模型方案 in use when `model` is its 对话模型 and prices are set; None = tokens only."""
    if cfg is None:
        return None
    try:
        if str(cfg.get("llm", "chat_model") or "") != model:
            return None
    except (AttributeError, KeyError, StopIteration):
        return None
    r = Rates(_num(cfg, "price_in"), _num(cfg, "price_cached"), _num(cfg, "price_out"), int(_num(cfg, "long_ctx_tokens")),
              _num(cfg, "long_in_mult", 2.0), _num(cfg, "long_out_mult", 1.5))
    return r if r.priced else None


def prices_set(cfg: Any) -> bool:
    return any(_num(cfg, k) > 0 for k in ("price_in", "price_cached", "price_out"))


def normalize(usage: dict[str, Any] | None) -> tuple[int, int, int, int] | None:
    """(input, cached, output, reasoning) tokens of a usage report of either API; None when it reports nothing."""
    u = usage or {}
    inp = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
    out = int(u.get("completion_tokens") or u.get("output_tokens") or 0)
    if not inp and not out:
        return None
    cached = int(((u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}).get("cached_tokens")) or 0)
    reasoning = int(((u.get("completion_tokens_details") or u.get("output_tokens_details") or {}).get("reasoning_tokens")) or 0)
    return inp, cached, out, reasoning


def _blank() -> dict[str, Any]:
    return {"requests": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost_usd": 0.0,
            "long_requests": 0, "priced": False}


class Tracker:
    def __init__(self, label: str = "") -> None:
        self.label = label
        self.models: dict[str, dict[str, Any]] = {}
        self.stages: dict[str, dict[str, Any]] = {}
        self.stage = ""
        self.no_usage = 0
        self._rates: dict[str, Rates] = {}

    def record(self, cfg: Any, model: str, usage: dict[str, Any] | None) -> None:
        n = normalize(usage)
        if n is None:
            self.no_usage += 1
            return
        inp, cached, out, reasoning = n
        rates = rates_for(cfg, model)
        cost, long = rates.cost(inp, cached, out) if rates else (0.0, False)
        if rates:
            self._rates[model] = rates
        for bucket in (self.models.setdefault(model, _blank()), self.stages.setdefault(self.stage or "准备", _blank())):
            bucket["requests"] += 1
            bucket["input_tokens"] += inp
            bucket["cached_tokens"] += cached
            bucket["output_tokens"] += out
            bucket["reasoning_tokens"] += reasoning
            bucket["cost_usd"] += cost
            bucket["long_requests"] += 1 if long else 0
            bucket["priced"] = bucket["priced"] or rates is not None

    def report(self) -> dict[str, Any]:
        def rounded(b: dict[str, Any]) -> dict[str, Any]:
            return {**b, "cost_usd": round(b["cost_usd"], 6)} if b["priced"] else {**b, "cost_usd": None}
        by_model = {m: {**rounded(b), **({"rates": self._rates[m].as_dict()} if m in self._rates else {})} for m, b in self.models.items()}
        total = _blank()
        for b in self.models.values():
            for k in ("requests", "input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "long_requests"):
                total[k] += b[k]
            total["cost_usd"] += b["cost_usd"]
            total["priced"] = total["priced"] or b["priced"]
        out = rounded(total)
        out.update({"label": self.label, "requests_without_usage": self.no_usage, "by_model": by_model,
                    "by_stage": {s: rounded(b) for s, b in self.stages.items() if b["requests"]},
                    "unpriced_models": [m for m, b in self.models.items() if not b["priced"]]})
        return out


# --- the run in progress ---------------------------------------------------------------------------------------------

def start(label: str = "") -> Tracker:
    """A new tracker for the current context (the run's requests are recorded in it from now on)."""
    tr = Tracker(label)
    _current.set(tr)
    return tr


def tracked(label: str) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Decorator of the coroutine of a run: its requests (and those of the tasks it starts) are counted in one Tracker."""
    def deco(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(fn)
        async def wrapper(*a: Any, **kw: Any) -> Any:
            tr = Tracker(label)
            token = _current.set(tr)
            try:
                return await fn(*a, **kw)
            finally:
                rep = tr.report()
                log.info("LLM usage of %s: %s", label, summary_text(rep))   # also when the run failed or was stopped
                try:
                    _current.reset(token)
                except ValueError:   # reset from another context (a cancelled task): the next start() overrides it anyway
                    _current.set(None)
        return wrapper
    return deco


def record(cfg: Any, model: str, usage: dict[str, Any] | None) -> None:
    tr = _current.get()
    if tr is not None:
        tr.record(cfg, model, usage)


def set_stage(name: str) -> None:
    tr = _current.get()
    if tr is not None:
        tr.stage = name


def snapshot() -> dict[str, Any] | None:
    """The report of the run in progress (None outside a run)."""
    tr = _current.get()
    return tr.report() if tr is not None else None


# --- text ------------------------------------------------------------------------------------------------------------

def money(v: float | None) -> str:
    return "—" if v is None else (f"${v:.4f}" if v < 0.1 else f"${v:.3f}" if v < 10 else f"${v:.2f}")


def summary_text(rep: dict[str, Any] | None) -> str:
    if not rep or not rep.get("requests"):
        return "没有可统计的用量"
    s = (f"请求 {rep['requests']} 次，输入 {rep['input_tokens']:,} token（其中缓存 {rep['cached_tokens']:,}），"
         f"输出 {rep['output_tokens']:,} token（含思考 {rep['reasoning_tokens']:,}）")
    if rep.get("cost_usd") is not None:
        s += f"，费用约 {money(rep['cost_usd'])}"
        if rep.get("long_requests"):
            s += f"（其中 {rep['long_requests']} 次请求输入超过长上下文门槛，整单按加价算）"
    elif rep.get("by_model"):
        s += "，没有设置单价，只统计 token"
    return s


def summary_line(rep: dict[str, Any] | None) -> str:
    """The lines for the summary of a run ('' when nothing was counted)."""
    if not rep or not rep.get("requests"):
        return ""
    models = "、".join(rep.get("by_model") or {})
    line = f"大模型用量（{models}）：{summary_text(rep)}。\n"
    if rep.get("requests_without_usage"):
        line += f"另有 {rep['requests_without_usage']} 次请求没有返回用量（多半是中途断开重试的），没算进去。\n"
    stages = [(s, b) for s, b in (rep.get("by_stage") or {}).items() if b.get("requests")]
    key = (lambda sb: sb[1]["cost_usd"] or 0) if rep.get("cost_usd") is not None else (lambda sb: sb[1]["input_tokens"] + sb[1]["output_tokens"])
    top = sorted(stages, key=key, reverse=True)[:4]
    if len(stages) > 1 and top:
        line += "  用量最多的步骤：" + "；".join(
            f"{s or '准备'} 输入 {b['input_tokens']:,} / 输出 {b['output_tokens']:,}" + (f" ≈ {money(b['cost_usd'])}" if b["cost_usd"] is not None else "")
            for s, b in top) + "\n"
    return line


def combine(reports: list[dict[str, Any] | None]) -> dict[str, Any]:
    """The usage of several runs added up (the episodes of a series)."""
    total = Tracker("total")
    models: dict[str, dict[str, Any]] = {}
    no_usage = 0
    for r in reports:
        if not r:
            continue
        no_usage += int(r.get("requests_without_usage") or 0)
        for m, b in (r.get("by_model") or {}).items():
            into = models.setdefault(m, _blank())
            for k in ("requests", "input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "long_requests"):
                into[k] += b[k]
            into["cost_usd"] += b["cost_usd"] or 0.0
            into["priced"] = into["priced"] or b["priced"]
    total.models, total.no_usage = models, no_usage
    rep = total.report()
    rep["label"] = "total"
    return rep
