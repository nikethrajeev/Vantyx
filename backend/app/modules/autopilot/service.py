"""Keeps every automatic channel's upcoming posting times filled with new videos."""

import asyncio
import random
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import logger
from app.db.models.automation import AutomationRun
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.modules.autopilot import audit, clips, compare, insights, recordings, stories
from app.modules.autopilot.gameplay import Gameplay
from app.modules.autopilot.llm import AIError
from app.modules.autopilot.recordings import OWN
from app.modules.channels.service import ChannelService
from app.modules.production.quality_gate import QualityControlService
from app.modules.production.service import ProductionService
from app.modules.storage.persistent_storage import PersistentStorageService
from app.schemas.production import RenderSettingsInput

STORY, CLIP = "ai_story", "reusable_clip"
KEEP_POSTED_FOR = timedelta(days=14)
STALE_RUN = timedelta(hours=3)
BAD_VIDEOS = 2  # so many videos may fail their last check before a channel has to wait for the next run
START_EVERY = timedelta(hours=5)
_last_start: Optional[datetime] = None  # a new GitHub run takes minutes to appear in the database


class SetupError(RuntimeError):
    """The owner still has to provide something."""


def missing_setup(channel: Channel) -> List[str]:
    missing = []
    if not settings.GEMINI_API_KEY:
        missing.append("GEMINI_API_KEY")
    if channel.content_mode == "stories" and not set(channel.story_types or ["?"]) <= {"animated", "crazy"} and not settings.PIXABAY_API_KEY:
        missing.append("PIXABAY_API_KEY")
    only_topic = channel.content_mode == "stories" and channel.story_types == ["topic"]
    if (channel.content_mode == "clips" or only_topic) and not (channel.topic or "").strip():
        missing.append("a topic for the channel")
    if settings.is_production and not PersistentStorageService.is_cloud_storage_configured():
        missing.append("cloud storage keys")
    if not ChannelService.is_mock(channel) and not channel.is_connected:
        missing.append("the channel's login (press Connect)")
    return missing


async def _forget_removed(db: AsyncSession, channel_id: int) -> None:
    """YouTube being unreachable must not stop anything."""
    try:
        channel = await db.get(Channel, channel_id)
        if channel.platform == "youtube" and channel.is_connected:
            await ChannelService.forget_removed(db, channel)
    except Exception as exc:
        await Autopilot._reset(db)
        logger.warning(f"[Autopilot] Could not check for removed videos: {type(exc).__name__}")


async def start_if_needed(db: AsyncSession) -> bool:
    """Start a video run on GitHub when one is due. Called from every scheduled wake-up, because GitHub skips many of them."""
    global _last_start
    now = datetime.now(timezone.utc)
    if not (settings.GITHUB_REPOSITORY and settings.GITHUB_WORKFLOW_PAT):
        return False
    if _last_start and now - _last_start < timedelta(hours=1):
        return False
    last = (await db.execute(select(func.max(AutomationRun.created_at)))).scalar()
    if last and now - (last if last.tzinfo else last.replace(tzinfo=timezone.utc)) < START_EVERY:
        return False
    automatic = select(Channel).where(Channel.is_active.is_(True), Channel.content_mode != "manual")
    for channel_id in [c.id for c in (await db.execute(automatic)).scalars()]:
        await _forget_removed(db, channel_id)
    channels = (await db.execute(automatic)).scalars().all()
    ahead = timedelta(hours=settings.AUTOPILOT_HOURS_AHEAD)
    if not any([await ChannelService.count_free_slots(db, channel, ahead) for channel in channels]):
        return False
    from app.core.github_dispatch import dispatch_workflow

    started, message = await dispatch_workflow("autopilot.yml", {})
    if started:
        _last_start = now
    else:
        logger.error(f"[Autopilot] Could not start a run: {message}")
    return started


