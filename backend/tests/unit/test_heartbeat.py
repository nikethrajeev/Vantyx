"""The live server looks for work by itself while it is awake."""

import asyncio

from app.api.v1.endpoints import distribution
from app.core import heartbeat
from app.core.config import settings


async def test_it_keeps_checking_even_after_a_failure(monkeypatch):
    checks = []

    async def check():
        checks.append(1)
        if len(checks) == 1:
            raise RuntimeError("database asleep")

    monkeypatch.setattr(distribution, "_publish_due_in_background", check)
    monkeypatch.setattr(heartbeat, "FIRST_CHECK_SECONDS", 0)
    monkeypatch.setattr(heartbeat, "CHECK_EVERY_SECONDS", 0)

    heartbeat.start()
    assert heartbeat._task is None  # not on a developer's computer

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    heartbeat.start()
    await asyncio.sleep(0.05)
    await heartbeat.stop()
    seen = len(checks)
    assert seen >= 2 and heartbeat._task is None
    await asyncio.sleep(0.02)
    assert len(checks) == seen
