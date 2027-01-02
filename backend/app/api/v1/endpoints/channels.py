"""Channel management and per-channel publishing queue."""

from typing import List, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import logger
from app.db.models.automation import AutomationRun
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule
from app.db.models.production import RenderJob
from app.db.models.source import VideoSource
from app.db.session import get_db
from app.modules.autopilot import recordings
from app.modules.channels.publishers import InstagramClient, PublishError
from app.modules.channels.service import AWAITING, ChannelService
from app.modules.distribution.service import PublishingEligibilityError
from app.schemas.channels import (
    AutopilotStatus,
    ChannelCreate,
    ChannelResponse,
    ChannelUpdate,
    ChannelNumbers,
    PopularShort,
    QueueItem,
    QueueItemUpdate,
    Recording,
    RecordingCreate,
    ScheduleRequest,
    SetupItem,
)

router = APIRouter(prefix="/channels", tags=["Channels"])


def _channel(channel: Channel) -> ChannelResponse:
    response = ChannelResponse.model_validate(channel)
    response.is_mock = ChannelService.is_mock(channel)
    return response


def _item(schedule: PublishSchedule, channel: Channel) -> QueueItem:
    return QueueItem(
        id=schedule.id,
        channel_id=channel.id,
        channel_name=channel.name,
        platform=channel.platform,
        render_job_id=schedule.render_job_id,
        title=schedule.title,
        description=schedule.description,
        scheduled_time=schedule.scheduled_time,
        status=schedule.status,
        publish_url=schedule.publish_url,
        error_message=schedule.error_message,
        is_mock=schedule.is_mock,
    )


async def _get(db: AsyncSession, channel_id: int) -> Channel:
    channel = await db.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    return channel


async def _get_schedule(db: AsyncSession, schedule_id: int) -> PublishSchedule:
    schedule = await db.get(PublishSchedule, schedule_id)
    if not schedule or not schedule.channel_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Queued video not found")
    return schedule


def back_to_dashboard(**params: str) -> RedirectResponse:
    url = f"{settings.FRONTEND_URL.rstrip('/')}/channels?{urlencode(params)}"
    return RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)


@router.get("", response_model=List[ChannelResponse])
async def list_channels(db: AsyncSession = Depends(get_db)):
    return [_channel(c) for c in await ChannelService.list(db)]


@router.post("", response_model=ChannelResponse, status_code=status.HTTP_201_CREATED)
async def create_channel(data: ChannelCreate, db: AsyncSession = Depends(get_db)):
    channel = Channel(**data.model_dump())
    db.add(channel)
    await db.commit()
    await db.refresh(channel)
    return _channel(channel)


@router.get("/instagram/callback")
async def instagram_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    channel = await ChannelService.channel_from_state(db, state, "instagram")
    if not channel:
        return back_to_dashboard(error="That sign-in link expired. Press Connect again.")
    if error or not code:
        return back_to_dashboard(error="Instagram sign-in was cancelled.")
    try:
        await ChannelService.attach_instagram(db, channel, code)
    except (PublishError, ValueError) as exc:
        await db.rollback()
        return back_to_dashboard(error=str(exc))
    except Exception as exc:
        await db.rollback()
        logger.error(f"[Channels] Instagram connection failed: {type(exc).__name__}")
        return back_to_dashboard(error="Could not connect to Instagram. Try again.")
    return back_to_dashboard(connected=channel.name)