class Autopilot:
    _libraries: Dict[int, List[Gameplay]] = {}  # fetched once per channel and run
    _folder: Optional[Path] = None
    _studied: Dict[int, insights.Insights] = {}  # one look at YouTube per channel and run

    @classmethod
    async def run(cls, db: AsyncSession) -> AutomationRun:
        """One pass over all automatic channels. One channel's trouble never stops the others."""
        await cls._close_stale_runs(db)
        cls._studied, cls._libraries = {}, {}
        cls._folder = Path(tempfile.mkdtemp(prefix="gameplay"))
        run = AutomationRun(problems=[])
        db.add(run)
        await db.commit()
        run_id = run.id
        problems: List[str] = []
        made = 0
        bad: Dict[int, int] = {}

        rows = await db.execute(
            select(Channel.id, Channel.name)
            .where(Channel.is_active.is_(True), Channel.content_mode != "manual")
            .order_by(Channel.id)
        )
        # Channels take turns, so the limit per run is shared fairly
        waiting = [(channel_id, name) for channel_id, name in rows.all()]
        for channel_id, _ in waiting:
            await _forget_removed(db, channel_id)
        while waiting and made < settings.AUTOPILOT_MAX_VIDEOS_PER_RUN:
            still_waiting = []
            for channel_id, name in waiting:
                if made >= settings.AUTOPILOT_MAX_VIDEOS_PER_RUN:
                    break
                try:
                    count = await cls._fill_one(db, channel_id)
                    made += count
                    if count:
                        still_waiting.append((channel_id, name))
                except audit.AuditError as exc:  # only this one video was bad, so make another
                    await cls._reset(db)
                    logger.warning(f"[Autopilot] {name}: {exc}")
                    bad[channel_id] = bad.get(channel_id, 0) + 1
                    if bad[channel_id] <= BAD_VIDEOS:
                        still_waiting.append((channel_id, name))
                    else:
                        problems.append(f"{name}: {exc}"[:400])
                except Exception as exc:
                    await cls._reset(db)
                    known = isinstance(exc, (SetupError, AIError, RuntimeError, ValueError))
                    logger.error(f"[Autopilot] {name}: {exc}", exc_info=not known)
                    problems.append(f"{name}: {exc if known else type(exc).__name__}"[:400])
            waiting = still_waiting

        shutil.rmtree(cls._folder, ignore_errors=True)
        try:
            await cls._free_storage(db)
        except Exception as exc:
            await cls._reset(db)
            logger.warning(f"[Autopilot] Storage cleanup skipped: {exc}")

        run = await db.get(AutomationRun, run_id)
        run.videos_made, run.problems = made, problems
        run.status = "problems" if problems else "ok"
        run.finished_at = datetime.now(timezone.utc)
        await db.commit()
        return run

    @staticmethod
    async def _reset(db: AsyncSession) -> None:
        """Make the session usable again, even when the database has dropped the connection."""
        try:
            await db.rollback()
        except Exception:
            await db.invalidate()

    @staticmethod
    async def _close_stale_runs(db: AsyncSession) -> None:
        rows = await db.execute(select(AutomationRun).where(
            AutomationRun.status == "running", AutomationRun.created_at < datetime.now(timezone.utc) - STALE_RUN
        ))
        for run in rows.scalars():
            run.status, run.problems = "problems", ["This run was cut off before it finished."]
        await db.commit()

    @classmethod
    async def _fill_one(cls, db: AsyncSession, channel_id: int) -> int:
        """Make the next video (or the clips from one video) if the channel needs any."""
        channel = await db.get(Channel, channel_id)
        needed = await ChannelService.count_free_slots(db, channel, timedelta(hours=settings.AUTOPILOT_HOURS_AHEAD))
        if needed == 0:
            return 0
        missing = missing_setup(channel)
        if missing:
            raise SetupError("Still needed: " + ", ".join(missing))
        if channel.content_mode == "stories":
            return await cls._add_story(db, channel)
        return await cls._add_clips(db, channel, min(needed, 3))

    # ---------------- Stories ----------------

    @classmethod
    async def _add_story(cls, db: AsyncSession, channel: Channel) -> int:
        recent = list((await db.execute(
            select(VideoSource).where(VideoSource.discovery_method == STORY).order_by(VideoSource.id.desc()).limit(150)
        )).scalars())
        avoid = list(dict.fromkeys(t for s in recent for t in (s.title, (s.raw_metadata or {}).get("topic")) if t))
        kinds = [
            k for k in stories.STORY_TYPES
            if (k in channel.story_types if channel.story_types else k not in ("topic", "crazy")) and (k != "topic" or channel.topic)
        ]
        made_here = sum(1 for s in recent if (s.raw_metadata or {}).get("channel_id") == channel.id)

        # Commit before slow work: it hands the database connection back instead of leaving it to time out
        await db.commit()
        if channel.id not in cls._studied:
            cls._studied[channel.id] = await insights.study(db, channel, kinds)
        learned = cls._studied[channel.id]
        kinds = learned.kind_order(kinds)
        if channel.id not in cls._libraries:
            cls._libraries[channel.id] = await recordings.fetch_library(db, channel.id, cls._folder)
        library = cls._libraries[channel.id]
        if made_here % 2 == 0 and len({game.label for game in library if game.label}) > 1:
            return await cls._add_comparison(db, channel, library)
        story = None
        for offset in range(len(kinds)):  # rotate, and move on when a kind has nothing suitable today
            kind = kinds[(made_here + offset) % len(kinds)]
            story = await stories.write_story(kind, channel.topic or "", avoid, learned.notes(kind))
            if story:
                break
        if not story:
            raise RuntimeError("No suitable story was found this time.")

        name = f"story_{uuid.uuid4().hex[:12]}"
        path = Path(settings.EXPORT_DIR).resolve() / f"{name}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        length = await stories.make_story_video(story, channel.voice or "", path, library)
        if story.kind in ("topic", "animated", "crazy"):
            await audit.check(path)
        source = await cls._add_source(
            db, name, story.title, story.description, STORY, "https://pixabay.com", length,
            {"channel_id": channel.id, "topic": story.topic, "kind": story.kind, "hashtags": story.hashtags},
            attribution=story.credit or None, license_note="Original AI-written script and voice; "
            + ("drawn by VANTYX." if story.scenes else "Pixabay Content License footage."),
        )
        return await cls._queue_whole(db, channel, source, story.title, length, path)

    @classmethod
    async def _add_comparison(cls, db: AsyncSession, channel: Channel, library: List[Gameplay]) -> int:
        """Two games from the library above each other, with new commentary."""
        games: Dict[str, Gameplay] = {}
        for game in random.sample(library, len(library)):
            if game.label:
                games.setdefault(game.label, game)
        pair = [games[label] for label in sorted(random.sample(list(games), 2))]  # the older game on top
        notes = await insights.owner_notes(db, channel)
        paths, durations, names = [g.path for g in pair], [g.duration for g in pair], [g.label for g in pair]
        plan = await compare.write_comparison(paths, durations, names, "", notes)
        name = f"story_{uuid.uuid4().hex[:12]}"
        path = Path(settings.EXPORT_DIR).resolve() / f"{name}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        length = await compare.make_comparison_video(plan, paths, durations, names, channel.voice or "", path)
        await audit.check(path)
        credits = list(dict.fromkeys(g.credit for g in pair if g.credit))
        source = await cls._add_source(
            db, name, plan.title, "\n\n".join([plan.description or plan.lines[0], *credits]), STORY, "own-library", length,
            {"channel_id": channel.id, "topic": plan.title, "kind": "comparison", "hashtags": []},
            attribution=" / ".join(credits) or None, license_note="Gameplay from the owner's library; original script, voice and music.",
        )
        return await cls._queue_whole(db, channel, source, plan.title, length, path)

    @classmethod
    async def _queue_whole(
        cls, db: AsyncSession, channel: Channel, source: VideoSource, title: str, length: float, path: Path
    ) -> int:
        clip = CandidateClip(
            source_id=source.id, start_time=0, end_time=length, duration_seconds=length,
            title_suggestion=title, overall_score=80, status="produced",
        )
        db.add(clip)
        await db.flush()
        job = await cls._save_video(db, clip, path)
        await ChannelService.schedule_render(db, job, await ChannelService.with_copies(db, channel.id))
        return 1

    @staticmethod
    async def _add_source(
        db: AsyncSession, key: str, title: str, description: str, method: str, url: str, length: float,
        metadata: Dict[str, Any], attribution: Optional[str], license_note: str,
    ) -> VideoSource:
        source = VideoSource(
            video_id=key, title=title[:512], description=description, source_url=url[:1024],
            duration_seconds=int(length), discovery_method=method, raw_metadata=metadata,
        )
        db.add(source)
        await db.flush()
        db.add(RightsRecord(
            source_id=source.id, permission_status="authorized", commercial_use_allowed=True,
            attribution_required=bool(attribution), attribution_text=(attribution or "")[:512] or None,
            license_documentation=license_note, verified_by="autopilot", verified_at=datetime.now(timezone.utc),
        ))
        await db.commit()
        return source

    @staticmethod
    async def _save_video(db: AsyncSession, clip: CandidateClip, path: Path) -> RenderJob:
        report = await asyncio.to_thread(QualityControlService.inspect_media_file, str(path))
        if not report.is_valid:
            raise RuntimeError(f"The video failed its quality check: {'; '.join(report.rejection_reasons)}")
        thumb = path.with_suffix(".jpg")
        await asyncio.to_thread(
            subprocess.run,
            [settings.get_ffmpeg_executable(), "-y", "-ss", "0.5", "-i", str(path), "-vframes", "1", str(thumb)],
            capture_output=True, timeout=60,
        )
        job = RenderJob(
            candidate_id=clip.id, source_id=clip.source_id, status="completed", progress_pct=100,
            output_file_path=str(path), thumbnail_path=str(thumb) if thumb.exists() else None,
            resolution=f"{stories.WIDTH}x{stories.HEIGHT}", layout_style="story", has_burned_subtitles=True,
        )
        db.add(job)
        await db.flush()
        job.storage_key, job.storage_url, job.thumbnail_storage_key = (
            await PersistentStorageService.upload_render_artifacts(job, str(path), str(thumb))
        )
        await db.commit()
        return job

    # ---------------- Clips ----------------

    @classmethod
    async def _add_clips(cls, db: AsyncSession, channel: Channel, wanted: int) -> int:
        used: Set[str] = set((await db.execute(
            select(VideoSource.video_id).where(VideoSource.discovery_method == CLIP)
        )).scalars())
        with tempfile.TemporaryDirectory() as tmp:
            topics = [t.strip() for t in channel.topic.split(",") if t.strip()]
            turn = await cls._sources_made(db, channel)
            await db.commit()  # see _add_story
            problem: Optional[Exception] = None
            for offset in range(min(len(topics), 3)):  # a topic with nothing new must not stop the channel
                try:
                    video, path, moments = await clips.find_moments(
                        topics[(turn + offset) % len(topics)], used, wanted, Path(tmp)
                    )
                    break
                except AIError:
                    raise
                except RuntimeError as exc:
                    problem = exc
            else:
                raise problem or SetupError("Give the channel a topic.")
            source = await cls._add_source(
                db, video.key, video.title, video.credit, CLIP, video.page_url, video.duration,
                {"channel_id": channel.id, "license": video.license},
                attribution=video.credit, license_note=f"{video.license}, recorded on {video.page_url}",
            )
            return await cls._render_moments(db, channel, source, path, moments)

    @staticmethod
    async def _render_moments(
        db: AsyncSession, channel: Channel, source: VideoSource, path: Path, moments: List[clips.Moment]
    ) -> int:
        """Cut each moment into a finished Short and queue it on the channel."""
        source.local_video_path = str(path)
        made, last_error = 0, None
        try:
            for moment in moments:
                clip = CandidateClip(
                    source_id=source.id, start_time=moment.start, end_time=moment.end,
                    duration_seconds=round(moment.end - moment.start, 2), title_suggestion=moment.title,
                    overall_score=80, status="approved", rationale=moment.description or None,
                )
                db.add(clip)
                await db.commit()
                try:
                    job = await ProductionService.execute_render(db, clip.id, RenderSettingsInput(
                        resolution="1080x1920", preset="fast", crf=20, hook_text=moment.hook,
                    ))
                    await ChannelService.schedule_render(db, job, await ChannelService.with_copies(db, channel.id))
                    made += 1
                except Exception as exc:
                    last_error = exc
                    logger.warning(f"[Autopilot] A clip from '{source.title}' failed: {exc}")
        finally:
            source.local_video_path = None  # the download is temporary
            await db.commit()
        if not made:
            raise RuntimeError(f"The clips could not be made: {last_error}")
        return made

    @staticmethod
    async def _sources_made(db: AsyncSession, channel: Channel) -> int:
        rows = await db.execute(select(VideoSource.raw_metadata).where(VideoSource.discovery_method == CLIP))
        return sum(1 for meta in rows.scalars() if (meta or {}).get("channel_id") == channel.id)

    # ---------------- Free storage ----------------

    @staticmethod
    async def _free_storage(db: AsyncSession) -> None:
        """Delete cloud copies of automatic videos two weeks after their last post, to stay in the free tier."""
        pending = select(PublishSchedule.render_job_id).where(
            PublishSchedule.status.in_(("awaiting_approval", "scheduled", "publishing", "failed"))
        )
        old = (
            select(PublishSchedule.render_job_id)
            .where(PublishSchedule.status == "published")
            .group_by(PublishSchedule.render_job_id)
            .having(func.max(PublishSchedule.updated_at) < datetime.now(timezone.utc) - KEEP_POSTED_FOR)
        )
        rows = await db.execute(
            select(RenderJob)
            .join(VideoSource, VideoSource.id == RenderJob.source_id)
            .where(
                VideoSource.discovery_method.in_((STORY, CLIP, OWN)), RenderJob.storage_key.is_not(None),
                RenderJob.id.in_(old), RenderJob.id.not_in(pending),
            )
            .limit(100)
        )
        for job in rows.scalars():
            result = await PersistentStorageService.cleanup_render_artifacts(job)
            if result["video_deleted"]:
                job.storage_key = job.storage_url = job.thumbnail_storage_key = None
                job.status = "archived"
        await db.commit()
