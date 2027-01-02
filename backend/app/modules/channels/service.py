"""Channel management, per-channel scheduling and publishing."""

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Dict, Iterable, List, Optional, Set

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth
from app.core.config import settings
from app.core.logging import logger
from app.core.security import decrypt_token, encrypt_token
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule, UploadJob, YouTubeAccount
from app.db.models.production import RenderJob
from app.db.models.source import VideoSource
from app.modules.channels.publishers import (
    DailyLimitError,
    InstagramClient,
    PublishError,
    PublishResult,
    edit_youtube_description,
    planned_youtube_videos,
    publish_youtube,
)
from app.modules.distribution.service import (
    YOUTUBE_EDIT_SCOPE,
    DistributionService,
    PublishingEligibilityError,
    TimezoneHelper,
)

AWAITING = "awaiting_approval"
UPLOADED = "uploaded"  # on YouTube already, which makes it public at its scheduled time
OCCUPYING = (AWAITING, "scheduled", "publishing", UPLOADED, "published")
UPLOAD_AHEAD = timedelta(hours=96)  # more than AUTOPILOT_HOURS_AHEAD, so finished videos never wait here
MIN_LEAD = timedelta(minutes=20)
STATE_TTL_SECONDS = 900
STUCK_AFTER = timedelta(minutes=30)
LIMIT_REST = timedelta(hours=3)  # after YouTube's daily limit, a channel tries again this often
INSTAGRAM_REFRESH_BEFORE = timedelta(days=20)
SEARCH_DAYS = 60
AUTOMATIC = ("ai_story", "reusable_clip")


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class ChannelService:
    # ---------------- Channels ----------------

    @staticmethod
    async def list(db: AsyncSession) -> List[Channel]:
        return list((await db.execute(select(Channel).order_by(Channel.platform, Channel.name))).scalars())

    @staticmethod
    def is_mock(channel: Channel) -> bool:
        if channel.platform == "youtube":
            return settings.MOCK_YOUTUBE_PUBLISHING
        return settings.MOCK_INSTAGRAM_PUBLISHING

    @staticmethod
    async def validate_ids(db: AsyncSession, channel_ids: Iterable[int]) -> List[int]:
        wanted = list(dict.fromkeys(channel_ids))
        found = set((await db.execute(select(Channel.id).where(Channel.id.in_(wanted)))).scalars())
        missing = [i for i in wanted if i not in found]
        if missing:
            raise ValueError(f"Unknown channel: {', '.join(map(str, missing))}")
        return wanted

    @staticmethod
    async def delete(db: AsyncSession, channel: Channel) -> None:
        await db.execute(
            update(PublishSchedule)
            .where(PublishSchedule.channel_id == channel.id, PublishSchedule.status.in_((AWAITING, "scheduled")))
            .values(status="cancelled")
        )
        await ChannelService.disconnect(db, channel)
        await db.delete(channel)
        await db.commit()

    # ---------------- Connecting ----------------

    @staticmethod
    def connect_url(channel: Channel) -> str:
        state = auth.create_token(f"channel-{channel.id}", STATE_TTL_SECONDS)
        if channel.platform == "youtube":
            info = DistributionService.get_oauth_authorization_url(state=state)
            if not info["configured"]:
                raise ValueError("Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET on the server first.")
            return info["auth_url"]
        if not InstagramClient.is_configured():
            raise ValueError("Set INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET on the server first.")
        return InstagramClient.authorization_url(state)

    @staticmethod
    async def channel_from_state(db: AsyncSession, state: Optional[str], platform: str) -> Optional[Channel]:
        """Resolve the channel a login was started for; None when the state is forged or expired."""
        match = re.fullmatch(r"channel-(\d+)", auth.read_token(state) or "")
        channel = await db.get(Channel, int(match.group(1))) if match else None
        return channel if channel and channel.platform == platform else None

    @staticmethod
    async def _claim_identity(db: AsyncSession, channel: Channel, external_id: str) -> None:
        clash = (
            await db.execute(
                select(Channel).where(
                    Channel.platform == channel.platform,
                    Channel.external_id == external_id,
                    Channel.id != channel.id,
                )
            )
        ).scalars().first()
        if clash:
            raise ValueError(f"That account is already connected to '{clash.name}'. Pick a different one.")
        channel.external_id = external_id

    @classmethod
    async def attach_youtube(cls, db: AsyncSession, channel: Channel, account: YouTubeAccount) -> None:
        if channel.external_id and channel.external_id != account.channel_id:
            raise ValueError(f"You picked a different YouTube channel. Press Reconnect and choose {channel.handle}.")
        await cls._claim_identity(db, channel, account.channel_id)
        channel.youtube_account_id = account.id
        channel.handle = account.channel_handle or account.channel_title
        await db.commit()

    @classmethod
    async def attach_instagram(cls, db: AsyncSession, channel: Channel, code: str) -> None:
        user_id, username, token, expiry = await InstagramClient.connect(code)
        await cls._claim_identity(db, channel, user_id)
        channel.handle = f"@{username}"
        channel.access_token = encrypt_token(token)
        channel.token_expiry = expiry
        await db.commit()

    @staticmethod
    async def disconnect(db: AsyncSession, channel: Channel) -> None:
        """Forget stored credentials for this channel only."""
        if channel.youtube_account_id:
            account = await db.get(YouTubeAccount, channel.youtube_account_id)
            if account:
                account.access_token = None
                account.refresh_token = None
                account.is_active = False
        channel.youtube_account_id = None
        channel.external_id = None
        channel.handle = None
        channel.access_token = None
        channel.token_expiry = None
        await db.commit()

    # ---------------- Scheduling ----------------

    @staticmethod
    async def _free_slots(
        db: AsyncSession, channel: Channel, days: int = SEARCH_DAYS
    ) -> AsyncIterator[tuple[datetime, str]]:
        now = datetime.now(timezone.utc)
        rows = await db.execute(
            select(PublishSchedule.scheduled_time).where(
                PublishSchedule.channel_id == channel.id, PublishSchedule.status.in_(OCCUPYING)
            )
        )
        taken: Set[datetime] = {_utc(t) for t in rows.scalars()}
        today = now.astimezone(TimezoneHelper.KOLKATA_TZ).date()
        for offset in range(days):
            day = (today + timedelta(days=offset)).strftime("%Y-%m-%d")
            for slot in channel.slots:
                when = TimezoneHelper.slot_to_utc(day, slot)
                if when > now and when not in taken:
                    yield when, slot

    @classmethod
    async def count_free_slots(cls, db: AsyncSession, channel: Channel, ahead: timedelta) -> int:
        limit = datetime.now(timezone.utc) + ahead
        return sum([1 async for when, _ in cls._free_slots(db, channel, ahead.days + 2) if when <= limit])

    @classmethod
    async def _next_slot(cls, db: AsyncSession, channel: Channel) -> tuple[datetime, str]:
        async for found in cls._free_slots(db, channel):
            return found
        raise PublishingEligibilityError(f"'{channel.name}' has no free slot in the next {SEARCH_DAYS} days.")

    @staticmethod
    def _metadata(channel: Channel, base_title: str, base_description: str, extra_tags: Iterable[str] = ()) -> Dict[str, str]:
        """Give each channel its own hashtags while keeping the creator attribution."""
        body = "\n".join(
            line for line in base_description.splitlines() if not line.startswith("#")
        ).strip()
        tags = [f"#{t}" for t in re.findall(r"[^\s,#]+", channel.hashtags or "")]
        known = {t.lower() for t in tags}
        for tag in extra_tags:
            own_word = channel.platform == "youtube" or str(tag).lower() != "shorts"
            if tag and own_word and f"#{tag.lower()}" not in known:
                known.add(f"#{tag.lower()}")
                tags.append(f"#{tag}")
        if channel.platform == "youtube" and "#shorts" not in {t.lower() for t in tags}:
            tags.append("#Shorts")
        title = re.sub(r"\s*#shorts\b", "", base_title, flags=re.IGNORECASE).strip()
        return {
            "title": title[:100],
            "description": f"{body}\n\n{' '.join(tags)}".strip(),
            "tags": ", ".join(t[1:] for t in tags)[:500],
        }

    @staticmethod
    async def with_copies(db: AsyncSession, channel_id: int) -> List[int]:
        """The channel itself, and every active channel that reposts its videos."""
        rows = await db.execute(
            select(Channel.id).where(Channel.copy_from == channel_id, Channel.is_active.is_(True)).order_by(Channel.id)
        )
        return [channel_id, *(i for i in rows.scalars() if i != channel_id)]

    @classmethod
    async def schedule_render(
        cls, db: AsyncSession, render_job: RenderJob, channel_ids: Iterable[int]
    ) -> List[PublishSchedule]:
        """Queue one finished video on each chosen channel, in that channel's next free slot."""
        created = []
        for channel_id in channel_ids:
            channel = await db.get(Channel, channel_id)
            if not channel or not channel.is_active:
                logger.info(f"[Channels] Skipping missing or paused channel #{channel_id}")
                continue
            candidate, job, source = await DistributionService.verify_publishing_eligibility(
                db, render_job.candidate_id, render_job.id, channel_id=channel.id
            )
            title, description, _ = DistributionService.build_publication_metadata(candidate, source)
            extra_tags = []
            if source.discovery_method in AUTOMATIC:  # these already carry their own credits
                description = source.description or ""
                extra_tags = (source.raw_metadata or {}).get("hashtags") or []
            elif source.discovery_method == "own_recording":  # the owner's own video needs no credits
                title, description = candidate.title_suggestion, candidate.rationale or ""
            when, slot = await cls._next_slot(db, channel)
            schedule = PublishSchedule(
                candidate_id=candidate.id,
                render_job_id=job.id,
                channel_id=channel.id,
                platform=channel.platform,
                scheduled_time=when,
                slot_name=slot,
                timezone=settings.TIMEZONE,
                target_channel=channel.name,
                privacy_status=channel.visibility if channel.platform == "youtube" else "public",
                status="scheduled" if channel.auto_approve else AWAITING,
                is_mock=cls.is_mock(channel),
                **cls._metadata(channel, title, description, extra_tags),
            )
            db.add(schedule)
            await db.commit()
            await db.refresh(schedule)
            created.append(schedule)
        return created

    @classmethod
    async def approve(cls, db: AsyncSession, schedule: PublishSchedule) -> PublishSchedule:
        """Approve a waiting video, or requeue a failed one. A slot that has passed is replaced."""
        if schedule.status not in (AWAITING, "failed"):
            raise ValueError(f"This video is already {schedule.status}.")
        channel = await db.get(Channel, schedule.channel_id)
        if not channel:
            raise ValueError("This video's channel was removed.")
        if schedule.status == "failed" or _utc(schedule.scheduled_time) <= datetime.now(timezone.utc):
            schedule.scheduled_time, schedule.slot_name = await cls._next_slot(db, channel)
        schedule.status = "scheduled"
        schedule.error_message = None
        await db.commit()
        await db.refresh(schedule)
        return schedule

    @staticmethod
    async def move(db: AsyncSession, schedule: PublishSchedule, when: datetime) -> None:
        """Post at a time the owner picked instead of the channel's next free one."""
        when = _utc(when).astimezone(timezone.utc).replace(second=0, microsecond=0)
        if when < datetime.now(timezone.utc) + MIN_LEAD:
            raise ValueError("Pick a time at least 20 minutes from now.")
        rows = await db.execute(select(PublishSchedule.scheduled_time).where(
            PublishSchedule.channel_id == schedule.channel_id, PublishSchedule.id != schedule.id,
            PublishSchedule.status.in_(OCCUPYING),
        ))
        if when in {_utc(t) for t in rows.scalars()}:
            raise ValueError("Another video on this channel already has that time.")
        schedule.scheduled_time = when
        schedule.slot_name = when.astimezone(TimezoneHelper.KOLKATA_TZ).strftime("%H:%M")

    @classmethod
    async def describe(cls, db: AsyncSession, schedule: PublishSchedule, text: str) -> None:
        """Change a description, also on YouTube when the video is already there."""
        text = text.strip()
        if "<" in text or ">" in text:
            raise ValueError("YouTube does not allow < or > in a description.")
        if schedule.status in (UPLOADED, "published") and not schedule.is_mock:
            channel = await db.get(Channel, schedule.channel_id)
            if channel.platform != "youtube":
                raise ValueError("Instagram captions can only be changed in the Instagram app.")
            account = await db.get(YouTubeAccount, channel.youtube_account_id) if channel.youtube_account_id else None
            if not account or YOUTUBE_EDIT_SCOPE not in (account.scopes or ""):
                raise ValueError(f"Press Reconnect on '{channel.name}' once, so VANTYX may edit its videos.")
            token = await DistributionService.get_valid_access_token(db, account)
            video_id = schedule.youtube_video_id
            await db.commit()
            await edit_youtube_description(token, video_id, text)
        schedule.description = text

    @staticmethod
    async def queue(db: AsyncSession, limit: int = 100) -> List[tuple[PublishSchedule, Channel]]:
        rows = await db.execute(
            select(PublishSchedule, Channel)
            .join(Channel, Channel.id == PublishSchedule.channel_id)
            .where(PublishSchedule.status != "cancelled")
            .order_by(PublishSchedule.scheduled_time.desc())
            .limit(limit)
        )
        return [(s, c) for s, c in rows.all()]

    # ---------------- Publishing ----------------

    @staticmethod
    async def due_schedules(db: AsyncSession) -> List[PublishSchedule]:
        """Approved videos to post now, including YouTube videos that can be handed over early.

        Free schedulers run late, sometimes by hours. YouTube publishes on time by itself once it has the video.
        """
        now = datetime.now(timezone.utc)
        resting = select(PublishSchedule.channel_id).where(
            PublishSchedule.channel_id.is_not(None), PublishSchedule.status == "scheduled",
            PublishSchedule.error_message.is_not(None), PublishSchedule.updated_at > now - LIMIT_REST,
        )
        rows = await db.execute(
            select(PublishSchedule)
            .outerjoin(Channel, Channel.id == PublishSchedule.channel_id)
            .where(
                PublishSchedule.status == "scheduled",
                or_(PublishSchedule.channel_id.is_(None), PublishSchedule.channel_id.not_in(resting)),
                or_(
                    PublishSchedule.scheduled_time <= now,
                    and_(
                        Channel.platform == "youtube", Channel.is_active.is_(True),
                        PublishSchedule.privacy_status == "public",
                        PublishSchedule.scheduled_time <= now + UPLOAD_AHEAD,
                    ),
                ),
            )
            .order_by(PublishSchedule.scheduled_time.asc())
        )
        return list(rows.scalars())

    @staticmethod
    async def settle_uploaded(db: AsyncSession) -> None:
        """Mark videos as posted once YouTube has made them public."""
        await db.execute(
            update(PublishSchedule)
            .where(PublishSchedule.status == UPLOADED, PublishSchedule.scheduled_time <= datetime.now(timezone.utc))
            .values(status="published")
        )
        await db.commit()

    @staticmethod
    async def forget_removed(db: AsyncSession, channel: Channel) -> int:
        """Drop videos the owner deleted or hid on YouTube, which frees their posting times. Returns how many."""
        rows = list((await db.execute(select(PublishSchedule).where(
            PublishSchedule.channel_id == channel.id, PublishSchedule.status.in_((UPLOADED, "published")),
            PublishSchedule.is_mock.is_(False), PublishSchedule.youtube_video_id.is_not(None),
            PublishSchedule.privacy_status == "public",
        ).order_by(PublishSchedule.scheduled_time.desc()).limit(50))).scalars())
        account = await db.get(YouTubeAccount, channel.youtube_account_id) if channel.youtube_account_id else None
        if not rows or not account or account.channel_id != channel.external_id:
            return 0
        token = await DistributionService.get_valid_access_token(db, account)
        planned = {row.id: row.youtube_video_id for row in rows}
        await db.commit()
        there = await planned_youtube_videos(token, list(planned.values()))
        gone = [schedule_id for schedule_id, video_id in planned.items() if video_id not in there]
        if gone:
            await db.execute(update(PublishSchedule).where(
                PublishSchedule.id.in_(gone), PublishSchedule.status.in_((UPLOADED, "published"))
            ).values(status="cancelled"))
            await db.commit()
            logger.info(f"[Channels] {channel.name}: {len(gone)} videos were removed on YouTube, so their times are free")
        return len(gone)

    @staticmethod
    async def fail_interrupted(db: AsyncSession) -> None:
        """Surface uploads cut off by a restart. Never auto-retried, to avoid posting twice."""
        await db.execute(
            update(PublishSchedule)
            .where(
                PublishSchedule.channel_id.is_not(None),
                PublishSchedule.status == "publishing",
                PublishSchedule.updated_at < datetime.now(timezone.utc) - STUCK_AFTER,
            )
            .values(
                status="failed",
                error_message="The upload was interrupted. Check the channel before retrying: it may already be posted.",
            )
        )
        await db.commit()

    @classmethod
    async def publish(cls, db: AsyncSession, schedule: PublishSchedule, force_mock: bool = False) -> PublishSchedule:
        """Post one approved video to its own channel."""
        # Atomic claim: the scheduler and the cron endpoint can both see the same due row.
        claim = await db.execute(
            update(PublishSchedule)
            .where(PublishSchedule.id == schedule.id, PublishSchedule.status == "scheduled")
            .values(status="publishing", retry_count=PublishSchedule.retry_count + 1)
        )
        await db.commit()
        await db.refresh(schedule)
        if claim.rowcount != 1:
            raise ValueError(f"Schedule #{schedule.id} is '{schedule.status}', so it was not published.")

        upload = UploadJob(schedule_id=schedule.id, attempt_number=schedule.retry_count, status="uploading")
        db.add(upload)
        await db.commit()
        try:
            channel = await db.get(Channel, schedule.channel_id)
            job = await db.get(RenderJob, schedule.render_job_id)
            if not channel or not channel.is_active:
                raise PublishError("This channel is paused or was removed.")
            if not job or job.is_synthetic:
                raise PublishError("The video is missing or is test footage.")

            when = _utc(schedule.scheduled_time)
            early = (
                channel.platform == "youtube" and schedule.privacy_status == "public"
                and when > datetime.now(timezone.utc) + MIN_LEAD
            )
            mock = force_mock or cls.is_mock(channel)
            if mock:
                fake = f"mock_{uuid.uuid4().hex[:11]}"
                result = PublishResult(fake, f"https://example.invalid/{channel.platform}/{fake}")
            elif not channel.is_connected:
                raise PublishError(f"Connect '{channel.name}' first.")
            elif channel.platform == "youtube":
                result = await cls._publish_youtube(db, channel, job, schedule, when if early else None)
            else:
                result = await cls._publish_instagram(db, channel, job, schedule)

            schedule.youtube_video_id = result.external_id
            schedule.publish_url = result.url
            schedule.is_mock = mock
            schedule.status = UPLOADED if early else "published"
            schedule.error_message = None
            upload.status = "verified"
        except DailyLimitError as exc:  # keep the video waiting, and never for a time that has passed
            logger.warning(f"[Channels] {channel.name}: {exc}")
            schedule.status, schedule.error_message = "scheduled", str(exc)
            if _utc(schedule.scheduled_time) <= datetime.now(timezone.utc) + MIN_LEAD:
                schedule.scheduled_time, schedule.slot_name = await cls._next_slot(db, channel)
            upload.status, upload.error_detail = "failed", str(exc)
        except Exception as exc:
            logger.error(f"[Channels] Publishing #{schedule.id} failed: {type(exc).__name__}")
            schedule.status = "failed"
            schedule.error_message = (
                str(exc) if isinstance(exc, (PublishError, ValueError)) else f"Upload failed ({type(exc).__name__})."
            )
            upload.status = "failed"
            upload.error_detail = schedule.error_message
        upload.completed_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(schedule)
        return schedule

    @staticmethod
    async def _is_ai_generated(db: AsyncSession, job: RenderJob) -> bool:
        source = await db.get(VideoSource, job.source_id)
        return bool(source and source.discovery_method == "ai_story")

    @staticmethod
    async def _publish_youtube(
        db: AsyncSession, channel: Channel, job: RenderJob, schedule: PublishSchedule,
        publish_at: Optional[datetime],
    ) -> PublishResult:
        from app.modules.storage.persistent_storage import PersistentStorageService

        account = await db.get(YouTubeAccount, channel.youtube_account_id)
        if not account or account.channel_id != channel.external_id:
            raise PublishError(f"Reconnect '{channel.name}': its YouTube login no longer matches.")
        token = await DistributionService.get_valid_access_token(db, account)
        path = await PersistentStorageService.ensure_local_media_available(job)
        if not path or not os.path.exists(path):
            raise PublishError("The video file is missing.")
        tags = [t.strip() for t in (schedule.tags or "").split(",") if t.strip()]
        ai_generated = await ChannelService._is_ai_generated(db, job)
        # Hand the connection back: losing it mid-upload would record a posted video as failed
        await db.commit()
        return await publish_youtube(
            token, path, schedule.title, schedule.description or "", tags, schedule.privacy_status,
            ai_generated=ai_generated, publish_at=publish_at,
        )

    @staticmethod
    async def _publish_instagram(
        db: AsyncSession, channel: Channel, job: RenderJob, schedule: PublishSchedule
    ) -> PublishResult:
        from app.modules.storage.persistent_storage import PersistentStorageService

        # Instagram downloads the file itself, so it needs a reachable link.
        video_url = await PersistentStorageService.temporary_url(job)
        if not video_url:
            raise PublishError("Instagram needs the video in cloud storage. Set up Backblaze B2 or Supabase first.")
        token = decrypt_token(channel.access_token)
        if channel.token_expiry and _utc(channel.token_expiry) - datetime.now(timezone.utc) < INSTAGRAM_REFRESH_BEFORE:
            token, channel.token_expiry = await InstagramClient.refresh(token)
            channel.access_token = encrypt_token(token)
            await db.commit()
        caption = f"{schedule.title}\n\n{schedule.description or ''}".strip()[:2200]
        ai_generated = await ChannelService._is_ai_generated(db, job)
        await db.commit()  # see _publish_youtube
        return await InstagramClient.publish_reel(
            token, channel.external_id, video_url, caption, ai_generated=ai_generated,
        )
