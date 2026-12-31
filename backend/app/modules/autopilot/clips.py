"""Finds a reusable video, lets the AI watch it, and picks the best moments."""

import asyncio
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Set, Tuple

import httpx

from app.core.config import settings
from app.core.logging import logger
from app.modules.autopilot import sources
from app.modules.autopilot.llm import AIError, ask_json

MIN_SECONDS, MAX_SECONDS = 15.0, 55.0
MAX_PREVIEW_BYTES = 14 * 1024 * 1024  # Gemini accepts about 20 MB inline after encoding
MAX_WATCHED = 6  # AI requests
MAX_DOWNLOADS = 15  # many free videos turn out to be silent


class Unusable(ValueError):
    """The file cannot become a Short."""


@dataclass
class Moment:
    start: float
    end: float
    title: str
    hook: str
    description: str = ""


def parse_moments(data: dict, duration: float, wanted: int) -> List[Moment]:
    """Keep moments that really fit the video and do not overlap."""
    moments: List[Moment] = []
    for raw in data.get("moments") or []:
        try:
            start, end = max(0.0, float(raw["start"])), min(duration, float(raw["end"]))
            title = str(raw["title"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if start >= duration or end <= start:
            continue
        end = min(end, start + MAX_SECONDS)
        if end - start < MIN_SECONDS:
            end = min(duration, start + MIN_SECONDS + 1)
            start = max(0.0, end - MIN_SECONDS - 1)
        if not title or end - start < MIN_SECONDS or any(start < m.end and m.start < end for m in moments):
            continue
        moments.append(Moment(
            round(start, 2), round(end, 2), title[:90], str(raw.get("hook") or "")[:40],
            " ".join(re.sub(r"https?://\S+|#\w+", "", str(raw.get("description") or "")).split())[:300],
        ))
        if len(moments) == wanted:
            break
    return moments


def _preview(path: Path, folder: Path, sound: bool = True, limit: int = MAX_PREVIEW_BYTES) -> Path:
    """Shrink the video for the AI. Fails when there is no `sound`, unless a voice is added later."""
    preview = folder / "preview.mp4"
    result = subprocess.run(
        [settings.get_ffmpeg_executable(), "-y", "-loglevel", "error", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0" if sound else "0:a:0?",
         "-vf", "scale=-2:240,fps=2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "34",
         "-c:a", "aac", "-b:a", "24k", "-ac", "1", str(preview)],
        capture_output=True, text=True, timeout=900,
    )
    if result.returncode != 0:
        raise Unusable("no usable picture and sound")
    if preview.stat().st_size > limit:
        raise Unusable("too long for the AI to watch")
    return preview


async def _searches(topic: str) -> List[str]:
    data = await ask_json(
        f"A short-video channel is about: {topic}. Give 8 varied searches (1 to 3 plain words each) to find exciting "
        'openly licensed videos about it on Wikimedia Commons. Answer with JSON: {"searches": [strings]}'
    )
    return [topic, *[str(s) for s in data.get("searches") or []]]


async def _watch(video: sources.ReusableVideo, path: Path, wanted: int) -> List[Moment]:
    with tempfile.TemporaryDirectory() as tmp:
        preview = await asyncio.to_thread(_preview, path, Path(tmp))
        data = await ask_json(
            f"Watch this {video.duration:.0f} second video. Reference title: {video.title}. "
            f"Pick up to {wanted} moments, 15 to 50 seconds each, that would hold a viewer's attention as a vertical "
            "short. Times are seconds from the start. Describe only what really happens; do not exaggerate. If it is "
            "dull, a slideshow, a lecture, violent, or unsuitable for everyone, return an empty list. Answer with "
            'JSON: {"moments": [{"start": number, "end": number, "title": under 70 characters, '
            '"hook": 2 to 5 words shown on screen}]}',
            video=preview, temperature=0.4,
        )
    return parse_moments(data, video.duration, wanted)


async def watch_own(path: Path, duration: float, name: str, about: str, notes: str, wanted: int) -> List[Moment]:
    """Pick the best moments of the owner's own recording, knowing what works on their channel."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            preview = await asyncio.to_thread(_preview, path, Path(tmp))
        except Unusable as exc:
            raise Unusable(f"This video cannot be used: {exc}. It needs sound, and under about 15 minutes works best.")
        data = await ask_json(
            f"Watch this {duration:.0f} second recording. The channel owner made it. File name: {name}. "
            + (f"The owner says: {about}. " if about else "")
            + f"Pick up to {wanted} separate moments, 15 to 50 seconds each, that would do best as vertical shorts on "
            "this channel. Start right before something happens and finish after its result, never in the middle of a "
            "sentence. Fewer strong moments are better than many weak ones; return an empty list if none is good. "
            "Times are seconds from the start. Titles must say plainly what makes people curious, and describe only "
            "what really happens in the clip.\n"
            + notes
            + '\nAnswer with JSON: {"moments": [{"start": number, "end": number, "title": under 70 characters without '
            'hashtags, "hook": 2 to 5 words shown on screen, "description": 1 or 2 short sentences for under the '
            'video, no hashtags or links}]}, best moment first',
            video=preview, temperature=0.4,
        )
    return parse_moments(data, duration, wanted)


async def find_moments(
    topic: str, used: Set[str], wanted: int, folder: Path
) -> Tuple[sources.ReusableVideo, Path, List[Moment]]:
    """Search until one unused video has something worth posting."""
    downloads = watched = 0
    async with httpx.AsyncClient(timeout=120.0, headers=sources.AGENT) as client:
        for search in await _searches(topic):
            for video in await sources.reusable_videos(search):
                if video.key in used:
                    continue
                used.add(video.key)
                downloads += 1
                watched += 1
                path = folder / f"{video.key}.media"
                try:
                    await sources.download(client, video.download_url, path, sources.MAX_CLIP_BYTES)
                    moments = await _watch(video, path, wanted)
                    if moments:
                        return video, path, moments
                except AIError:
                    path.unlink(missing_ok=True)
                    raise
                except Unusable as exc:
                    watched -= 1  # the AI never saw it
                    logger.info(f"[Autopilot] Skipped '{video.title}': {exc}")
                except (ValueError, httpx.HTTPError, subprocess.TimeoutExpired) as exc:
                    logger.info(f"[Autopilot] Skipped '{video.title}': {exc}")
                path.unlink(missing_ok=True)
                if watched >= MAX_WATCHED or downloads >= MAX_DOWNLOADS:
                    raise RuntimeError(f"Checked {downloads} videos about '{topic}' without finding a good moment.")
    raise RuntimeError(f"No new reusable videos about '{topic}'. Try a broader topic.")
