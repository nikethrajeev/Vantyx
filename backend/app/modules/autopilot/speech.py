"""Google's human-sounding voices, on the free plan. Few requests a day are free, so a story needs only two."""

import base64
import io
import wave
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

import httpx
import numpy as np

from app.core.config import settings
from app.core.logging import logger

API = "https://generativelanguage.googleapis.com/v1beta"
MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")  # each has its own small free limit
RATE = 24000
NARRATOR, NARRATOR_STYLE = "Mako", "Warm and neutral delivery with micro-pauses"  # the owner's choice
# how a character sounds -> voice
VOICES = {
    "funny man": "Puck", "excited man": "Fenrir", "deep man": "Algenib", "casual man": "Zubenelgenubi",
    "serious man": "Charon", "old man": "Algieba", "firm woman": "Kore", "young woman": "Leda", "cheerful woman": "Zephyr",
    "old woman": "Gacrux",
}
PAUSE = "<long pause>"


class SpeechError(RuntimeError):
    """Google could not read the story aloud."""


@dataclass
class Turn:
    text: str
    speaker: str
    voice: str
    style: str


def _headers() -> Dict[str, str]:
    return {"x-goog-api-key": settings.GEMINI_API_KEY.strip()}


def _voice_id(client: httpx.Client, name: str) -> str:
    """Voices outside the classic thirty go by an id, which the library can look up."""
    if name in VOICES.values():
        return name
    try:
        response = client.get(f"{API}/voices", headers=_headers(), params={"search": name, "page_size": 20})
        for voice in response.json().get("voices") or []:
            if str(voice.get("display_name") or "").lower() == name.lower():
                return str(voice.get("id") or name)
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        logger.warning(f"[Speech] The voice library did not answer: {type(exc).__name__}")
    return name


def _body(turns: Sequence[Turn], ids: Dict[str, str]) -> Dict[str, Any]:
    speakers = list(dict.fromkeys((t.speaker, t.voice) for t in turns))
    alone = len(speakers) == 1
    content = []
    for turn in turns:
        about = {"type": "speech_metadata", "style": turn.style}
        if not alone:
            about["speaker"] = turn.speaker
        content.append({"type": "text", "text": turn.text, "annotations": [about]})
    if alone:
        text = f"\n\n{PAUSE}\n\n".join(t.text for t in turns)
        content = [{**content[0], "text": text}]
        config: Any = [{"voice": ids[speakers[0][1]]}]
    else:
        for item in content[:-1]:
            item["text"] += f" {PAUSE}"
        config = {"speakers": [{"speaker": s, "voice": ids[v]} for s, v in speakers]}
    return {
        "input": [{"type": "user_input", "content": content}], "response_format": {"type": "audio"},
        "generation_config": {"speech_config": config},
    }


def _sound(answer: Dict[str, Any]) -> np.ndarray:
    found = [
        part["data"] for step in answer.get("steps", []) if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "audio" and part.get("data")
    ]
    if not found:
        raise SpeechError("Google sent no sound.")
    with wave.open(io.BytesIO(base64.b64decode(found[-1])), "rb") as f:
        rate, channels = f.getframerate(), f.getnchannels()
        samples = np.frombuffer(f.readframes(f.getnframes()), "<i2").astype(np.float32) / 32768
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(1)
    if rate != RATE:
        samples = np.interp(np.arange(0, len(samples) - 1, rate / RATE), np.arange(len(samples)), samples).astype(np.float32)
    return samples


def split(samples: np.ndarray, texts: Sequence[str]) -> List[np.ndarray]:
    """Cut one recording into its lines at the longest silences."""
    step = RATE // 100
    loud = np.sqrt([np.mean(samples[i : i + step] ** 2) for i in range(0, len(samples) - step + 1, step)])
    quiet = loud < max(0.006, loud.max() * 0.04)
    gaps, start = [], None
    for i, silent in enumerate([*quiet, False]):
        if silent and start is None:
            start = i
        elif not silent and start is not None:
            gaps.append((start, i))
            start = None
    first = gaps[0][1] if gaps and gaps[0][0] == 0 else 0
    last = gaps[-1][0] if gaps and gaps[-1][1] >= len(quiet) else len(quiet)
    inside = [g for g in gaps if g[0] > first and g[1] < last]
    if len(inside) < len(texts) - 1:
        raise SpeechError("The lines in the recording could not be told apart.")
    cuts = sorted(sorted(inside, key=lambda g: g[0] - g[1])[: len(texts) - 1])
    edges = [first, *[e for cut in cuts for e in cut], last]
    parts = []
    for text, a, b in zip(texts, edges[::2], edges[1::2]):
        seconds, letters = (b - a) / 100, sum(c.isalnum() for c in text)
        if not 0.018 * letters <= seconds <= 0.25 * letters + 1.8:
            raise SpeechError(f"The line '{text[:40]}' came out {seconds:.1f} seconds long.")
        part = samples[max(0, a * step - 960) : b * step + 1440].copy()
        edge = min(240, len(part) // 2)
        part[:edge] *= np.linspace(0, 1, edge)
        part[-edge:] *= np.linspace(1, 0, edge)
        parts.append(part / max(0.05, np.abs(part).max()) * 0.85)
    return parts


def speak(turns: Sequence[Turn]) -> List[np.ndarray]:
    """One recording per turn. Uses one request, and at most two different speakers."""
    if not settings.GEMINI_API_KEY:
        raise SpeechError("GEMINI_API_KEY is not set.")
    problem = "no answer"
    with httpx.Client(timeout=240.0) as client:
        ids = {t.voice: _voice_id(client, t.voice) for t in turns}
        for model in (*MODELS, *MODELS):
            try:
                response = client.post(f"{API}/interactions", headers=_headers(), json={"model": model, **_body(turns, ids)})
                if response.status_code == 200:
                    return split(_sound(response.json()), [t.text for t in turns])
                problem = f"HTTP {response.status_code}: {response.text[:200]}"
            except (httpx.HTTPError, ValueError, KeyError, wave.Error) as exc:
                problem = type(exc).__name__
            except SpeechError as exc:
                problem = str(exc)
            logger.warning(f"[Speech] {model}: {problem}")
    raise SpeechError(f"Google's voice did not work: {problem}")
