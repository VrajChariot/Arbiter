import pytest
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db.models import Conversation, Ticket, TicketEventRow
from app.agent.texts import FALLBACK_REPLY
from app.domain.enums import ConversationOwner, Priority, TicketEventKind
from app.ports.llm import LLMError
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM

RSV = "rsv-3eeb36b503f1"  # Anna Zielińska, Lindenhof Loft 31 (S01)


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


def decision(
    category, case_type_id="", reply="We are on it.", summary="", what="", why="", answered=True
):
    return {
        "reply": reply,
        "category": category,
        "case_type_id": case_type_id,
        "summary": summary,
        "what": what,
        "why": why,
        "answered": answered,
    }


async def turn(db, llm, playbook, text, now, ticket_id=None):
    return await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text=text, now=now, ticket_id=ticket_id
    )


async def ticket_count(db) -> int:
    """Guest tickets only: the unit fix child an auto-hold opens is not a guest ticket."""
    stmt = (
        select(func.count())
        .select_from(Ticket)
        .where(func.coalesce(Ticket.case_type, "") != "unit_fix")
    )
    return (await db.execute(stmt)).scalar_one()


async def test_same_problem_reuses_one_ticket(db, directory, playbook, now):
    llm = FakeLLM(
        [
            decision(
                "new_issue",
                "no_heating_hot_water",
                summary="No hot water",
                what="Hot water is off.",
                why="Guest cannot shower.",
            ),
            decision("status_update", "no_heating_hot_water", summary="Still no hot water"),
        ]
    )
    first = await turn(db, llm, playbook, "No hot water since this morning", now)
    second = await turn(db, llm, playbook, "Still no hot water", now)

    assert len(first.ticket_ids) == 1
    assert second.ticket_ids == first.ticket_ids
    assert await ticket_count(db) == 1
    ticket = await db.get(Ticket, first.ticket_ids[0])
    assert ticket.conversation_id == first.conversation_id
    assert ticket.state["what"] == "Hot water is off."
    assert ticket.state["why"] == "Guest cannot shower."


async def test_different_problem_opens_second_ticket(db, directory, playbook, now):
    llm = FakeLLM(
        [
            decision("new_issue", "no_heating_hot_water", summary="No hot water"),
            decision("new_issue", "pests", summary="Cockroach in the kitchen"),
        ]
    )
    await turn(db, llm, playbook, "No hot water", now)
    await turn(db, llm, playbook, "There is a cockroach in the kitchen", now)
    assert await ticket_count(db) == 2


async def test_model_failure_still_records_case_and_error(db, directory, playbook, now):
    llm = FakeLLM([LLMError("timeout after 20s")])
    result = await turn(db, llm, playbook, "The shower floods the bathroom", now)

    assert result.reply is not None
    assert result.reply.text in FALLBACK_REPLY.values()
    meta = result.reply.llm_meta or {}
    assert meta["error"] == "timeout after 20s"
    assert len(result.ticket_ids) == 1
    ticket = await db.get(Ticket, result.ticket_ids[0])
    assert "could not process" in ticket.state["what"]

    kinds = set(
        (await db.execute(select(TicketEventRow.kind).where(TicketEventRow.ticket_id == ticket.id)))
        .scalars()
        .all()
    )
    assert {TicketEventKind.agent_turn, TicketEventKind.agent_error} <= kinds
    turn_row = (
        await db.execute(
            select(TicketEventRow).where(
                TicketEventRow.ticket_id == ticket.id,
                TicketEventRow.kind == TicketEventKind.agent_turn,
            )
        )
    ).scalar_one()
    assert turn_row.data["error"] == "timeout after 20s"
    assert turn_row.data["latency_ms"] >= 0
    conversation = await db.get(Conversation, result.conversation_id)
    assert conversation.owner == ConversationOwner.human  # plan 3.3: a person takes over
    assert conversation.attention_reason == "agent_error"


async def test_emergency_skips_model_and_goes_to_a_person(db, directory, playbook, now):
    llm = FakeLLM([decision("question")])
    result = await turn(db, llm, playbook, "There is a fire in the kitchen!", now)

    assert llm.calls == []
    assert result.reply is not None
    assert "112" in result.reply.text
    assert len(result.ticket_ids) == 1
    ticket = await db.get(Ticket, result.ticket_ids[0])
    assert ticket.priority == Priority.urgent
    conversation = await db.get(Conversation, result.conversation_id)
    assert conversation.owner == ConversationOwner.human


async def test_human_owned_conversation_gets_no_agent_reply(db, directory, playbook, now):
    llm = FakeLLM([decision("noise")])
    first = await turn(db, llm, playbook, "There is a fire in the kitchen!", now)
    tickets_before = await ticket_count(db)

    result = await turn(
        db, llm, playbook, "Thanks, is anyone coming?", now, ticket_id=first.ticket_id
    )

    assert result.reply is None
    assert result.ticket_ids == []  # small talk changes no case
    assert len(llm.calls) == 1  # the agent reads the chat even while a person owns it
    assert await ticket_count(db) == tickets_before


async def test_guest_saying_it_is_fixed_in_a_human_owned_chat_proposes_the_close(
    db, directory, playbook, now
):
    from app.adapters.db.models import Conversation
    from app.domain.enums import TicketStatus
    from tests.fakes import RecordingNotifier

    llm = FakeLLM(
        [
            decision("needs_human", "house_info", summary="Asks about the coffee machine"),
            decision("resolution_signal", "house_info", summary="Guest says it is solved"),
        ]
    )
    first = await turn(db, llm, playbook, "How does the coffee machine work?", now)
    conversation = await db.get(Conversation, first.conversation_id)
    conversation.owner = ConversationOwner.human  # a colleague took the chat over
    await db.commit()

    notifier = RecordingNotifier()
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Found it myself, all good, thanks!",
        now=now,
        ticket_id=first.ticket_id,
        notifier=notifier,
    )

    assert result.reply is None  # the person talks, the agent stays silent
    ticket = await db.get(Ticket, first.ticket_id)
    assert (
        ticket.status is TicketStatus.close_proposed
    )  # house_info is one the agent may resolve alone; with a person on the chat it only proposes
    await db.refresh(conversation)
    assert conversation.owner == ConversationOwner.human  # no ownership change
