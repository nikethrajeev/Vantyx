"""Free narration with Kokoro (Apache 2.0). Runs on the machine that makes the video."""

import wave
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

import httpx

from app.core.config import settings
from app.core.logging import logger
from app.modules.production.captions import Word

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
VOICES = {
    "am_michael": "Michael (US)",
    "am_fenrir": "Fenrir (US, deep)",
    "af_heart": "Heart (US)",
    "af_bella": "Bella (US)",
    "bm_george": "George (UK)",
    "bf_emma": "Emma (UK)",
}
DEFAULT_VOICE = "am_michael"
PAUSE_SECONDS = 0.18
MAX_SECONDS = 57.0
MAX_SPEED = 1.3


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


def narrate(lines: List[str], voice: str, destination: Path) -> Tuple[List[float], List[Word]]:
    """Write a WAV file. Returns each line's length, including its pause, and the word timings."""
    import numpy as np

    voice = voice if voice in VOICES else DEFAULT_VOICE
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
