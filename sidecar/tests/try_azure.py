"""Diagnose Azure TTS settings: tries the configured endpoint and the regional TTS endpoint.

    uv run python tests/try_azure.py
"""

import asyncio

import httpx

from aicut_agent.config import Config


async def main() -> None:
    cfg = Config()
    key, region = cfg.get("tts", "azure_key"), cfg.get("tts", "azure_region")
    endpoint = (cfg.get("tts", "azure_endpoint") or "").rstrip("/")
    bases = [b for b in (endpoint, f"https://{region}.tts.speech.microsoft.com") if b]
    async with httpx.AsyncClient(timeout=30) as client:
        for base in bases:
            r = await client.get(f"{base}/cognitiveservices/voices/list",
                                 headers={"Ocp-Apim-Subscription-Key": key})
            print(f"{base}/cognitiveservices/voices/list -> HTTP {r.status_code} {r.text[:150]!r}")
        # Token endpoint on the resource's own host (works for multi-service / Foundry keys).
        r = await client.post(f"https://{region}.api.cognitive.microsoft.com/sts/v1.0/issueToken",
                              headers={"Ocp-Apim-Subscription-Key": key, "Content-Length": "0"})
        print(f"issueToken -> HTTP {r.status_code} ({len(r.text)} chars)")


asyncio.run(main())
