"""The owner's own recordings: uploaded in small parts, watched by the AI, and cut into clips.

The free server has little memory and no lasting disk, so each part goes straight to cloud storage. GitHub joins
the parts, makes the clips and deletes the recording.
"""

import asyncio
import math
import random
import re
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import logger
from app.db.models.channel import Channel
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.modules.autopilot import audit, clips, compare, insights
from app.modules.autopilot.gameplay import Gameplay
from app.modules.channels.service import ChannelService
from app.modules.storage.persistent_storage import PersistentStorageService

OWN = "own_recording"
PART_BYTES = 8 * 1024 * 1024
MAX_BYTES = 1024 * 1024 * 1024
MAX_CLIPS = 5
MAX_TRIES = 3
ABANDONED = timedelta(days=1)
UPLOADING, WAITING, WORKING, DONE, FAILED = "uploading", "waiting", "working", "done", "failed"
LIBRARY = "library"  # kept, as background for every new video on its channel
MAX_LIBRARY_BYTES = 6 * 1024 * 1024 * 1024  # the free storage is 10 GB
PER_RUN = 3  # library videos fetched for one run
PAIRED = "paired"  # the top half of a comparison; the bottom half carries the work


def _storage():
    client = PersistentStorageService._get_client()
    if not client:
        raise ValueError("Cloud storage is not set up on this server.")
    return client


def _key(source: VideoSource, number: int) -> str:
    return f"recordings/{source.video_id}/{number:04d}"


def _update(source: VideoSource, **changes: Any) -> None:
    source.raw_metadata = {**(source.raw_metadata or {}), **changes}  # a new object, so the change is saved


async def recent(db: AsyncSession, limit: int = 50) -> List[VideoSource]:
    return list((await db.execute(
        select(VideoSource).where(VideoSource.discovery_method == OWN).order_by(VideoSource.id.desc()).limit(limit)
    )).scalars())


# ---------------- Uploading ----------------

async def begin(
    db: AsyncSession, channel: Channel, filename: str, size: int, note: str, label: str = "", compare_to: Optional[int] = None,
    library: bool = False, credit: str = "",
) -> VideoSource:
    """Start an upload. With `compare_to`, this video is shown below that earlier one."""
    from app.modules.autopilot.service import Autopilot

    _storage()
    if not 0 < size <= MAX_BYTES:
        raise ValueError("The video must be smaller than 1 GB. Export it smaller, or cut it in two.")
    if library:
        kept = sum(s.raw_metadata["size"] for s in await recent(db, 500) if s.raw_metadata.get("library"))
        if kept + size > MAX_LIBRARY_BYTES:
            raise ValueError("The gameplay library is full (6 GB). Delete a video first.")
    if compare_to is not None:
        other = await db.get(VideoSource, compare_to)
        if not other or other.discovery_method != OWN or other.raw_metadata["status"] != UPLOADING:
            raise ValueError("Upload both videos again.")
    name = re.sub(r"\.\w{2,4}$", "", filename).strip() or "Recording"
    return await Autopilot._add_source(
        db, f"own_{uuid.uuid4().hex[:16]}", name, "", OWN, "own-recording", 0,
        {"channel_id": channel.id, "note": note.strip()[:300], "size": size, "parts": math.ceil(size / PART_BYTES),
         "status": UPLOADING, "tries": 0, "label": label.strip()[:24], "compare_to": compare_to,
         "library": library, "credit": credit.strip()[:300]},
        attribution=None, license_note="Uploaded by the owner as their own recording.",
    )


async def add_part(db: AsyncSession, source: VideoSource, number: int, data: bytes) -> None:
    meta = source.raw_metadata
    if meta["status"] != UPLOADING or not 0 <= number < meta["parts"]:
        raise ValueError("This upload is already finished.")
    last = number == meta["parts"] - 1
    if len(data) != (meta["size"] - number * PART_BYTES if last else PART_BYTES):
        raise ValueError("A part of the video did not arrive completely.")
    key, client = _key(source, number), _storage()
    await db.commit()  # hand the connection back during the upload

    def store() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "part"
            path.write_bytes(data)
            client.upload_file(str(path), key)

    await asyncio.to_thread(store)


async def finish(db: AsyncSession, source: VideoSource) -> None:
    if source.raw_metadata["status"] == UPLOADING:
        _update(source, status=LIBRARY if source.raw_metadata.get("library") else WAITING)
        if source.raw_metadata.get("compare_to"):
            other = await db.get(VideoSource, source.raw_metadata["compare_to"])
            if other:
                _update(other, status=PAIRED)
        await db.commit()


async def remove(db: AsyncSession, source: VideoSource) -> None:
    """Forget a library video or an upload that was not finished."""
    if source.raw_metadata["status"] not in (LIBRARY, UPLOADING, FAILED):
        raise ValueError("This video is being used right now.")
    await _delete_parts(source)
    await db.delete(source)
    await db.commit()


async def fetch_library(db: AsyncSession, channel_id: int, folder: Path) -> List[Gameplay]:
    """A few random library videos of a channel, ready to cut from."""
    items = [
        s for s in await recent(db, 500)
        if s.raw_metadata["status"] == LIBRARY and s.raw_metadata["channel_id"] == channel_id
    ]
    random.shuffle(items)
    # Different games first, so they can be compared
    chosen = sorted(items, key=lambda s: [i.raw_metadata["label"] for i in items[: items.index(s)]].count(s.raw_metadata["label"]))[:PER_RUN]
    client = _storage() if chosen else None
    await db.commit()
    found = []
    for source in chosen:
        path = folder / f"{source.video_id}.mp4"
        found.append(Gameplay(path, await _fetch(client, source, path), source.raw_metadata["credit"], source.raw_metadata["label"]))
    return found


