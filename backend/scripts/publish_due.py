"""Post every approved video whose time has come. Run by .github/workflows/publish.yml."""

import asyncio
import sys

from app.api.v1.endpoints.distribution import _publish_due
from app.modules.autopilot.service import start_if_needed
from app.db.session import get_async_session_maker, init_db


async def main() -> int:
    await init_db()
    async with get_async_session_maker()() as db:
        result = await _publish_due(db)
        if await start_if_needed(db):
            print("Started a video run")
    failed = [r for r in result["results"] if r["status"] == "failed"]
    print(f"Due: {result['total_due']}, failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
