"""The call ringer (plan 7.2 B7): one tick every `interval_s` seconds until cancelled. It widens
rings, speaks the guest's highest reached line, and publishes what changed after each commit."""

import asyncio
import logging

from app.use_cases import calls

log = logging.getLogger(__name__)


async def run_call_ringer(app, *, interval_s: int) -> None:  # type: ignore[no-untyped-def]
    from app.db import SessionLocal

    while True:
        await asyncio.sleep(interval_s)
        try:
            async with SessionLocal() as db:
                changes = await calls.ring_tick(db, now=app.state.clock.now())
                await db.commit()
        except Exception:
            log.exception("call ring tick failed")
            continue
        for change in changes:
            calls.publish_call_change(app.state.hub, change)
