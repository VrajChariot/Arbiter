import uuid

import pytest
from sqlalchemy import select

from app.adapters.db.models import Conversation, Message, Suggestion, Ticket, User
from app.domain.auth import Role, StaffMe
from app.domain.console import HumanMessageBody
from app.domain.enums import ConversationOwner, MessageRole, SuggestionOutcome
from app.realtime.hub import Hub
from app.use_cases import ownership
from app.use_cases.ownership import ConsoleConflict
from app.use_cases.suggestions import precompute_suggestions
from tests.fakes import FakeLLM
from tests.use_cases.test_handle_guest_message import decision, directory, turn  # noqa: F401

pytestmark = pytest.mark.usefixtures("directory")


async def _staff(db, name: str) -> StaffMe:
    user = User(
        id=uuid.uuid4(),
        email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@arbiter.test",
        name=name,
        role=Role.specialist,
        team="operations",
    )
    db.add(user)
    await db.commit()
    return StaffMe(id=user.id, email=user.email, name=user.name, role=user.role, team=user.team)


async def _conversation(db, llm, playbook, now) -> Conversation:
    result = await turn(db, llm, playbook, "Hello, is the pool open?", now)
    await db.commit()
    return await db.get(Conversation, result.conversation_id)


def _pests_llm() -> FakeLLM:
    """A guest with a pest problem: opens one ticket, which the staff reply attaches to."""
    return FakeLLM([decision("new_issue", "pests", summary="Pests")])


async def _ticket(db, conversation: Conversation) -> Ticket:
    return (
        await db.execute(select(Ticket).where(Ticket.conversation_id == conversation.id))
    ).scalar_one()


def _options(prefix: str) -> list[dict[str, str]]:
    return [{"text": f"{prefix} {i}", "chip": f"chip {i}", "reason": "because"} for i in range(3)]


async def test_takeover_is_exclusive_and_idempotent(db, playbook, now):
    ana = await _staff(db, "Ana")
    ben = await _staff(db, "Ben")
    conversation = await _conversation(
        db, FakeLLM([decision("question", reply="Yes.")]), playbook, now
    )

    await ownership.takeover(db, conversation.id, ana, now)
    await db.commit()
    again = await ownership.takeover(db, conversation.id, ana, now)  # idempotent for the owner
    assert again.conversation.owner == ConversationOwner.human
    await db.commit()

    with pytest.raises(ConsoleConflict, match="Already handled by Ana"):
        await ownership.takeover(db, conversation.id, ben, now)


async def test_only_owner_can_send_and_release(db, playbook, now):
    ana = await _staff(db, "Ana")
    ben = await _staff(db, "Ben")
    conversation = await _conversation(db, _pests_llm(), playbook, now)
    ticket = await _ticket(db, conversation)
    body = HumanMessageBody(text="We will check.")

    with pytest.raises(ConsoleConflict, match="Take over"):
        await ownership.send_human(db, ticket, ana, body, now, playbook)

    await ownership.takeover(db, conversation.id, ana, now)
    await db.commit()
    with pytest.raises(ConsoleConflict):
        await ownership.release(db, conversation.id, ben, "", now)

    message, channel = await ownership.send_human(db, ticket, ana, body, now, playbook)
    await db.commit()
    assert message.role == MessageRole.human
    assert channel == "chat"


async def test_handback_note_is_consumed_once_by_the_agent(db, playbook, now):
    ana = await _staff(db, "Ana")
    conversation = await _conversation(db, _pests_llm(), playbook, now)
    await ownership.takeover(db, conversation.id, ana, now)
    await ownership.nudge(db, conversation.id, ana, "Offer a late checkout", now)
    await ownership.release(db, conversation.id, ana, "", now)
    await db.commit()

    first = await ownership.consume_agent_notes(db, conversation.id)
    await db.commit()
    assert sorted(first) == sorted(["Ana handed back to the agent", "Offer a late checkout"])
    assert await ownership.consume_agent_notes(db, conversation.id) == []


async def test_suggestion_outcome_accepted_then_edited(db, playbook, now):
    ana = await _staff(db, "Ana")
    conversation = await _conversation(db, _pests_llm(), playbook, now)
    ticket = await _ticket(db, conversation)
    await ownership.takeover(db, conversation.id, ana, now)
    first = Suggestion(
        id=uuid.uuid4(), conversation_id=conversation.id, options=_options("A"), created_at=now
    )
    second = Suggestion(
        id=uuid.uuid4(), conversation_id=conversation.id, options=_options("B"), created_at=now
    )
    db.add_all([first, second])
    await db.commit()

    await ownership.send_human(
        db,
        ticket,
        ana,
        HumanMessageBody(text="A 1", suggestion_id=first.id, option_index=1),
        now,
        playbook,
    )
    await ownership.send_human(
        db,
        ticket,
        ana,
        HumanMessageBody(text="my own words", suggestion_id=second.id, option_index=0),
        now,
        playbook,
    )
    await db.commit()
    await db.refresh(first)
    await db.refresh(second)
    assert first.outcome == SuggestionOutcome.accepted
    assert second.outcome == SuggestionOutcome.edited
    assert second.chosen_text == "my own words"


async def test_precompute_stores_three_options_and_ignores_stale_ones(
    db, session_factory, playbook, now
):
    ana = await _staff(db, "Ana")
    conversation = await _conversation(db, _pests_llm(), playbook, now)
    await ownership.takeover(db, conversation.id, ana, now)
    await db.commit()
    stale = Suggestion(
        id=uuid.uuid4(), conversation_id=conversation.id, options=_options("old"), created_at=now
    )
    db.add(stale)
    await db.commit()

    hub = Hub()
    llm = FakeLLM([{"options": _options("new")}])
    await precompute_suggestions(
        session_factory,
        llm=llm,
        playbook=playbook,
        hub=hub,
        conversation_id=conversation.id,
        now=now,
    )

    async with session_factory() as check:
        rows = (
            (
                await check.execute(
                    select(Suggestion).where(Suggestion.conversation_id == conversation.id)
                )
            )
            .scalars()
            .all()
        )
        old = next(r for r in rows if r.id == stale.id)
        fresh = next(r for r in rows if r.id != stale.id)
        assert old.outcome == SuggestionOutcome.ignored
        assert fresh.outcome is None
        assert [o["text"] for o in fresh.options] == ["new 0", "new 1", "new 2"]
        messages = (
            (await check.execute(select(Message).where(Message.conversation_id == conversation.id)))
            .scalars()
            .all()
        )
        assert all(m.role != MessageRole.system or m.text for m in messages)
