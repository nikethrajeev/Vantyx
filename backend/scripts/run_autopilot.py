"""Make videos for every automatic channel. Run by .github/workflows/autopilot.yml."""

import asyncio
import sys

from app.db.session import get_async_session_maker, init_db
from app.modules.autopilot.service import Autopilot


async def main() -> int:
    await init_db()
    async with get_async_session_maker()() as db:
        run = await Autopilot.run(db)
        print(f"Videos made: {run.videos_made}")
        for problem in run.problems:
            print(f"::warning::{problem}")
        # Only fail the workflow (and email the owner) when nothing worked
        return 1 if run.problems and not run.videos_made else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
