import uuid

import pytest
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Conversation, Message, Ticket, TicketEventRow
from app.domain.enums import TicketStatus
from app.use_cases.handle_guest_message import ThreadClosed, TurnResult, handle_guest_message
from tests.fakes import FakeLLM
from tests.use_cases.test_handle_guest_message import RSV, decision


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


async def _turn(
    db,
    llm,
    playbook,
    now,
    text: str,
    *,
    ticket_id: uuid.UUID | None = None,
    draft_conversation_id: uuid.UUID | None = None,
) -> TurnResult:
    return await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text=text,
        now=now,
        ticket_id=ticket_id,
        draft_conversation_id=draft_conversation_id,
    )


def _ticket_id(result: TurnResult) -> uuid.UUID:
    assert result.ticket_id is not None
    return result.ticket_id


async def _ticket(db, ticket_id: uuid.UUID) -> Ticket:
    ticket = await db.get(Ticket, ticket_id)
    assert ticket is not None
    return ticket


async def _messages(db, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db.execute(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
    )
    return list(rows.scalars())


async def _count_events(db, ticket_id: uuid.UUID) -> int:
    return (
        await db.execute(
            select(func.count())
            .select_from(TicketEventRow)
            .where(TicketEventRow.ticket_id == ticket_id)
        )
    ).scalar_one()


async def _exists(db, model, row_id: uuid.UUID) -> bool:
    found = await db.execute(select(func.count()).select_from(model).where(model.id == row_id))
    return found.scalar_one() == 1


async def _ticket_count(db) -> int:
    return (await db.execute(select(func.count()).select_from(Ticket))).scalar_one()


async def test_guest_message_on_one_thread_leaves_the_other_alone(db, directory, playbook, now):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("new_issue", "pests", summary="Ants in the kitchen"),
            decision("question", reply="Checkout is at 11."),
        ]
    )
    hot_water = await _turn(db, llm, playbook, now, "No hot water")
    pests = await _turn(db, llm, playbook, now, "Ants in the kitchen")
    assert pests.conversation_id != hot_water.conversation_id
    pests_messages = len(await _messages(db, pests.conversation_id))
    pests_events = await _count_events(db, _ticket_id(pests))

    result = await _turn(
        db, llm, playbook, now, "Is checkout at 11?", ticket_id=_ticket_id(hot_water)
    )

    assert result.ticket_id == hot_water.ticket_id
    assert len(await _messages(db, pests.conversation_id)) == pests_messages
    assert await _count_events(db, _ticket_id(pests)) == pests_events


async def test_draft_that_matches_an_open_case_joins_its_thread(db, directory, playbook, now):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("question", reply="Let me check."),
            decision("new_issue", "no_heating_hot_water", summary="Still no hot water"),
        ]
    )
    first = await _turn(db, llm, playbook, now, "No hot water")
    draft = await _turn(db, llm, playbook, now, "Any update?")
    assert draft.ticket_id is None
    assert draft.merged is False

    joined = await _turn(
        db,
        llm,
        playbook,
        now,
        "Still no hot water",
        draft_conversation_id=draft.conversation_id,
    )

    assert joined.merged is True
    assert joined.ticket_id == first.ticket_id
    assert joined.conversation_id == first.conversation_id
    assert not await _exists(db, Conversation, draft.conversation_id)
    texts = [message.text for message in await _messages(db, first.conversation_id)]
    assert "Any update?" in texts


async def test_thread_with_a_different_problem_splits_into_its_own_thread(
    db, directory, playbook, now
):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("new_issue", "pests", summary="Ants in the kitchen"),
        ]
    )
    first = await _turn(db, llm, playbook, now, "No hot water")

    result = await _turn(
        db, llm, playbook, now, "Also ants in the kitchen", ticket_id=_ticket_id(first)
    )

    assert result.ticket_id == first.ticket_id
    assert len(result.split_ticket_ids) == 1
    split = await _ticket(db, result.split_ticket_ids[0])
    assert split.conversation_id is not None
    assert split.conversation_id != first.conversation_id
    [copied] = await _messages(db, split.conversation_id)
    assert copied.text == "Also ants in the kitchen"
    assert copied.llm_meta == {"channel": "chat", "split_from": str(first.ticket_id)}


async def test_answered_question_in_a_thread_opens_no_ticket(db, directory, playbook, now):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("question", reply="Checkout is at 11."),
        ]
    )
    first = await _turn(db, llm, playbook, now, "No hot water")
    tickets_before = await _ticket_count(db)

    result = await _turn(db, llm, playbook, now, "When is checkout?", ticket_id=_ticket_id(first))

    assert await _ticket_count(db) == tickets_before
    assert result.split_ticket_ids == []
    assert result.ticket_id == first.ticket_id


async def test_thread_on_a_resolved_ticket_refuses_messages(db, directory, playbook, now):
    llm = FakeLLM([decision("new_issue", "no_heating_hot_water", summary="No hot water")])
    first = await _turn(db, llm, playbook, now, "No hot water")
    ticket = await _ticket(db, _ticket_id(first))
    ticket.status = TicketStatus.resolved
    await db.commit()

    with pytest.raises(ThreadClosed):
        await _turn(db, llm, playbook, now, "Still cold", ticket_id=ticket.id)


async def test_a_guest_in_the_same_unit_never_joins_another_guests_ticket(
    db, directory, playbook, now
):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("status_update", "no_heating_hot_water", summary="No hot water too"),
        ]
    )
    first = await _turn(db, llm, playbook, now, "No hot water")
    first_ticket = _ticket_id(first)

    # The next guest of the same apartment reports the same problem on their own stay.
    second = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id="rsv-ab1caa1e96cf",
        text="There is no hot water",
        now=now,
    )

    assert second.ticket_id is not None and second.ticket_id != first_ticket
    assert second.conversation_id != first.conversation_id
    first_texts = [m.text for m in await _messages(db, first.conversation_id)]
    assert "There is no hot water" not in first_texts
    second_conversation = await db.get(Conversation, second.conversation_id)
    assert second_conversation is not None
    assert second_conversation.reservation_id == "rsv-ab1caa1e96cf"
