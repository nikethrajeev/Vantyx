"""Free narration: Kokoro (Apache 2.0) on this machine, or Google's Puck voice while its free limit lasts."""

import base64
import re
import wave
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

import httpx

from app.core.config import settings
from app.core.logging import logger
from app.modules.production.captions import Word, transcribe_words

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
VOICES = {
    "am_michael": "Michael (US)",
    "am_fenrir": "Fenrir (US, deep)",
    "af_heart": "Heart (US)",
    "af_bella": "Bella (US)",
    "bm_george": "George (UK)",
    "bf_emma": "Emma (UK)",
    "puck": "Puck (Google, lively; Michael when its free limit is used up)",
}
DEFAULT_VOICE = "am_michael"
PAUSE_SECONDS = 0.18
MAX_SECONDS = 57.0
MAX_SPEED = 1.3
GOOGLE_SPEECH = "https://generativelanguage.googleapis.com/v1beta/interactions"
GOOGLE_MODELS = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts")  # each has its own small free limit


def _model_file(name: str) -> Path:
    path = Path(settings.DATA_DIR).resolve() / "models" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        logger.info(f"[Voice] Downloading {name} (first use only)")
        with httpx.stream("GET", f"{RELEASE}/{name}", follow_redirects=True, timeout=120.0) as response:
            response.raise_for_status()
            with open(partial, "wb") as f:
                for chunk in response.iter_bytes():
                    f.write(chunk)
        partial.replace(path)  # an interrupted download never looks complete
    return path


@lru_cache(maxsize=1)
def _kokoro():
    from kokoro_onnx import Kokoro

    model, voices = (str(_model_file(name)) for name in FILES)
    return Kokoro(model, voices)


def _speak(line: str, voice: str, speed: float):
    import numpy as np

    samples, rate = _kokoro().create(line, voice=voice, speed=speed, lang="en-gb" if voice[0] == "b" else "en-us")
    loud = np.flatnonzero(np.abs(samples) > 0.01)
    if loud.size == 0:
        raise RuntimeError("The voice produced silence.")
    return samples[loud[0] : loud[-1] + 1], rate


def _words(line: str, start: float, duration: float) -> List[Word]:
    """Spread a line's words over its audio. Longer words take longer to say."""
    words = line.split()
    weights = [len(w) + 2 for w in words]
    result, now = [], start
    for word, weight in zip(words, weights):
        length = duration * weight / sum(weights)
        result.append(Word(now, now + length, word))
        now += length
    return result


def _google_audio(text: str) -> bytes:
    """The whole script in one request, because only a few requests a day are free."""
    problem = "no key"
    for model in GOOGLE_MODELS if settings.GEMINI_API_KEY else ():
        try:
            response = httpx.post(
                GOOGLE_SPEECH, headers={"x-goog-api-key": settings.GEMINI_API_KEY.strip()}, timeout=180.0,
                json={
                    "model": model,
                    "input": [{"type": "user_input", "content": [{
                        "type": "text", "text": text,
                        "annotations": [{"type": "speech_metadata", "style": "energetic, confident gaming commentator"}],
                    }]}],
                    "response_format": {"type": "audio"},
                    "generation_config": {"speech_config": [{"voice": "Puck"}]},
                },
            )
            if response.status_code == 200:
                sounds = [
                    part["data"] for step in response.json().get("steps", []) if step.get("type") == "model_output"
                    for part in step.get("content", []) if part.get("type") == "audio" and part.get("data")
                ]
                if sounds:
                    return base64.b64decode(sounds[-1])
            problem = f"HTTP {response.status_code}"
        except (httpx.HTTPError, ValueError) as exc:
            problem = type(exc).__name__
        logger.info(f"[Voice] {model}: {problem}")
    raise RuntimeError(f"Google's voice is not available ({problem})")


def align(lines: List[str], heard: List[Word], total: float) -> Tuple[List[float], List[Word]]:
    """Time the script's own words by matching them with what was heard in the recording."""
    def plain(word: str) -> str:
        return re.sub(r"\W", "", word).lower()

    script = [word for line in lines for word in line.split()]
    starts: List[float] = [-1.0] * len(script)
    matcher = SequenceMatcher(None, [plain(w) for w in script], [plain(w.text) for w in heard], autojunk=False)
    for block in matcher.get_matching_blocks():
        for i in range(block.size):
            starts[block.a + i] = heard[block.b + i].start
    if sum(s >= 0 for s in starts) < len(script) * 0.6:
        raise RuntimeError("the recording does not match the script")
    # Words that were misheard are spread between their neighbours
    known = [(-1, 0.0)] + [(i, s) for i, s in enumerate(starts) if s >= 0] + [(len(script), heard[-1].end)]
    for (a, from_time), (b, to_time) in zip(known, known[1:]):
        for i in range(a + 1, b):
            starts[i] = from_time + (to_time - from_time) * (i - a) / (b - a)
    starts[0] = min(starts[0], 0.3)
    ends = starts[1:] + [min(total, heard[-1].end)]
    words = [Word(s, max(s + 0.05, min(e, s + 1.0)), w) for s, e, w in zip(starts, ends, script)]
    firsts, index = [], 0
    for line in lines:
        firsts.append(starts[index])
        index += len(line.split())
    firsts[0] = 0.0
    lengths = [b - a for a, b in zip(firsts, firsts[1:] + [total])]
    if min(lengths) <= 0.2:
        raise RuntimeError("the recording does not match the script")
    return lengths, words


def _narrate_google(lines: List[str], destination: Path) -> Tuple[List[float], List[Word]]:
    destination.write_bytes(_google_audio(" ".join(lines)))
    with wave.open(str(destination), "rb") as f:
        total = f.getnframes() / f.getframerate()
    if total > MAX_SECONDS:
        raise RuntimeError(f"too long ({total:.0f}s)")
    heard = transcribe_words(str(destination), 0, total)
    if not heard:
        raise RuntimeError("the recording could not be timed")
    return align(lines, heard, total)


def narrate(lines: List[str], voice: str, destination: Path) -> Tuple[List[float], List[Word]]:
    """Write a WAV file. Returns each line's length, including its pause, and the word timings."""
    if voice == "puck":
        try:
            return _narrate_google(lines, destination)
        except Exception as exc:
            logger.warning(f"[Voice] Using {VOICES[DEFAULT_VOICE]} instead of Puck: {exc}")
    import numpy as np

    voice = voice if voice in VOICES and voice != "puck" else DEFAULT_VOICE
    speed = 1.05
    while True:
        spoken = [_speak(line, voice, speed) for line in lines]
        rate = spoken[0][1]
        total = sum(len(s) for s, _ in spoken) / rate + PAUSE_SECONDS * len(lines)
        if total <= MAX_SECONDS:
            break
        if speed >= MAX_SPEED:
            raise RuntimeError(f"The story is too long to read in a Short ({total:.0f}s).")
        speed = min(MAX_SPEED, speed * total / MAX_SECONDS * 1.03)

    pause = np.zeros(int(PAUSE_SECONDS * rate), dtype=np.float32)
    lengths, words, now = [], [], 0.0
    for line, (samples, _) in zip(lines, spoken):
        words += _words(line, now, len(samples) / rate)
        length = (len(samples) + len(pause)) / rate
        lengths.append(length)
        now += length
    audio = np.concatenate([part for samples, _ in spoken for part in (samples, pause)])
    with wave.open(str(destination), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return lengths, words
