"""Looks for work whenever the server is awake.

The free server sleeps without visitors, so any visit, such as an hourly timer opening the health page, is enough to
post due videos and to start a video run. The visitor needs no secret and cannot trigger more than this.
"""

import asyncio
from typing import Optional

from app.core.config import settings
from app.core.logging import logger

FIRST_CHECK_SECONDS = 20  # let the server answer its first visitors
CHECK_EVERY_SECONDS = 20 * 60
_task: Optional[asyncio.Task] = None


async def _beat() -> None:
    from app.api.v1.endpoints.distribution import _publish_due_in_background

    await asyncio.sleep(FIRST_CHECK_SECONDS)
    while True:
        try:
            await _publish_due_in_background()
            logger.info("[Heartbeat] Checked for due videos and empty posting times")
        except Exception as exc:
            logger.error(f"[Heartbeat] Check failed: {type(exc).__name__}")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


def start() -> None:
    """Only the live server works by itself, never a developer's computer."""
    global _task
    if settings.is_production and _task is None:
        _task = asyncio.create_task(_beat(), name="vantyx_heartbeat")


async def stop() -> None:
    global _task
    if _task:
        _task.cancel()
        await asyncio.gather(_task, return_exceptions=True)
        _task = None
