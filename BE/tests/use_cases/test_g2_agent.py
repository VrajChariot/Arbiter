import pytest
from sqlalchemy import select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import staff_from_people
from app.adapters.db.models import Conversation, Notification, Ticket, TicketEventRow
from app.agent.texts import HANDOFF_REPLY
from app.auth.passwords import hash_password
from app.cli import apply_staff
from app.domain.enums import ConversationOwner, Priority, TicketEventKind, TicketStatus
from app.ports.web_lookup import WebResult
from app.use_cases.handle_guest_message import handle_guest_message
from tests.fakes import FakeLLM, FakeWebLookup, RecordingNotifier
from tests.use_cases.test_handle_guest_message import RSV, decision


@pytest.fixture
async def seeded(db):
    ds = load_arbio("data/arbio")
    await import_arbio(db, ds)
    await apply_staff(db, staff_from_people(ds.people), hash_password("test-password"))
    await db.commit()


async def test_unit_wifi_facts_reach_prompt(db, seeded, playbook, now):
    llm = FakeLLM(
        [decision("question", "house_info", reply="Wifi is Lindenhof-31.", summary="Wifi")]
    )
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="What is the wifi password?",
        now=now,
    )
    assert "Dachboden-3376" in llm.calls[0]["prompt"]
    ticket = await db.get(Ticket, result.ticket_ids[0])
    assert ticket is not None and ticket.status == TicketStatus.resolved_by_agent


async def test_playbook_disallowing_agent_resolve_triggers_handoff_and_card(
    db, seeded, playbook, now
):
    # G2 check: flipping house_info.agent_may_resolve to false hands off with a case card.
    modified = playbook.model_copy(
        update={
            "case_types": [
                c.model_copy(update={"agent_may_resolve": False}) if c.id == "house_info" else c
                for c in playbook.case_types
            ]
        }
    )
    llm = FakeLLM(
        [
            {
                **decision(
                    "question",
                    "house_info",
                    reply="The password is Dachboden-3376.",
                    summary="Asked for Wi-Fi password",
                    what="Guest asked for the Wi-Fi password.",
                    why="Playbook requires a colleague to answer.",
                ),
                "tried": "Checked unit Wi-Fi record.",
                "recommendation": "Confirm guest identity and share the Wi-Fi credentials.",
            }
        ]
    )
    notifier = RecordingNotifier()
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=modified,
        reservation_id=RSV,
        text="What is the wifi password?",
        now=now,
        notifier=notifier,
    )
    assert result.reply is not None
    assert result.reply.text in HANDOFF_REPLY.values()
    assert "Dachboden-3376" not in result.reply.text
    ticket = await db.get(Ticket, result.ticket_ids[0])
    assert ticket is not None and ticket.status == TicketStatus.open
    conv = await db.get(Conversation, result.conversation_id)
    assert conv is not None and conv.owner == ConversationOwner.human
    assert conv.handoff_card is not None
    assert conv.handoff_card["problem"] == "Guest asked for the Wi-Fi password."
    kinds = sorted(n.kind for n in notifier.recorded)
    assert kinds == ["handoff", "ticket_assigned"]  # only the ticket's guest contact is told


async def test_tavily_web_search_runs_once_and_cites_url(db, seeded, playbook, now):
    web = FakeWebLookup(
        [
            WebResult(
                title="Prenzlauer Apotheke",
                url="https://example.org/prenzlauer-apotheke",
                snippet="Schönhauser Allee 70, emergency pharmacy info.",
            )
        ]
    )
    llm = FakeLLM(
        [
            {
                **decision(
                    "new_issue",
                    "health_minor",
                    reply="Let me look up a nearby pharmacy.",
                    summary="Guest needs a nearby pharmacy",
                    what="Guest has a headache and asked for a pharmacy.",
                    why="Needs nearby pharmacy with source.",
                ),
                "web_search": "pharmacy near Lindenhofer Straße 38 Berlin",
            },
            decision(
                "new_issue",
                "health_minor",
                reply=(
                    "Prenzlauer Apotheke is nearby (https://example.org/prenzlauer-apotheke). "
                    "Please check the opening hours before going."
                ),
                summary="Guest needs a nearby pharmacy",
                what="Guest asked for a nearby pharmacy.",
                why="Shared pharmacy link; check if further help is needed.",
            ),
        ]
    )
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Where is the nearest pharmacy? I have a headache",
        now=now,
        web_lookup=web,
    )
    assert web.queries == [("pharmacy near Lindenhofer Straße 38 Berlin", 5)]
    assert len(llm.calls) == 2
    assert result.reply is not None
    assert "https://example.org/prenzlauer-apotheke" in result.reply.text
    assert "opening hours" in result.reply.text.lower()
    turns = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id == result.ticket_ids[0],
                    TicketEventRow.kind == TicketEventKind.agent_turn,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(turns) == 2  # plan 4.1: every LLM call writes its own event row