async def _delete_parts(source: VideoSource) -> None:
    client = _storage()
    for number in range(source.raw_metadata["parts"]):
        try:
            await asyncio.to_thread(client.delete_file, _key(source, number))
        except Exception as exc:
            logger.warning(f"[Recordings] Part {number} was not deleted: {type(exc).__name__}")


# ---------------- Making clips ----------------

async def process_waiting(db: AsyncSession) -> int:
    """Turn every waiting recording into clips. Only one run works at a time, so 'working' means it was cut off."""
    made = 0
    for source_id in [s.id for s in reversed(await recent(db))]:
        source = await db.get(VideoSource, source_id)
        meta: Dict[str, Any] = source.raw_metadata
        if meta["status"] == UPLOADING:
            created = source.created_at if source.created_at.tzinfo else source.created_at.replace(tzinfo=timezone.utc)
            if created < datetime.now(timezone.utc) - ABANDONED:
                await _delete_parts(source)
                _update(source, status=FAILED, problem="The upload was never finished.")
                await db.commit()
            continue
        if meta["status"] not in (WAITING, WORKING):
            continue
        tries = meta["tries"] + 1
        _update(source, status=WORKING, tries=tries)
        await db.commit()
        try:
            count = await _make_clips(db, source)
            made += count
            result = {"status": DONE, "clips": count, "problem": None}
        except Exception as exc:
            from app.modules.autopilot.service import Autopilot

            await Autopilot._reset(db)
            source = await db.get(VideoSource, source_id)
            known = isinstance(exc, (ValueError, RuntimeError))
            logger.error(f"[Recordings] '{source.title}': {exc}", exc_info=not known)
            # The AI's free limit comes back and connections recover; an unusable video stays unusable
            again = tries < MAX_TRIES and not isinstance(exc, ValueError)
            result = {"status": WAITING if again else FAILED, "problem": str(exc)[:300] if known else type(exc).__name__}
        _update(source, **result)
        await db.commit()
        if result["status"] != WAITING:
            await _delete_parts(source)
            other = await db.get(VideoSource, meta["compare_to"]) if meta.get("compare_to") else None
            if other:
                await _delete_parts(other)
    return made


def _duration(path: Path) -> float:
    """Seconds, or 0 when the file is not a video."""
    shown = subprocess.run(
        [settings.get_ffmpeg_executable(), "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, errors="replace", timeout=120,
    ).stderr
    found = re.search(r"Duration: (\d+):(\d+):([\d.]+)", shown)
    return int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3]) if found else 0.0


async def _fetch(client: Any, source: VideoSource, path: Path) -> float:
    """Join the uploaded parts. Returns the video's length."""
    meta = source.raw_metadata
    keys = [_key(source, number) for number in range(meta["parts"])]

    def join() -> None:
        with path.open("wb") as whole:
            for key in keys:
                part = path.with_suffix(".part")
                client.download_file(key, str(part))
                whole.write(part.read_bytes())

    await asyncio.to_thread(join)
    if path.stat().st_size != meta["size"]:
        raise ValueError("The upload was incomplete. Please upload the video again.")
    duration = await asyncio.to_thread(_duration, path)
    if duration < clips.MIN_SECONDS:
        raise ValueError(f"'{source.title}' is shorter than 15 seconds or cannot be read.")
    return duration


async def _make_comparison(
    db: AsyncSession, channel: Channel, source: VideoSource, both: List[VideoSource], paths: List[Path], durations: List[float]
) -> int:
    from app.modules.autopilot.service import Autopilot

    names = [s.raw_metadata.get("label") or s.title[:24] for s in both]
    about, voice_name = source.raw_metadata["note"], channel.voice or ""
    notes = await insights.owner_notes(db, channel)
    plan = await compare.write_comparison(paths, durations, names, about, notes)
    target = Path(settings.EXPORT_DIR).resolve() / f"{source.video_id}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    length = await compare.make_comparison_video(plan, paths, durations, names, voice_name, target)
    source.duration_seconds = int(length)
    clip = CandidateClip(
        source_id=source.id, start_time=0, end_time=length, duration_seconds=length, title_suggestion=plan.title,
        overall_score=80, status="produced", rationale=plan.description or None,
    )
    db.add(clip)
    await db.flush()
    await audit.check(target)
    job = await Autopilot._save_video(db, clip, target)
    await ChannelService.schedule_render(db, job, await ChannelService.with_copies(db, channel.id))
    return 1


async def _make_clips(db: AsyncSession, source: VideoSource) -> int:
    from app.modules.autopilot.service import Autopilot

    meta = source.raw_metadata
    channel = await db.get(Channel, meta["channel_id"])
    if not channel:
        raise ValueError("The channel was deleted.")
    client = _storage()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        path = folder / "recording.mp4"
        top = await db.get(VideoSource, meta["compare_to"]) if meta.get("compare_to") else None
        await db.commit()
        duration = await _fetch(client, source, path)
        if meta.get("compare_to"):
            if not top:
                raise ValueError("The first video of the comparison is missing.")
            other = folder / "top.mp4"
            return await _make_comparison(db, channel, source, [top, source], [other, path], [await _fetch(client, top, other), duration])
        notes = await insights.owner_notes(db, channel)
        moments = await clips.watch_own(path, duration, source.title, meta["note"], notes, MAX_CLIPS)
        if not moments:
            raise ValueError("The AI found no moment strong enough for a Short.")
        source.duration_seconds = int(duration)
        return await Autopilot._render_moments(db, channel, source, path, moments)
