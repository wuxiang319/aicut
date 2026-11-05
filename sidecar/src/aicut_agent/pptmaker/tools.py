"""Shared helpers for 创建 PPT: skill locations, ppt-master scripts, the language model, Tavily."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .. import llmcall
from ..config import Config

log = logging.getLogger("aicut.pptmaker")

GALLERY = Path(__file__).with_name("gallery")


class PptMakeError(RuntimeError):
    pass


@dataclass
class Skills:
    master: Path  # ppt-master 4.x (Quick)
    ibm: Path  # ibm-ppt-style-skill
    humanizer: Path | None
    python: str


def _python_with_pptx() -> str:
    home = Path.home()
    for py in (home / "miniconda3/python.exe", home / "anaconda3/python.exe", home / "miniforge3/python.exe",
               Path("C:/ProgramData/miniconda3/python.exe")):
        if (py.parent / "Lib/site-packages/pptx").is_dir():
            return str(py)
    return ""


def skills(cfg: Config) -> Skills:
    home = Path.home()
    master = Path(cfg.get("ppt", "ppt_master_dir") or home / ".kiro/skills/ppt-master-new")
    ibm = Path(cfg.get("ppt", "ibm_style_dir") or home / ".kiro/skills/ibm-ppt-style-skill")
    hum = Path(cfg.get("ppt", "humanizer_dir") or home / ".kiro/skills/humanizer-zh")
    py = cfg.get("ppt", "python") or _python_with_pptx()
    if not (master / "scripts/svg_to_pptx.py").exists():
        raise PptMakeError(f"没有找到 ppt-master：{master}（AI 设置 > 创建 PPT）")
    if not (master / "workflows/profiles/quick-generate.md").exists():
        raise PptMakeError(f"{master} 不是 4.x 新版 ppt-master（没有 Quick 模式）")
    if not (ibm / "scripts/add_master_logo.py").exists():
        raise PptMakeError(f"没有找到 ibm-ppt-style-skill：{ibm}")
    if not py:
        raise PptMakeError("没有找到装了 python-pptx 的 Python（AI 设置 > 创建 PPT > 运行 ppt-master 的 Python）")
    return Skills(master, ibm, hum if (hum / "SKILL.md").exists() else None, py)


async def run_py(sk: Skills, script: Path | str, *args: str, cwd: Path | None = None,
                 timeout: float = 900) -> tuple[int, str]:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = await asyncio.create_subprocess_exec(
        sk.python, str(script), *args, cwd=str(cwd) if cwd else None, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, limit=1 << 24,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise PptMakeError(f"{Path(str(script)).name} 超时")
    text = out.decode("utf-8", "replace")
    log.debug("%s %s -> %s\n%s", Path(str(script)).name, " ".join(args), proc.returncode, text[-2000:])
    return proc.returncode or 0, text


async def attribution_guard(sk: Skills) -> None:
    """ppt-master's own integrity gate; the skill must stop when it fails."""
    code, out = await run_py(sk, sk.master / "scripts/attribution_guard.py", cwd=sk.master, timeout=120)
    if code != 0:
        raise PptMakeError("ppt-master 完整性检查没有通过（attribution_guard.py）：" + out.strip()[-300:])


# ---------------------------------------------------------------- language model

def _model(cfg: Config, vision: bool) -> str:
    if vision:
        return (cfg.get("ppt", "vision_model") or cfg.get("llm", "vision_model") or cfg.get("ppt", "model")
                or cfg.get("llm", "chat_model"))
    return cfg.get("ppt", "model") or cfg.get("llm", "chat_model")


def image_part(path: Path) -> dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(
        Path(path).read_bytes()).decode()}}