async def test_low_confidence_escalates_to_strong_tier_and_applies_priority_override(
    db, seeded, playbook, now
):
    llm = FakeLLM(
        [
            {**decision("new_issue", "wifi_internet", summary="Wifi down"), "confidence": 0.4},
            {
                **decision(
                    "new_issue",
                    "wifi_internet",
                    reply="Sorry the internet is down; please restart the router on the gallery.",
                    summary="Internet out during business stay",
                    what="Wi-Fi is down in Lindenhof Loft 31.",
                    why="Guest has a work call.",
                ),
                "confidence": 0.92,
                "priority_override": "high",
                "priority_override_reason": "Guest works remotely from the apartment",
            },
        ]
    )
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="Wifi is down and I have work calls all morning",
        now=now,
    )
    assert [c["tier"] for c in llm.calls] == ["fast", "strong"]
    ticket = await db.get(Ticket, result.ticket_ids[0])
    assert ticket is not None
    assert ticket.priority == Priority.high
    assert ticket.priority_reason == "Guest works remotely from the apartment"


async def test_emergency_notifies_both_specialists_and_managers(db, seeded, playbook, now):
    llm = FakeLLM([decision("question")])
    notifier = RecordingNotifier()
    result = await handle_guest_message(
        db,
        llm=llm,
        playbook=playbook,
        reservation_id=RSV,
        text="I have chest pain and can't breathe",
        now=now,
        notifier=notifier,
    )
    # the ticket's guest contact + 3 managers from people.json, plus the assignment notice
    assert len(result.deliveries) == 5
    saved = (await db.execute(select(Notification))).scalars().all()
    assert sorted(n.kind for n in saved) == ["emergency"] * 4 + ["ticket_assigned"]


async def test_guest_says_fixed_after_needs_human_turn_still_replies_and_proposes_close(
    db, seeded, playbook, now
):
    llm = FakeLLM(
        [
            {
                **decision(
                    "question",
                    "",
                    reply="I'll check with a colleague about drinking water.",
                    summary="Guest asked about drinking water",
                    what="Guest asked where to find safe drinking water.",
                    why="Needs staff confirmation.",
                    answered=False,
                ),
                "needs_human": True,
                "handoff_reason": "Needs staff confirmation",
            },
            {
                **decision(
                    "status_update",
                    "",
                    reply="I'm checking with our team right now.",
                    summary="Guest asked to check again",
                ),
                "handoff_reason": "Still waiting on staff",
            },
            decision(
                "resolution_signal",
                "house_info",
                reply="Glad to hear it's sorted! Let me know if you need anything else.",
                summary="Guest confirmed drinking water issue is resolved",
            ),
        ]
    )
    t1 = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="where can i drink water", now=now
    )
    t2 = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="check again please", now=now
    )
    t3 = await handle_guest_message(
        db, llm=llm, playbook=playbook, reservation_id=RSV, text="thanks it got fixed", now=now
    )

    assert t2.reply is not None
    assert t3.reply is not None
    assert "Glad to hear" in t3.reply.text
    assert t1.ticket_ids == t2.ticket_ids == t3.ticket_ids
    ticket = await db.get(Ticket, t1.ticket_ids[0])
    assert ticket is not None
    assert ticket.status == TicketStatus.close_proposed
    assert ticket.fix_confirmed_at is not None
    assert ticket.guest_informed_at is not None
