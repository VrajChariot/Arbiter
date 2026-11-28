import uuid
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.clock import SimulatedClock
from app.adapters.db.models import Message, TaskRow, TicketEventRow, User
from app.adapters.db.ticket_store import PostgresTicketStore
from app.domain.auth import Role
from app.domain.enums import EventActor, Priority, Scope, TaskKind, TicketEventKind
from app.domain.events import EventKind, NormalizedEvent
from app.domain.playbook import Playbook
from app.domain.reconcile import CreateCase
from app.domain.tasks import TaskSpec
from app.ports.classifier import Answer, Classification
from app.use_cases.assign import assign_tasks
from app.use_cases.ingest_event import ingest_event
from tests.fakes import FakeClassifier, FakeLLM, RecordingNotifier

S04_UNIT = "unt-6afae923ccc8"
S04_RSV = "rsv-03585cf0370c"
S01_UNIT = "unt-a80ad179fd0b"
S01_RSV = "rsv-3eeb36b503f1"
OWNER_EMAIL = "kontakt@lindenhof-grundbesitz.example"


@pytest.fixture
async def directory(db):
    await import_arbio(db, load_arbio("data/arbio"))
    await db.commit()


def triage(category: str, resolved: bool = False, confidence: float = 0.95) -> Classification:
    return Classification(
        answers={
            "category": Answer(value=category, confidence=confidence),
            "resolved": Answer(value=resolved, confidence=0.9),
            "urgency": Answer(value="low", confidence=0.9),
        },
        model="fake-decision",
        latency_ms=5,
        input_tokens=10,
    )


def event(kind: EventKind, source: str, text: str, at: datetime, **refs) -> NormalizedEvent:
    return NormalizedEvent(at=at, kind=kind, source=source, text=text, **refs)


async def ingest(
    db,
    playbook: Playbook,
    ev: NormalizedEvent,
    now: datetime,
    *,
    script: list[Classification] | None = None,
    llm: FakeLLM | None = None,
):
    return await ingest_event(
        db,
        ev,
        clock=SimulatedClock(now),
        playbook=playbook,
        llm=llm or FakeLLM([]),
        classifier=FakeClassifier(script or [triage("status_update")]),
        notifier=RecordingNotifier(),
    )


async def test_device_event_opens_lockout_case(db, directory, playbook, now):
    ev = event(
        EventKind.device_event,
        "Nuki bridge",
        "Door code expired for the guest",
        now,
        unit_id=S04_UNIT,
        reservation_id=S04_RSV,
    )
    result = await ingest(db, playbook, ev, now)
    assert len(result.ticket_ids) == 1
    case = await PostgresTicketStore(db).get_case(result.ticket_ids[0])
    assert case is not None and case.case_type == "lockout_access"


async def test_partner_note_is_logged_as_triage_on_the_case(db, directory, playbook, now):
    opened = await ingest(
        db,
        playbook,
        event(
            EventKind.device_event,
            "Nuki bridge",
            "Lock offline",
            now,
            unit_id=S01_UNIT,
            reservation_id=S01_RSV,
        ),
        now,
    )
    llm = FakeLLM(
        [
            {
                "task_status": "done",
                "waiting_on": None,
                "due_at": None,
                "summary": "Boiler serviced",
            }
        ]
    )
    result = await ingest(
        db,
        playbook,
        event(
            EventKind.technician_note,
            "Haustechnik Kowalczyk",
            "Done, boiler serviced",
            now,
            unit_id=S01_UNIT,
            reservation_id=S01_RSV,
        ),
        now,
        script=[triage("resolution_signal", resolved=True)],
        llm=llm,
    )
    assert result.ticket_ids
    rows = (
        (
            await db.execute(
                select(TicketEventRow).where(
                    TicketEventRow.ticket_id.in_(result.ticket_ids),
                    TicketEventRow.kind == TicketEventKind.triage,
                )
            )
        )
        .scalars()
        .all()
    )
    assert rows and all(r.data["model"] for r in rows)
    assert opened.ticket_ids


async def test_unknown_sender_needs_a_person(db, directory, playbook, now):
    result = await ingest(
        db,
        playbook,
        event(
            EventKind.phone_call,
            "Unknown Caller",
            "Please call me about the key",
            now,
            unit_id=S04_UNIT,
            reservation_id=S04_RSV,
        ),
        now,
        script=[triage("needs_human")],
    )
    assert result.ticket_ids


async def test_owner_email_never_writes_messages(db, directory, playbook, now):
    before = await db.scalar(select(func.count()).select_from(Message))
    result = await ingest(
        db,
        playbook,
        event(
            EventKind.partner_update,
            OWNER_EMAIL,
            "Please approve the repair budget",
            now,
            unit_id=S01_UNIT,
            reservation_id=S01_RSV,
        ),
        now,
        script=[triage("new_issue")],
    )
    after = await db.scalar(select(func.count()).select_from(Message))
    assert after == before
    tasks = (
        (await db.execute(select(TaskRow).where(TaskRow.ticket_id.in_(result.ticket_ids))))
        .scalars()
        .all()
    )
    assert all(t.team == "property_management" for t in tasks if t.assignee_ref is None)


async def test_outside_world_without_cases_is_a_noop(db, directory, playbook, now):
    result = await ingest(
        db,
        playbook,
        event(
            EventKind.outside_world,
            "Weather service",
            "Storm warning for Berlin",
            now,
            unit_id=S04_UNIT,
        ),
        now,
    )
    assert result.ticket_ids == []


async def test_assign_tasks_gives_fix_task_to_field_technician(db, directory, now):
    db.add(
        User(
            id=uuid.uuid4(),
            email="auftrag@kowalczyk-haustechnik.example",
            name="Haustechnik Kowalczyk",
            role=Role.field,
            team="maintenance",
        )
    )
    await db.flush()
    applied = await PostgresTicketStore(db).apply(
        [
            CreateCase(
                case_type_id=None,
                title="Heating out",
                summary="No heat in the flat",
                scope=Scope.unit,
                team="maintenance",
                priority=Priority.high,
                tasks=[
                    TaskSpec(
                        team="maintenance",
                        kind=TaskKind.fix,
                        title="Fix the boiler",
                        blocks_closure=True,
                        priority=Priority.high,
                    )
                ],
                unit_ids=[S01_UNIT],
                cause="test",
            )
        ],
        now,
        actor=EventActor.system,
    )
    assigned = await assign_tasks(db, list(applied.created), now=now)
    await db.commit()
    assert len(assigned) == 1
    task = (await db.execute(select(TaskRow).where(TaskRow.id == assigned[0]))).scalar_one()
    assert task.assignee_name == "Haustechnik Kowalczyk"