async def ask(cfg: Config, messages: list[dict[str, Any]], *, vision: bool = False, temperature: float = 0.5,
              max_tokens: int = 16000) -> str:
    from ..ai.llm import _endpoint

    base, key = _endpoint(cfg, "llm")
    payload = llmcall.apply(cfg, {"model": _model(cfg, vision), "messages": messages, "temperature": temperature,
                                  "max_tokens": max_tokens})
    timeout = max(600.0, float(cfg.get("llm", "timeout") or 120))
    last = ""
    async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {key}"},
                                 timeout=httpx.Timeout(timeout, connect=20)) as client:
        for attempt in range(3):
            try:
                r = await llmcall.post_chat(client, payload)
            except httpx.HTTPError as e:
                last = f"大模型接口连接失败：{e}"
                await asyncio.sleep(3 + attempt * 5)
                continue
            if r.status_code >= 400:
                last = f"大模型接口 HTTP {r.status_code}: {r.text[:300]}"
                if llmcall.is_rejection(r.status_code, r.text, payload):
                    llmcall.drop(payload, r.text)
                    continue
                if r.status_code in (400, 401, 403, 404):
                    break
                await asyncio.sleep(5 + attempt * 10)
                continue
            try:
                content = r.json()["choices"][0]["message"].get("content") or ""
            except (ValueError, KeyError, IndexError):
                last = "大模型返回格式不对：" + r.text[:200]
                continue
            if content.strip():
                return content
            last = "大模型返回了空内容"
    raise PptMakeError(last or "大模型调用失败")


def extract_json(text: str) -> Any:
    m = re.search(r"```(?:json)?\s*([\[{][\s\S]*?[\]}])\s*```", text)
    cand = m.group(1) if m else text
    a = min([i for i in (cand.find("{"), cand.find("[")) if i >= 0], default=-1)
    if a < 0:
        raise PptMakeError("大模型没有返回 JSON")
    end = max(cand.rfind("}"), cand.rfind("]"))
    raw = cand[a:end + 1]
    try:
        return json.loads(raw)
    except ValueError:
        # common slips: trailing commas, smart quotes as delimiters
        fixed = re.sub(r",\s*([\]}])", r"\1", raw)
        return json.loads(fixed)


async def ask_json(cfg: Config, messages: list[dict[str, Any]], **kw: Any) -> Any:
    text = await ask(cfg, messages, **kw)
    try:
        return extract_json(text)
    except ValueError:
        text = await ask(cfg, messages + [{"role": "assistant", "content": text},
                                          {"role": "user", "content": "上面的 JSON 格式不对（解析失败），请只输出修正后的完整 JSON。"}],
                         **kw)
        return extract_json(text)


def extract_svg(text: str) -> str:
    a = text.find("<svg")
    b = text.rfind("</svg>")
    if a < 0 or b < a:
        raise PptMakeError("大模型没有返回完整的 SVG")
    return text[a:b + 6]


# ---------------------------------------------------------------- research

async def tavily(cfg: Config, queries: list[str], *, max_results: int = 5, news: set[str] | None = None,
                 days: int = 30) -> list[dict[str, Any]]:
    """[{query, answer, news, results: [{title, url, content, date}]}]; [] when there is no key.
    Queries in 'news' use Tavily's news index limited to the last 'days' days (fresh results first)."""
    key = cfg.get("ppt", "tavily_key")
    if not key or not queries:
        return []
    news = news or set()
    out = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15)) as client:
        async def one(q: str) -> dict[str, Any] | None:
            body: dict[str, Any] = {"query": q, "search_depth": "advanced", "max_results": max_results,
                                    "include_answer": True}
            if q in news:
                body.update(topic="news", days=days)
            try:
                r = await client.post("https://api.tavily.com/search", headers={"Authorization": f"Bearer {key}"},
                                      json=body)
                if r.status_code >= 400:
                    log.warning("tavily %s: HTTP %s %s", q, r.status_code, r.text[:200])
                    return None
                d = r.json()
                return {"query": q, "answer": d.get("answer") or "", "news": q in news,
                        "results": [{"title": x.get("title", ""), "url": x.get("url", ""),
                                     "content": (x.get("content") or "")[:1500],
                                     "date": _short_date(x.get("published_date"))} for x in d.get("results") or []]}
            except (httpx.HTTPError, ValueError) as e:
                log.warning("tavily %s: %s", q, e)
                return None
        for res in await asyncio.gather(*(one(q) for q in queries[:10])):
            if res:
                out.append(res)
    return out


def _short_date(text: Any) -> str:
    """'Sat, 31 Oct 2026 22:11:09 GMT' / '2026-10-31T...' -> '2026-10-31'."""
    import email.utils

    s = str(text or "").strip()
    if not s:
        return ""
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        return email.utils.parsedate_to_datetime(s).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""