"""Text to speech: Azure Speech (REST), OpenAI-compatible /audio/speech, Edge online voices."""

from __future__ import annotations

import asyncio
import random
from pathlib import Path
from xml.sax.saxutils import escape

import httpx

from ..config import Config
from .audio import to_wav
from .llm import OpenAICompat


def _azure_base(cfg: Config) -> str:
    """TTS REST host. Only '*.tts.speech.*' hosts serve /cognitiveservices/v1; the generic
    resource endpoint shown in the portal ('<region>.api.cognitive.microsoft.com' or a
    '*.cognitiveservices.azure.com' custom domain) does not, so it is ignored in favour of
    the regional TTS host (the same key works there)."""
    endpoint = (cfg.get("tts", "azure_endpoint") or "").strip().rstrip("/")
    if ".tts.speech." in endpoint:
        return endpoint
    region = (cfg.get("tts", "azure_region") or "").strip().lower()
    if not region:
        raise RuntimeError("未配置 Azure 区域（AI 设置 > 配音 > Azure 区域，或环境变量 AZURE_SPEECH_REGION）")
    domain = "azure.cn" if endpoint.endswith(".azure.cn") or region.startswith("china") else "microsoft.com"
    return f"https://{region}.tts.speech.{domain}"


def _azure_key(cfg: Config) -> str:
    key = cfg.get("tts", "azure_key")
    if not key:
        raise RuntimeError("未配置 Azure 密钥（AI 设置 > 配音 > Azure 密钥，或环境变量 AZURE_SPEECH_KEY）")
    return key


def azure_ssml(text: str, voice: str, rate: float, style: str = "") -> str:
    lang = "-".join(voice.split("-")[:2]) if voice.count("-") >= 2 else "zh-CN"
    body = escape(text)
    if rate:
        body = f'<prosody rate="{rate:+.0f}%">{body}</prosody>'
    if style:
        body = f'<mstts:express-as style="{escape(style)}">{body}</mstts:express-as>'
    return ('<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            f'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="{lang}">'
            f'<voice name="{escape(voice)}">{body}</voice></speak>')


async def azure_synthesize(cfg: Config, text: str, voice: str, rate: float,
                           style: str | None = None) -> bytes:
    headers = {
        "Ocp-Apim-Subscription-Key": _azure_key(cfg),
        "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": "riff-24khz-16bit-mono-pcm",
        "User-Agent": "aicut",
    }
    ssml = azure_ssml(text, voice, rate, cfg.get("tts", "azure_style") if style is None else style)
    async with httpx.AsyncClient(timeout=60) as client:
        # 429 (throttled, common on the free tier) and 5xx: back off and retry.
        for attempt in range(8):
            try:
                resp = await client.post(f"{_azure_base(cfg)}/cognitiveservices/v1",
                                         content=ssml.encode("utf-8"), headers=headers)
            except httpx.TransportError:
                if attempt == 7:
                    raise
                await asyncio.sleep(min(30, 2 ** attempt))
                continue
            if resp.status_code != 429 and resp.status_code < 500:
                break
            retry_after = resp.headers.get("retry-after", "")
            delay = float(retry_after) if retry_after.replace(".", "", 1).isdigit() else min(30, 2 ** attempt)
            await asyncio.sleep(delay + random.random())
    if resp.status_code >= 400:
        raise RuntimeError(f"Azure TTS HTTP {resp.status_code}: {resp.text[:300] or resp.reason_phrase}")
    return resp.content


async def azure_voices(cfg: Config) -> list[dict]:
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{_azure_base(cfg)}/cognitiveservices/voices/list",
                                headers={"Ocp-Apim-Subscription-Key": _azure_key(cfg)})
    if resp.status_code >= 400:
        raise RuntimeError(f"Azure voices HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


async def edge_synthesize(text: str, voice: str, rate: float, dst: Path) -> None:
    import edge_tts

    await edge_tts.Communicate(text, voice, rate=f"{rate:+.0f}%").save(str(dst))


def default_voice(cfg: Config, engine: str) -> str:
    return {"azure": cfg.get("tts", "azure_voice"), "openai": cfg.get("tts", "openai_voice"),
            "edge": cfg.get("tts", "edge_voice")}[engine]


async def synthesize_to_wav(cfg: Config, engine: str, text: str, voice: str, rate: float,
                            dst: Path, style: str | None = None) -> Path:
    """Synthesizes one sentence to a 24 kHz mono 16-bit WAV at dst."""
    raw = dst.with_suffix(".src")
    if engine == "azure":
        raw.write_bytes(await azure_synthesize(cfg, text, voice, rate, style))
    elif engine == "openai":
        async with OpenAICompat(cfg, "tts") as api:
            raw.write_bytes(await api.speech(text, cfg.get("tts", "openai_model"), voice,
                                             speed=max(0.25, min(4.0, 1.0 + rate / 100.0))))
    elif engine == "edge":
        await edge_synthesize(text, voice, rate, raw)
    else:
        raise ValueError(f"unknown TTS engine '{engine}'")
    try:
        await to_wav(cfg, raw, dst)
    finally:
        raw.unlink(missing_ok=True)
    return dst
