from datetime import UTC, datetime

import pytest

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db import chat_repo
from app.domain.enums import MessageRole

RSV = "rsv-3eeb36b503f1"


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


async def test_messages_with_the_same_timestamp_keep_the_order_they_were_written(db, directory):
    """A frozen (simulated) clock gives many messages the same `at`; order must follow writing."""
    at = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
    conv = await chat_repo.create_conversation(db, RSV, "en", at)
    roles = [MessageRole.guest, MessageRole.agent, MessageRole.guest, MessageRole.agent]
    for i, role in enumerate(roles):
        await chat_repo.add_message(db, conversation_id=conv.id, role=role, text=str(i), at=at)
    await db.commit()
    listed = await chat_repo.list_messages(db, conv.id)
    assert [m.text for m in listed if m.text in "0123"] == ["0", "1", "2", "3"]
    recent = await chat_repo.recent_messages(db, conv.id)
    assert [m.text for m in recent if m.text in "0123"] == ["0", "1", "2", "3"]
