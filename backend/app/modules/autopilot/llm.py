"""Gemini client returning JSON. Works with the free tier."""

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

from app.core.config import settings
from app.core.logging import logger

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
RETRY_WAITS = (20, 60)  # after every model said it is busy
BUSY = (429, 500, 502, 503, 504)


class AIError(RuntimeError):
    """The AI could not produce a usable answer."""


def _models() -> List[str]:
    names = [settings.GEMINI_MODEL, *settings.GEMINI_BACKUP_MODELS.split(",")]
    return list(dict.fromkeys(n.strip() for n in names if n.strip()))


async def ask_json(
    prompt: str,
    video: Optional[Path] = None,
    temperature: float = 0.9,
    images: Sequence[Tuple[str, bytes]] = (),
    videos: Sequence[Path] = (),
) -> Dict[str, Any]:
    """Ask for a JSON object. `images` are (label, JPEG) pairs shown before the prompt."""
    if not settings.GEMINI_API_KEY:
        raise AIError("GEMINI_API_KEY is not set.")
    parts: List[Dict[str, Any]] = []
    for path in [video, *videos] if video else videos:
        data = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode()
        parts.append({"inline_data": {"mime_type": "video/mp4", "data": data}})
    for label, jpeg in images:
        parts.append({"text": label})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}})
    parts.append({"text": prompt})
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"response_mime_type": "application/json", "temperature": temperature},
    }
    problem = ""
    async with httpx.AsyncClient(timeout=180.0) as client:
        for wait in (*RETRY_WAITS, None):
            for model in _models():  # each model has its own free limit
                try:
                    response = await client.post(
                        URL.format(model=model),
                        headers={"x-goog-api-key": settings.GEMINI_API_KEY.strip()},
                        json=payload,
                    )
                    if response.status_code == 200:
                        return _parse(response.json())
                    problem = (
                        "The free Gemini limit is used up for now"
                        if response.status_code == 429
                        else f"Gemini returned HTTP {response.status_code}"
                    )
                    if response.status_code not in (*BUSY, 404):  # 404: this model was retired
                        raise AIError(f"{problem}: {response.text[:200]}")
                except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                    problem = f"Gemini gave no usable answer ({type(exc).__name__})"
                logger.warning(f"[Autopilot] {model}: {problem}")
            if wait is not None:
                await asyncio.sleep(wait)
    raise AIError(problem)


def _parse(body: Dict[str, Any]) -> Dict[str, Any]:
    parts = body["candidates"][0]["content"]["parts"]
    result = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result
