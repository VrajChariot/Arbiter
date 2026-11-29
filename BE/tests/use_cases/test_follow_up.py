"""A new request waits for a follow-up question when it is too thin; urgent ones never wait."""

import pytest
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db import chat_repo
from app.adapters.db.models import Message, Notification, TaskRow, Ticket
from app.agent.follow_up import FOLLOW_UP_KIND
from app.domain.enums import ConversationOwner, MessageRole
from app.ports.llm import LLMError
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM, RecordingNotifier

RSV = "rsv-3eeb36b503f1"  # Anna Zielińska, Lindenhof Loft 31 (S01)
ASK = "What exactly is not working, and since when?"


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


def thin(**overrides):
    """A first message that is too thin: the model asks instead of opening a case."""
    base = {
        "reply": ASK,
        "category": "new_issue",
        "case_type_id": "broken_in_flat",
        "summary": "Something is broken",
        "what": "",
        "why": "",
        "answered": False,
        "needs_more_info": True,
        "follow_up_question": ASK,
    }
    return {**base, **overrides}


def complete(**overrides):
    base = {
        "reply": "Thanks, I have told the team about the shower.",
        "category": "new_issue",
        "case_type_id": "broken_in_flat",
        "summary": "Shower leaks onto the bathroom floor since last night",
        "what": "The shower leaks onto the bathroom floor.",
        "why": "The floor is wet and the guest cannot use the bathroom.",
        "answered": True,
        "title": "Leaking shower in bathroom",
    }
    return {**base, **overrides}


async def turn(db, llm, playbook, now, text, *, draft=None, channel="chat", notifier=None):
    return await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text=text,
        now=now,
        draft_conversation_id=draft,
        channel=channel,
        notifier=notifier,
    )


async def count(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


@pytest.mark.parametrize("channel", ["chat", "voice"])
async def test_thin_first_message_asks_and_opens_nothing(db, directory, playbook, now, channel):
    notifier = RecordingNotifier()
    llm = FakeLLM([thin()])
    result = await turn(
        db, llm, playbook, now, "Something is broken", channel=channel, notifier=notifier
    )

    assert result.ticket_id is None
    assert result.ticket_ids == []
    assert result.reply is not None and result.reply.text == ASK
    assert (result.reply.llm_meta or {})["kind"] == FOLLOW_UP_KIND
    assert result.call_change is None
    assert await count(db, Ticket) == 0
    assert await count(db, TaskRow) == 0
    assert await count(db, Notification) == 0
    assert result.deliveries == []
    # Still a draft: the next message continues the same thread.
    assert await chat_repo.draft_conversation(db, RSV, result.conversation_id) is not None


async def test_second_informative_message_opens_a_ticket_from_the_whole_conversation(
    db, directory, playbook, now
):
    llm = FakeLLM([thin(), complete()])
    first = await turn(db, llm, playbook, now, "Something is broken in the bathroom")
    second = await turn(
        db,
        llm,
        playbook,
        now,
        "The shower leaks onto the floor since last night",
        draft=first.conversation_id,
    )

    assert second.conversation_id == first.conversation_id
    assert len(second.ticket_ids) == 1
    ticket = await db.get(Ticket, second.ticket_ids[0])
    assert ticket is not None
    assert ticket.conversation_id == first.conversation_id
    assert ticket.guest_title == "Leaking shower in bathroom"
    # The model saw the first message and how many questions it had already asked.
    prompt = llm.calls[1]["prompt"]
    assert "Something is broken in the bathroom" in prompt
    assert "you have asked 1 follow-up question(s)" in prompt
    texts = (
        (
            await db.execute(
                select(Message.text)
                .where(Message.conversation_id == first.conversation_id)
                .order_by(Message.at, Message.seq)
            )
        )
        .scalars()
        .all()
    )
    assert len(texts) == 4  # both guest messages, the question, and the reply


async def test_prompt_only_offers_intake_to_a_new_request(db, directory, playbook, now):
    llm = FakeLLM([complete(), complete(category="status_update", needs_more_info=True)])
    first = await turn(db, llm, playbook, now, "The shower leaks onto the floor")
    assert "New request intake" in llm.calls[0]["prompt"]
    ticket_id = first.ticket_ids[0]
    reply = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Still leaking",
        now=now,
        ticket_id=ticket_id,
    )
    assert "New request intake" not in llm.calls[1]["prompt"]
    assert reply.reply is not None
    assert (reply.reply.llm_meta or {})["kind"] == "text"  # a thread never waits for questions


