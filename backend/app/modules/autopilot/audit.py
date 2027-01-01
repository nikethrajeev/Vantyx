"""A last look at a finished video, one picture per second, before anyone else sees it."""

import asyncio
import subprocess
from pathlib import Path
from typing import List

from app.core.config import settings
from app.core.logging import logger
from app.modules.autopilot.llm import AIError, ask_json

PER_SHEET = 12


class AuditError(RuntimeError):
    """The video has a fault that viewers would notice."""


def _sheets(path: Path) -> List[bytes]:
    """Contact sheets with one frame per second, twelve frames each."""
    data = subprocess.run(
        [settings.get_ffmpeg_executable(), "-loglevel", "error", "-i", str(path), "-vf",
         "fps=1,scale=270:-2,tile=6x2:padding=6", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"],
        capture_output=True, timeout=300,
    ).stdout
    return [b"\xff\xd8\xff" + sheet for sheet in data.split(b"\xff\xd8\xff")[1:]]


async def check(path: Path) -> None:
    """Raise AuditError for a serious fault. When the AI is busy, the owner's own check has to do."""
    sheets = await asyncio.to_thread(_sheets, path)
    if not sheets:
        raise AuditError("The finished video could not be opened.")
    try:
        answer = await ask_json(
            "These sheets show a finished vertical short, one frame per second, left to right and top to bottom. Its own "
            "captions, counters, coloured name badges and big last words are intended. Report only serious faults: "
            "frames that are completely black or broken, captions that are cut off or cover each other so they cannot "
            "be read, or another creator's watermark, logo, channel name or burned-in captions. Ordinary dark scenes, "
            "blur from movement and text that belongs to a game or a street are fine. "
            'Answer with JSON: {"faults": [{"second": number, "what": short text}]}, empty when all is well.',
            images=[(f"Sheet {i + 1}, from second {i * PER_SHEET}:", jpeg) for i, jpeg in enumerate(sheets)],
            temperature=0.1,
        )
    except AIError as exc:
        logger.warning(f"[Audit] Skipped: {exc}")
        return
    faults = [f for f in answer.get("faults") or [] if isinstance(f, dict) and f.get("what")]
    if faults:
        shown = "; ".join(f"{str(f['what'])[:80]} at {f.get('second')}s" for f in faults[:3])
        raise AuditError(f"The finished video failed its check: {shown}")
