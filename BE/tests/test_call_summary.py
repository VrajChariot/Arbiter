import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.adapters.db.models import Message, Notification, TaskRow
from app.domain.enums import MessageRole
from app.main import app
from app.ports.llm import LLMError
from tests.api.test_calls import _as, _call_row
from tests.api.test_guest import guest_session  # noqa: F401
from tests.api.test_ticket_copilot import _claimed_call, _drain_background  # noqa: F401
from tests.fakes import FakeLLM

pytestmark = pytest.mark.usefixtures("guest_session")


async def _wait_for_summary(c, call_id: str) -> dict:
    """Polls the summary route until the background run has stored the summary."""
    for _ in range(150):
        r = await c.get(f"/api/calls/{call_id}/summary")
        assert r.status_code == 200, r.text
        summary = r.json()
        if summary["summary"] is not None:
            return summary
        await asyncio.sleep(0.02)
    raise AssertionError("summary was never stored")


async def test_summary_falls_back_to_the_transcript_when_the_model_fails(client, db):
    _, call_id, _, other, _ = await _claimed_call(client, db)
    app.state.llm = FakeLLM([LLMError("down")])
    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        summary = await _wait_for_summary(c, call_id)
    assert summary["summary"]
    assert summary["follow_ups"] == []
    assert summary["state"] == "ended"


async def test_notify_only_follow_up_pings_the_team_without_a_task(client, db):
    _, call_id, _, other, maint = await _claimed_call(client, db)
    app.state.llm = FakeLLM(
        [
            {
                "summary": "Guest asked about the boiler.",
                "outcome": "Maintenance to look at it.",
                "follow_ups": [{"team": "maintenance", "reason": "Boiler", "needs_call": False}],
            }
        ]
    )
    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        summary = await _wait_for_summary(c, call_id)

    [follow_up] = summary["follow_ups"]
    assert follow_up["pinged"] is True
    assert follow_up["task_id"] is None
    notes = (
        (await db.execute(select(Notification).where(Notification.user_id == maint.id)))
        .scalars()
        .all()
    )
    assert [n.kind for n in notes] == ["call_follow_up"]
    call_tasks = await db.execute(select(TaskRow).where(TaskRow.title.like("Call requested%")))
    assert call_tasks.scalars().all() == []


async def test_transcript_uses_the_call_bounds_not_message_times(client, db):
    """The app clock can run far from the DB clock; messages stamped years back still count."""
    ticket, call_id, _, other, _ = await _claimed_call(client, db)
    old = datetime(2020, 1, 1, tzinfo=UTC)
    db.add_all(
        [
            Message(
                id=uuid.uuid4(),
                conversation_id=ticket.conversation_id,
                role=MessageRole.guest,
                text="The boiler is banging",
                at=old,
            ),
            Message(
                id=uuid.uuid4(),
                conversation_id=ticket.conversation_id,
                role=MessageRole.system,
                text="internal note",
                at=old,
            ),
        ]
    )
    await db.commit()
    app.state.llm = FakeLLM([LLMError("down")])
    async with _as(other) as c:
        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        summary = await _wait_for_summary(c, call_id)
    texts = [t["text"] for t in summary["transcript"]]
    assert "The boiler is banging" in texts
    assert "internal note" not in texts


async def test_call_summary_is_stored_after_the_call_ends(client, db):
    ticket, call_id, _, other, _ = await _claimed_call(client, db)
    app.state.llm = FakeLLM(
        [
            {
                "summary": "Guest reports no hot water.",
                "outcome": "Plumber booked.",
                "follow_ups": [{"team": "maintenance", "reason": "Boiler", "needs_call": True}],
            }
        ]
    )
    async with _as(other) as c:
        r = await c.get(f"/api/calls/{call_id}/summary")
        assert r.status_code == 200, r.text
        assert r.json()["summary"] is None
        assert r.json()["transcript"] == []

        r = await c.post(f"/api/calls/{call_id}/end")
        assert r.status_code == 200, r.text
        summary = await _wait_for_summary(c, call_id)
    assert summary["summary"] == "Guest reports no hot water."
    assert summary["outcome"] == "Plumber booked."
    assert summary["state"] == "ended"
    texts = [t["text"] for t in summary["transcript"]]
    assert "It is freezing in here" in texts
    [follow_up] = summary["follow_ups"]
    assert follow_up["team"] == "maintenance"
    assert follow_up["needs_call"] is True
    assert follow_up["task_id"] is not None

    call = await _call_row(db, call_id)
    assert call.summary_at is not None
