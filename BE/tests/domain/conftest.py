import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.domain.enums import Priority, Scope, TaskKind, TaskStatus, TicketStatus
from app.domain.playbook import Playbook
from app.domain.tasks import Case, Task, expand_case

PLAYBOOK = Path(__file__).resolve().parents[2] / "playbook" / "playbook.yaml"
# Saturday 28 Nov 2026, 10:00 Berlin (09:00 UTC): the snapshot time of the mock data.
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def playbook() -> Playbook:
    return YamlPlaybookProvider(PLAYBOOK).get()


@pytest.fixture
def now() -> datetime:
    return NOW


def make_case(
    playbook: Playbook,
    case_type_id: str = "no_heating_hot_water",
    number: int = 1,
    priority: Priority | None = None,
    **overrides,
) -> Case:
    """An open case with its expanded tasks, as the store would hold it."""
    case_type = playbook.case(case_type_id)
    assert case_type is not None
    prio = priority or case_type.default_priority
    specs = expand_case(case_type, prio, NOW, playbook.response_minutes)
    tasks = [
        Task(id=uuid.uuid4(), seq=i + 1, created_at=NOW, **spec.model_dump())
        for i, spec in enumerate(specs)
    ]
    data = {
        "id": uuid.uuid4(),
        "number": number,
        "case_type": case_type.id,
        "title": case_type.name,
        "scope": Scope.reservation,
        "status": TicketStatus.open,
        "priority": prio,
        "team": case_type.team,
        "reservation_ids": ["rsv-3eeb36b503f1"],
        "unit_ids": ["unt-a80ad179fd0b"],
        "tasks": tasks,
        "created_at": NOW,
    }
    data.update(overrides)
    return Case(**data)


def task_of(case: Case, kind: TaskKind) -> Task:
    return next(t for t in case.tasks if t.kind is kind)


def set_status(task: Task, status: TaskStatus) -> None:
    task.status = status
