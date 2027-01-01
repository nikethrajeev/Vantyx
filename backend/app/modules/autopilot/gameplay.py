"""Backgrounds from the owner's library of gameplay videos, instead of stock footage."""

import asyncio
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List

from app.core.config import settings
from app.core.logging import logger
from app.modules.autopilot import footage
from app.modules.autopilot.footage import Shot
from app.modules.autopilot.llm import AIError
from app.modules.autopilot.sources import StockVideo

EDGE_SECONDS = 4.0  # recordings often start and end with menus or logos


@dataclass
class Gameplay:
    path: Path
    duration: float
    credit: str
    label: str = ""  # the game it shows, such as "GTA 5"


def _moments(library: List[Gameplay], seconds: List[float]) -> List[List[StockVideo]]:
    """Four possible moments for every shot. No two overlap, so nothing repeats inside a video."""
    longest = max(seconds)
    places = []
    for number, game in enumerate(library):
        start, last = EDGE_SECONDS, game.duration - EDGE_SECONDS - longest
        while start <= last:
            places.append((number, start))
            start += longest + 0.5
    if len(places) < len(seconds):
        raise RuntimeError("The gameplay library is too short. Add a longer video.")
    random.shuffle(places)
    each = min(footage.OPTIONS_PER_SHOT, len(places) // len(seconds))
    return [
        [
            StockVideo(shot * each + i, str(start), str(library[number].path), str(number), library[number].duration)
            for i, (number, start) in enumerate(places[shot * each : (shot + 1) * each])
        ]
        for shot in range(len(seconds))
    ]


def _picture(video: StockVideo) -> bytes:
    """A small frame from the middle of a moment, cropped the way viewers will see it."""
    return subprocess.run(
        [settings.get_ffmpeg_executable(), "-loglevel", "error", "-ss", f"{float(video.tags) + 1.5:.2f}", "-i", video.link,
         "-frames:v", "1", "-vf", "crop=min(iw\\,ih*9/16):ih,scale=240:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
        capture_output=True, timeout=60,
    ).stdout


async def choose_gameplay(library: List[Gameplay], shots: List[Shot]) -> List[str]:
    """Fill in a moment for every shot. Returns the credits that must be shown."""
    options = _moments(library, [shot.seconds for shot in shots])
    pictures = {}
    for videos in options:
        for video in videos:
            pictures[video.id] = await asyncio.to_thread(_picture, video)
    try:
        picks = await footage.pick_by_eye(shots, options, [[pictures[v.id] for v in videos] for videos in options])
    except AIError as exc:
        logger.warning(f"[Gameplay] Picking moments at random instead: {exc}")
        picks = {}
    used = []
    for i, (shot, videos) in enumerate(zip(shots, options)):
        pick = picks.get(i, 0)
        shot.video = videos[pick] if 0 <= pick < len(videos) else videos[0]
        shot.start = float(shot.video.tags)
        used.append(library[int(shot.video.thumbnail)].credit)
    return list(dict.fromkeys(credit for credit in used if credit))