@router.get("/autopilot", response_model=AutopilotStatus)
async def autopilot_status(db: AsyncSession = Depends(get_db)):
    from app.modules.autopilot.voice import VOICES
    from app.modules.distribution.service import DistributionService
    from app.modules.storage.persistent_storage import PersistentStorageService

    client_id, client_secret, _ = DistributionService.get_oauth_client_config()
    # Gemini and Pixabay keys live only on GitHub, where videos are made. A run reports them if missing.
    checks = [
        ("Cloud storage", PersistentStorageService.is_cloud_storage_configured(), "S3_* keys from Backblaze B2"),
        ("YouTube login", client_id and client_secret, "YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET"),
        ("Instagram login", InstagramClient.is_configured(), "INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET"),
        ("GitHub start button", settings.GITHUB_WORKFLOW_PAT, "GITHUB_WORKFLOW_PAT: only for 'Make videos now'"),
    ]
    run = (await db.execute(select(AutomationRun).order_by(AutomationRun.id.desc()).limit(1))).scalars().first()
    return AutopilotStatus(
        setup=[SetupItem(name=n, ready=bool(ready), help=text) for n, ready, text in checks],
        voices=VOICES,
        can_start=bool(settings.GITHUB_REPOSITORY and settings.GITHUB_WORKFLOW_PAT),
        last_run_at=run.created_at if run else None,
        last_run_status=run.status if run else None,
        videos_made=run.videos_made if run else 0,
        problems=run.problems if run else [],
    )


@router.post("/autopilot/start", status_code=status.HTTP_202_ACCEPTED)
async def start_autopilot():
    from app.core.github_dispatch import dispatch_workflow

    started, message = await dispatch_workflow("autopilot.yml", {})
    if not started:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=message)
    return {"message": "Started. New videos appear here in about 10 to 30 minutes."}


@router.get("/queue", response_model=List[QueueItem])
async def get_queue(limit: int = Query(100, ge=1, le=300), db: AsyncSession = Depends(get_db)):
    await ChannelService.settle_uploaded(db)
    return [_item(s, c) for s, c in await ChannelService.queue(db, limit)]


