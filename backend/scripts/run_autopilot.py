"""Make videos for every automatic channel. Run by .github/workflows/autopilot.yml."""

import asyncio
import os
import sys

from app.api.v1.endpoints.distribution import _publish_due
from app.db.session import get_async_session_maker, init_db
from app.modules.autopilot import recordings
from app.modules.autopilot.service import Autopilot


async def main() -> int:
    await init_db()
    async with get_async_session_maker()() as db:
        print(f"Clips made from your recordings: {await recordings.process_waiting(db)}")
        if os.getenv("ONLY") == "recordings":
            return 0  # problems are shown on the Channels page
        run = await Autopilot.run(db)
        print(f"Videos made: {run.videos_made}")
        for problem in run.problems:
            print(f"::warning::{problem}")
        # Hand finished videos to YouTube right away, so it can publish them exactly on time
        posted = await _publish_due(db)
        for result in posted["results"]:
            print(f"Schedule #{result['schedule_id']}: {result['status']}")
        # Only fail the workflow (and email the owner) when nothing worked
        return 1 if run.problems and not run.videos_made else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
