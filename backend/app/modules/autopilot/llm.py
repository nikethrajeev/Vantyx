"""Gemini client returning JSON. Works with the free tier."""

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.core.logging import logger

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
RETRY_WAITS = (5, 20, 60)  # the free tier limits requests per minute


class AIError(RuntimeError):
    """The AI could not produce a usable answer."""


async def ask_json(prompt: str, video: Optional[Path] = None, temperature: float = 0.9) -> Dict[str, Any]:
    if not settings.GEMINI_API_KEY:
        raise AIError("GEMINI_API_KEY is not set.")
    parts: List[Dict[str, Any]] = []
    if video:
        data = base64.b64encode(await asyncio.to_thread(video.read_bytes)).decode()
        parts.append({"inline_data": {"mime_type": "video/mp4", "data": data}})
    parts.append({"text": prompt})
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"response_mime_type": "application/json", "temperature": temperature},
    }
    problem = ""
    async with httpx.AsyncClient(timeout=180.0) as client:
        for wait in (*RETRY_WAITS, None):
            try:
                response = await client.post(
                    URL.format(model=settings.GEMINI_MODEL),
                    headers={"x-goog-api-key": settings.GEMINI_API_KEY.strip()},
                    json=payload,
                )
                if response.status_code == 200:
                    return _parse(response.json())
                problem = f"Gemini returned HTTP {response.status_code}"
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise AIError(f"{problem}: {response.text[:200]}")
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                problem = f"Gemini gave no usable answer ({type(exc).__name__})"
            if wait is not None:
                logger.warning(f"[Autopilot] {problem}. Trying again in {wait}s")
                await asyncio.sleep(wait)
    raise AIError(problem)


def _parse(body: Dict[str, Any]) -> Dict[str, Any]:
    parts = body["candidates"][0]["content"]["parts"]
    result = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result
