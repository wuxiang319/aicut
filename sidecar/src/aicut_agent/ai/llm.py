"""OpenAI-compatible HTTP client (chat, vision, transcription, speech)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import httpx

from ..config import Config


class ApiError(RuntimeError):
    pass


def _endpoint(cfg: Config, section: str) -> tuple[str, str]:
    """(base_url, api_key) for a section, falling back to the [llm] settings."""
    base = (cfg.get(section, "openai_base_url") if section != "llm" else "") or cfg.get("llm", "base_url")
    key = (cfg.get(section, "openai_api_key") if section != "llm" else "") or cfg.get("llm", "api_key")
    if not base:
        raise ApiError("未配置 OpenAI 兼容接口的 Base URL（AI 设置 > 大模型）")
    if not key:
        raise ApiError("未配置 API Key（AI 设置 > 大模型，或环境变量 AICUT_LLM_API_KEY）")
    return base.rstrip("/"), key


class OpenAICompat:
    def __init__(self, cfg: Config, section: str = "llm"):
        self.base, key = _endpoint(cfg, section)
        self._cfg, self._thinking = cfg, section == "llm"
        timeout = float(cfg.get("llm", "timeout") or 120)
        self._client = httpx.AsyncClient(
            base_url=self.base, timeout=httpx.Timeout(timeout, connect=15),
            headers={"Authorization": f"Bearer {key}"},
        )

    async def __aenter__(self) -> "OpenAICompat":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def _check(self, resp: httpx.Response) -> httpx.Response:
        if resp.status_code >= 400:
            body = resp.text[:500]
            raise ApiError(f"{resp.request.method} {resp.request.url.path} -> HTTP {resp.status_code}: {body}")
        return resp

    async def models(self) -> list[str]:
        resp = await self._check(await self._client.get("/models"))
        return [m.get("id", "") for m in resp.json().get("data", [])]

    async def chat(self, messages: list[dict[str, Any]], model: str, *, thinking: bool = True,
                   **kwargs: Any) -> str:
        """thinking=False: a tiny call (connection test, keyword translation) that skips the 思考模式 setting."""
        from .. import llmcall

        payload = {"model": model, "messages": messages, **kwargs}
        if thinking and self._thinking:
            llmcall.apply(self._cfg, payload)
        elif self._thinking:
            llmcall.quiet(self._cfg, payload)   # a model that thinks unless told not to (GLM) is told not to
        for _ in range(2):
            resp = await llmcall.send(self._cfg, self._client, payload)
            if resp.status_code >= 400 and llmcall.is_rejection(resp.status_code, resp.text, payload):
                llmcall.drop(payload, resp.text)  # this model takes no reasoning_effort: ask again without
                continue
            if resp.status_code >= 400:
                raise ApiError(f"POST /chat/completions -> HTTP {resp.status_code}: {resp.text[:500]}")
            return resp.json()["choices"][0]["message"].get("content") or ""
        raise ApiError("POST /chat/completions -> reasoning_effort rejected")

    @staticmethod
    def image_part(path: Path) -> dict[str, Any]:
        data = base64.b64encode(Path(path).read_bytes()).decode()
        return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}

    async def transcribe(self, audio: Path, model: str, language: str | None,
                         prompt: str | None) -> list[dict[str, Any]]:
        data: dict[str, Any] = {"model": model, "response_format": "verbose_json"}
        if language and language != "auto":
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        with open(audio, "rb") as fh:
            files = {"file": (Path(audio).name, fh, "audio/wav")}
            resp = await self._check(await self._client.post("/audio/transcriptions", data=data, files=files))
        body = resp.json()
        segments = body.get("segments")
        if segments:
            return [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
                    for s in segments if s.get("text", "").strip()]
        text = body.get("text", "").strip()
        if not text:
            return []
        # Provider returned text only: one segment spanning the chunk (timing is approximate).
        return [{"start": 0.0, "end": float(body.get("duration") or 0.0), "text": text}]

    async def speech(self, text: str, model: str, voice: str, speed: float = 1.0) -> bytes:
        payload = {"model": model, "input": text, "voice": voice, "response_format": "wav", "speed": speed}
        resp = await self._check(await self._client.post("/audio/speech", json=payload))
        return resp.content
