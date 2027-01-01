"""Burned-in captions and hook text.

Speech is transcribed on this machine with faster-whisper (free, no API key). Nothing is
invented: if the package is missing or nobody speaks, the video simply has no captions.
"""

import re
import subprocess
import tempfile
import wave
from functools import lru_cache
from pathlib import Path
from typing import List, NamedTuple, Optional, Sequence

from app.core.config import settings
from app.core.logging import logger

WORDS_PER_LINE = 4
MAX_GAP_SECONDS = 0.8
HOOK_SECONDS = 3.0
HIGHLIGHT = r"{\c&H00D7FF&}"  # yellow, in ASS blue-green-red order
WHITE = r"{\c&HFFFFFF&}"
CYAN, MAGENTA, GOLD = "&H00FFE500", "&H009314FF", "&H0000C8FF"  # the gaming look, also blue-green-red
POP = r"{\fscx82\fscy82\t(0,70,\fscx108\fscy108)\t(70,130,\fscx100\fscy100)}"


class Label(NamedTuple):
    """Text shown in a coloured box, such as a counter or the name of a game."""

    start: float
    end: float
    text: str
    top: float  # distance from the top, as a share of the height
    color: str = MAGENTA


class Word(NamedTuple):
    start: float
    end: float
    text: str


def is_transcription_available() -> bool:
    if not settings.CAPTIONS_ENABLED:
        return False
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def _model():
    from faster_whisper import WhisperModel

    # Downloads the model on first use, then works offline
    return WhisperModel(settings.WHISPER_MODEL, device="cpu", compute_type="int8")


def transcribe_words(media_path: str, start: float, end: float) -> List[Word]:
    """Return the words spoken in a clip, timed from the clip's start."""
    if not is_transcription_available():
        return []
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "speech.wav"
        subprocess.run(
            [settings.get_ffmpeg_executable(), "-y", "-ss", str(start), "-t", str(end - start),
             "-i", media_path, "-vn", "-ac", "1", "-ar", "16000", str(wav)],
            capture_output=True, timeout=120, check=True,
        )
        with wave.open(str(wav), "rb") as f:
            samples = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype(np.float32) / 32768
        # The voice filter stops Whisper inventing words over music and gunfire
        segments, _ = _model().transcribe(samples, word_timestamps=True, vad_filter=True)
        return [
            Word(w.start, w.end, w.word.strip())
            for segment in segments
            if segment.no_speech_prob < 0.6
            for w in (segment.words or [])
            if w.word.strip()
        ]


def hook_from_title(title: str) -> Optional[str]:
    """Turn a clip title into opening text, ignoring automatic labels like 'Segment #3 [00:10 - 00:36]'."""
    text = re.sub(r"#\w*[a-z]\w*", "", title, flags=re.IGNORECASE)
    text = re.sub(r"^\s*GTA 6:\s*", "", text, flags=re.IGNORECASE).strip()
    if not text or re.search(r"#\s*\d|\[\d", text) or text == "Unreal Moment":
        return None
    return text


def _timestamp(seconds: float) -> str:
    total = max(0, round(seconds * 100))
    return f"{total // 360000}:{total // 6000 % 60:02d}:{total // 100 % 60:02d}.{total % 100:02d}"


def _escape(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def _lines(words: List[Word], per_line: int = WORDS_PER_LINE) -> List[List[Word]]:
    lines: List[List[Word]] = []
    for word in words:
        previous = lines[-1] if lines else None
        if (
            previous is None
            or len(previous) >= per_line
            or word.start - previous[-1].end > MAX_GAP_SECONDS
            or previous[-1].text.endswith((".", "!", "?"))
        ):
            lines.append([word])
        else:
            previous.append(word)
    return lines


def build_ass(
    words: List[Word], hook: Optional[str], width: int, height: int,
    gaming: bool = False, labels: Sequence[Label] = (), ending: Optional[Word] = None,
) -> Optional[str]:
    """Build a subtitle file, or None when there is nothing to show. `gaming` pops up three words at a time."""
    events = []
    for label in labels:
        place = rf"{{\an8\pos({width // 2},{round(height * label.top)})\3c{label.color[:2]}{label.color[4:]}&}}"
        if label.color in (CYAN, GOLD):
            place += r"{\c&H000000&}"  # white is hard to read on them
        events.append(
            f"Dialogue: 2,{_timestamp(label.start)},{_timestamp(label.end)},Label,,0,0,0,,{place}{_escape(label.text).upper()}"
        )
    if ending:
        events.append(f"Dialogue: 3,{_timestamp(ending.start)},{_timestamp(ending.end)},Ending,,0,0,0,,{POP}{_escape(ending.text).upper()}")
    if hook:
        events.append(f"Dialogue: 1,{_timestamp(0)},{_timestamp(HOOK_SECONDS)},Hook,,0,0,0,,{_escape(hook).upper()}")
    highlight = rf"{{\c&H{CYAN[4:]}&}}" if gaming else HIGHLIGHT
    if gaming:  # before styling, because the style codes are case-sensitive
        words = [w._replace(text=w.text.upper()) for w in words]
    for line in _lines(words, 3 if gaming else WORDS_PER_LINE):
        for i, word in enumerate(line):
            # Each word stays highlighted until the next one starts, so the line never flickers
            until = line[i + 1].start if i + 1 < len(line) else word.end
            text = " ".join(
                f"{highlight}{_escape(w.text)}{WHITE}" if j == i else _escape(w.text) for j, w in enumerate(line)
            )
            text = POP + text if gaming and i == 0 else text
            events.append(f"Dialogue: 0,{_timestamp(word.start)},{_timestamp(until)},Caption,,0,0,0,,{text}")
    if not events:
        return None

    margin = width // 12

    def style(name: str, size: float, outline: float, alignment: int, vertical: float) -> str:
        return (
            f"Style: {name},Arial,{round(height * size)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
            f"-1,0,0,0,100,100,0,0,1,{round(height * outline)},0,{alignment},{margin},{margin},"
            f"{round(height * vertical)},1"
        )

    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # Placed clear of the buttons and titles YouTube and Instagram draw over the video
        style("Caption", 0.043 if gaming else 0.036, 0.0045 if gaming else 0.003, 2, 0.26 if gaming else 0.24),
        style("Hook", 0.044, 0.004, 8, 0.12),
        style("Ending", 0.075, 0.006, 5, 0),
        # BorderStyle 3 draws a filled box in the outline colour
        style("Label", 0.031, 0.009, 8, 0.11).replace(",0,0,1,", ",0,0,3,"),
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, "",
    ])


def write_captions(
    media_path: str, start: float, end: float, hook: Optional[str], width: int, height: int, destination: Path
) -> bool:
    """Write the subtitle file for a clip. A captioning problem never blocks the render."""
    try:
        words = transcribe_words(media_path, start, end)
    except Exception as exc:
        logger.warning(f"[Captions] Speech recognition skipped: {type(exc).__name__}: {exc}")
        words = []
    content = build_ass(words, hook, width, height)
    if content:
        destination.write_text(content, encoding="utf-8")
    return content is not None