async def test_emergency_opens_at_once(db, directory, playbook, now):
    llm = FakeLLM([thin()])
    result = await turn(db, llm, playbook, now, "There is a gas smell in the kitchen")
    assert len(result.ticket_ids) == 1
    assert llm.calls == []  # the keyword path skips the model

    # The model flagging danger wins over a question.
    model_flagged = FakeLLM([thin(category="emergency")])
    other = await turn(db, model_flagged, playbook, now, "Somebody is hurt, please help")
    assert len(other.ticket_ids) == 1


async def test_third_message_always_opens_the_ticket(db, directory, playbook, now):
    llm = FakeLLM([thin(), thin(), thin()])
    first = await turn(db, llm, playbook, now, "Something is broken")
    second = await turn(db, llm, playbook, now, "In the flat", draft=first.conversation_id)
    assert first.ticket_ids == [] and second.ticket_ids == []
    third = await turn(db, llm, playbook, now, "It just does not work", draft=first.conversation_id)

    assert len(third.ticket_ids) == 1
    assert third.reply is not None
    assert (third.reply.llm_meta or {})["kind"] == "text"
    ticket = await db.get(Ticket, third.ticket_ids[0])
    assert ticket is not None and ticket.conversation_id == first.conversation_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"asked_for_person": True},
        {"needs_relocation": True},
        {"escalation_applies": True},
        {"case_type_id": "lockout_access"},  # urgent: waiting hurts
        {"case_type_id": "pests"},  # always escalates
        {"priority_override": "urgent", "priority_override_reason": "Guest is outside"},
    ],
)
async def test_urgent_or_person_requests_never_wait(db, directory, playbook, now, overrides):
    llm = FakeLLM([thin(**overrides)])
    result = await turn(db, llm, playbook, now, "I need help")
    assert len(result.ticket_ids) == 1


async def test_question_that_breaks_the_reply_guard_does_not_hold_the_ticket(
    db, directory, playbook, now
):
    bad = "Is ARB-12 the problem you mean?"
    llm = FakeLLM([thin(follow_up_question=bad, reply=bad)])
    result = await turn(db, llm, playbook, now, "Something is broken")
    assert len(result.ticket_ids) == 1  # the guard turns the turn into a person's case


async def test_failed_second_turn_still_writes_the_ticket_from_the_whole_draft(
    db, directory, playbook, now
):
    llm = FakeLLM([thin(), LLMError("timeout")])
    first = await turn(db, llm, playbook, now, "Something is broken")
    second = await turn(db, llm, playbook, now, "The kettle", draft=first.conversation_id)

    ticket = await db.get(Ticket, second.ticket_ids[0])
    assert ticket is not None
    assert "Something is broken" in ticket.title and "The kettle" in ticket.title


async def test_a_thin_message_about_an_open_case_updates_it(db, directory, playbook, now):
    llm = FakeLLM([complete(), thin()])
    first = await turn(db, llm, playbook, now, "The shower leaks onto the floor")
    second = await turn(db, llm, playbook, now, "It is still bad")
    assert second.ticket_ids == first.ticket_ids  # nothing to wait for: the case already exists


async def test_human_owned_thread_is_never_held(db, directory, playbook, now):
    llm = FakeLLM([complete(), thin()])
    first = await turn(db, llm, playbook, now, "The shower leaks onto the floor")
    conversation = await chat_repo.ticket_conversation(db, first.ticket_ids[0], now, create=False)
    assert conversation is not None
    conversation.owner = ConversationOwner.human
    await db.commit()
    second = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Hello?",
        now=now,
        ticket_id=first.ticket_ids[0],
    )
    assert second.reply is None
    agent_messages = (
        await db.execute(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation.id, Message.role == MessageRole.agent)
        )
    ).scalar_one()
    assert agent_messages == 1  # only the first turn's reply: the person owns the chat