@router.post("/queue", response_model=List[QueueItem], status_code=status.HTTP_201_CREATED)
async def add_to_queue(data: ScheduleRequest, db: AsyncSession = Depends(get_db)):
    job = await db.get(RenderJob, data.render_job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found")
    try:
        ids = await ChannelService.validate_ids(db, data.channel_ids)
        created = await ChannelService.schedule_render(db, job, ids)
    except (PublishingEligibilityError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return [_item(s, await _get(db, s.channel_id)) for s in created]


@router.patch("/queue/{schedule_id}", response_model=QueueItem)
async def rename(schedule_id: int, data: QueueItemUpdate, db: AsyncSession = Depends(get_db)):
    schedule = await _get_schedule(db, schedule_id)
    waiting = schedule.status in (AWAITING, "scheduled", "failed")
    if not waiting and (data.title or data.scheduled_time or schedule.status not in ("uploaded", "published")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"This video is already {schedule.status}.")
    if data.description is not None:
        try:
            await ChannelService.describe(db, schedule, data.description)
        except (PublishError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if data.title:
        schedule.title = data.title.strip() or schedule.title
    if data.scheduled_time:
        try:
            await ChannelService.move(db, schedule, data.scheduled_time)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    await db.commit()
    await db.refresh(schedule)
    return _item(schedule, await _get(db, schedule.channel_id))


@router.post("/queue/{schedule_id}/approve", response_model=QueueItem)
async def approve(schedule_id: int, db: AsyncSession = Depends(get_db)):
    schedule = await _get_schedule(db, schedule_id)
    try:
        schedule = await ChannelService.approve(db, schedule)
    except (PublishingEligibilityError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return _item(schedule, await _get(db, schedule.channel_id))


@router.post("/queue/{schedule_id}/reject", response_model=QueueItem)
async def reject(schedule_id: int, db: AsyncSession = Depends(get_db)):
    schedule = await _get_schedule(db, schedule_id)
    if schedule.status not in (AWAITING, "scheduled", "failed"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"This video is already {schedule.status}.")
    schedule.status = "cancelled"
    await db.commit()
    await db.refresh(schedule)
    return _item(schedule, await _get(db, schedule.channel_id))


# ---------------- The owner's recordings ----------------

def _recording(source: VideoSource) -> Recording:
    meta = source.raw_metadata
    return Recording(
        id=source.id, channel_id=meta["channel_id"], name=source.title, status=meta["status"],
        clips=meta.get("clips", 0), problem=meta.get("problem"), credit=meta.get("credit") or "", part_bytes=recordings.PART_BYTES,
    )


async def _get_recording(db: AsyncSession, source_id: int) -> VideoSource:
    source = await db.get(VideoSource, source_id)
    if not source or source.discovery_method != recordings.OWN:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recording not found")
    return source


@router.get("/recordings", response_model=List[Recording])
async def list_recordings(db: AsyncSession = Depends(get_db)):
    return [_recording(s) for s in await recordings.recent(db, 100) if s.raw_metadata["status"] != recordings.PAIRED]


@router.post("/{channel_id}/recordings", response_model=Recording, status_code=status.HTTP_201_CREATED)
async def begin_recording(channel_id: int, data: RecordingCreate, db: AsyncSession = Depends(get_db)):
    try:
        return _recording(await recordings.begin(
            db, await _get(db, channel_id), data.filename, data.size, data.note, data.label, data.compare_to,
            data.library, data.credit,
        ))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.put("/recordings/{source_id}/parts/{number}", status_code=status.HTTP_204_NO_CONTENT)
async def add_recording_part(source_id: int, number: int, request: Request, db: AsyncSession = Depends(get_db)):
    source = await _get_recording(db, source_id)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > recordings.PART_BYTES:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="This part is too big.")
    try:
        await recordings.add_part(db, source, number, bytes(data))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error(f"[Recordings] Storing a part failed: {type(exc).__name__}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Storage did not answer. Try again.")


@router.delete("/recordings/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recording(source_id: int, db: AsyncSession = Depends(get_db)):
    try:
        await recordings.remove(db, await _get_recording(db, source_id))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/recordings/{source_id}/finish", response_model=Recording)
async def finish_recording(source_id: int, db: AsyncSession = Depends(get_db)):
    from app.core.github_dispatch import dispatch_workflow

    source = await _get_recording(db, source_id)
    await recordings.finish(db, source)
    if source.raw_metadata["status"] == recordings.LIBRARY:
        return _recording(source)
    started, message = await dispatch_workflow("autopilot.yml", {"only": "recordings"})
    if not started:  # the next scheduled run picks it up
        logger.warning(f"[Recordings] Could not start right away: {message}")
    await db.refresh(source)
    return _recording(source)


@router.patch("/{channel_id}", response_model=ChannelResponse)
async def update_channel(channel_id: int, data: ChannelUpdate, db: AsyncSession = Depends(get_db)):
    channel = await _get(db, channel_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is not None or field in ("hashtags", "copy_from"):
            setattr(channel, field, value)
    await db.commit()
    await db.refresh(channel)
    return _channel(channel)


@router.delete("/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(channel_id: int, db: AsyncSession = Depends(get_db)):
    await ChannelService.delete(db, await _get(db, channel_id))


@router.get("/{channel_id}/popular", response_model=List[PopularShort])
async def popular(channel_id: int, db: AsyncSession = Depends(get_db)):
    from app.modules.autopilot.insights import popular_for_channel

    try:
        return await popular_for_channel(db, await _get(db, channel_id))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except httpx.HTTPError as exc:
        logger.warning(f"[Channels] Popular videos unavailable: {type(exc).__name__}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="YouTube did not answer. The free limit is 100 searches a day, so try again tomorrow.",
        )


@router.get("/{channel_id}/numbers", response_model=ChannelNumbers)
async def numbers(channel_id: int, db: AsyncSession = Depends(get_db)):
    """Real views, likes and comments, straight from YouTube."""
    from app.modules.autopilot.insights import channel_numbers

    try:
        return await channel_numbers(db, await _get(db, channel_id))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except httpx.HTTPError as exc:
        logger.warning(f"[Channels] Channel numbers unavailable: {type(exc).__name__}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="YouTube did not answer. Try again later.")


@router.post("/{channel_id}/connect")
async def connect_channel(channel_id: int, db: AsyncSession = Depends(get_db)):
    try:
        return {"auth_url": ChannelService.connect_url(await _get(db, channel_id))}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{channel_id}/disconnect", response_model=ChannelResponse)
async def disconnect_channel(channel_id: int, db: AsyncSession = Depends(get_db)):
    channel = await _get(db, channel_id)
    await ChannelService.disconnect(db, channel)
    await db.refresh(channel)
    return _channel(channel)
