"""Chooses stock footage that really shows what the story is saying."""

import asyncio
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

import httpx

from app.core.logging import logger
from app.modules.autopilot.llm import AIError, ask_json
from app.modules.autopilot.sources import StockVideo, fetch_thumbnail, search_stock

SHOT_SECONDS = 3.6
OPTIONS_PER_SHOT = 4
MAX_PICTURE_BYTES = 12 * 1024 * 1024  # Gemini accepts about 20 MB per request after encoding
LETTERS = "ABCD"
FALLBACKS = ("city night", "night sky", "clouds")  # only when a story has no fitting footage nearby


@dataclass
class Shot:
    line: str
    search: str
    seconds: float
    video: Optional[StockVideo] = None
    start: float = 0.0


def plan_shots(lines: List[str], searches: List[List[str]], lengths: List[float]) -> List[Shot]:
    """Split each spoken line into short shots, moving through its searches."""
    shots = []
    for line, options, length in zip(lines, searches, lengths):
        count = max(1, round(length / SHOT_SECONDS))
        shots += [Shot(line, options[i % len(options)], length / count) for i in range(count)]
    return shots


async def _options(client: httpx.AsyncClient, shots: List[Shot]) -> List[List[StockVideo]]:
    """Up to four candidates for each shot. No video is offered to two shots."""
    offered: Set[int] = set()
    result = []
    for shot in shots:
        words = shot.search.split()
        # A shorter search finds more, but keep the main word: "old wooden door" becomes "wooden door", then "door"
        choices: List[StockVideo] = []
        for start in range(len(words)):
            for video in await search_stock(client, " ".join(words[start:])):
                if video.id not in offered and len(choices) < OPTIONS_PER_SHOT:
                    offered.add(video.id)
                    choices.append(video)
            if len(choices) >= OPTIONS_PER_SHOT:
                break
        result.append(choices)
    return result


async def _look(client: httpx.AsyncClient, shots: List[Shot], options: List[List[StockVideo]]) -> Dict[int, int]:
    """Let the AI see the candidates. Returns the chosen option for each shot, or -1 when none fits."""
    found = await asyncio.gather(*(fetch_thumbnail(client, video) for videos in options for video in videos))
    pictures = iter(found)
    return await pick_by_eye(shots, options, [[next(pictures) for _ in videos] for videos in options])


async def pick_by_eye(
    shots: List[Shot], options: List[List[StockVideo]], pictures: List[List[Optional[bytes]]]
) -> Dict[int, int]:
    pairs = [(s, o, jpeg) for s, row in enumerate(pictures) for o, jpeg in enumerate(row)]
    images, size = [], 0
    for s, o, jpeg in pairs:
        if jpeg and size + len(jpeg) <= MAX_PICTURE_BYTES:
            size += len(jpeg)
            images.append((f"Shot {s + 1}, option {LETTERS[o]}:", jpeg))
    if not images:
        return {}
    script = "\n".join(f'Shot {i}: the voice says "{shot.line}" (wanted: {shot.search})' for i, shot in enumerate(shots, 1))
    data = await ask_json(
        "These pictures are stock videos that could play during a narrated short video.\n" + script + "\n"
        "For every shot pick the option that best fits what the voice says and the mood of the whole story. Prefer "
        "sharp, lively pictures with people or action. Reject options that would confuse a viewer, such as the wrong "
        "place, religion, country, era or mood, and any that are almost black or badly blurred. Avoid two shots in a row that look alike. "
        'Answer with JSON: {"picks": {"1": "A", "2": "none", ...}} with one entry for every shot.',
        temperature=0.2, images=images,
    )
    picks = data.get("picks")
    chosen: Dict[int, int] = {}
    if isinstance(picks, dict):
        for number, letter in picks.items():
            letter = str(letter).strip().upper()
            if str(number).isdigit():
                chosen[int(number) - 1] = LETTERS.index(letter) if len(letter) == 1 and letter in LETTERS else -1
    return chosen


async def choose_footage(client: httpx.AsyncClient, shots: List[Shot]) -> None:
    """Fill in the video for every shot."""
    options = await _options(client, shots)
    try:
        picks = await _look(client, shots, options)
    except AIError as exc:  # tags still give a reasonable match
        logger.warning(f"[Autopilot] Choosing footage by its tags instead: {exc}")
        picks = {}

    used: Set[int] = set()
    for i, (shot, videos) in enumerate(zip(shots, options)):
        pick = picks.get(i, 0)
        if 0 <= pick < len(videos):
            shot.video = videos[pick]
            used.add(videos[pick].id)

    for i, shot in enumerate(shots):
        if shot.video:
            continue
        # Nothing fitted. Footage from the same story, even held a little longer, beats a random background
        near = shots[max(0, i - 1) : i + 2]
        choices = [s.video for s in near if s.video and s.line == shot.line] or [
            s.video for s in near if s.video and s.video.duration >= s.seconds + shot.seconds + 1
        ]
        shot.video = choices[0] if choices else await _background(client, i, used)
        if not shot.video:
            raise RuntimeError("No stock footage was found.")

    previous: Optional[Shot] = None
    for shot in shots:
        if previous and previous.video.id == shot.video.id:
            shot.start = previous.start + previous.seconds  # carry on instead of jumping back
        elif shot.video.duration > shot.seconds + 2:
            shot.start = 1.0  # stock videos often open slowly
        previous = shot


async def _background(client: httpx.AsyncClient, index: int, used: Set[int]) -> Optional[StockVideo]:
    for step in range(len(FALLBACKS)):
        for video in await search_stock(client, FALLBACKS[(index + step) % len(FALLBACKS)]):
            if video.id not in used:
                used.add(video.id)
                return video
    return None
