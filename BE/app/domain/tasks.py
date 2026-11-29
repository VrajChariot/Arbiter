"""The case and its tasks: expansion from the playbook, closure rule, derived status, owner line."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.domain.enums import (
    CLOSED_STATUSES,
    FINISHED_TASK_STATUSES,
    CreatedBy,
    Priority,
    Scope,
    TaskKind,
    TaskStatus,
    TicketStatus,
)
from app.domain.playbook import CaseType
from app.domain.sla import due_at

NOT_DECIDED = "not decided yet"

# What a team does when it OWNS a case (decides and stays accountable).
_OWNER_KIND: dict[str, TaskKind] = {
    "property_management": TaskKind.approval,
    "guest_experience": TaskKind.approval,
    "central_ops": TaskKind.approval,
    "finops": TaskKind.payment,
    "cleaning": TaskKind.cleaning,
    "maintenance": TaskKind.fix,
    "field_ops": TaskKind.fix,
}
# Teams that DO the work when they are only notified: they get a blocking execution task.
_EXECUTION_KIND: dict[str, TaskKind] = {
    "maintenance": TaskKind.fix,
    "cleaning": TaskKind.cleaning,
    "field_ops": TaskKind.fix,
}
_WORK_KINDS = frozenset({TaskKind.fix, TaskKind.cleaning})


class TaskSpec(BaseModel):
    team: str
    kind: TaskKind
    title: str
    blocks_closure: bool
    priority: Priority
    due_at: datetime | None = None
    playbook_step: str | None = None


class Task(TaskSpec):
    id: uuid.UUID
    seq: int
    status: TaskStatus = TaskStatus.todo
    assignee_user_id: uuid.UUID | None = None
    assignee_ref: str | None = None  # people id of an external assignee (technician, partner)
    assignee_name: str | None = None
    waiting_on: str | None = None
    result_note: str | None = None
    created_by: CreatedBy = CreatedBy.agent
    created_at: datetime | None = None
    closed_at: datetime | None = None

    @property
    def is_open(self) -> bool:
        return self.status not in FINISHED_TASK_STATUSES


class Case(BaseModel):
    """The ticket (ARB-n). Domain view: no ORM."""

    id: uuid.UUID
    number: int
    case_type: str | None
    title: str
    scope: Scope
    status: TicketStatus
    priority: Priority
    team: str
    problem: str = ""
    guest_owner_name: str | None = None
    fix_confirmed_at: datetime | None = None
    guest_informed_at: datetime | None = None
    updated_at: datetime | None = None
    resolution_note: str | None = None
    reservation_ids: list[str] = []
    unit_ids: list[str] = []
    has_active_hold: bool = False  # a unit hold of this case is not yet released (plan C.9)
    created_at: datetime | None = None
    tasks: list[Task] = []

    @property
    def is_open(self) -> bool:
        return self.status not in CLOSED_STATUSES

    def open_blocking_tasks(self) -> list[Task]:
        return [t for t in self.tasks if t.blocks_closure and t.is_open]


def is_unit_defect(case_type: CaseType | None) -> bool:
    """A problem of the apartment (scope unit or multi_unit), not only of the guest's stay: its
    on-site work lives on a separate apartment ticket, and the guest ticket only keeps the
    guest's side (tell the guest, offer another unit)."""
    return (
        case_type is not None
        and not case_type.internal
        and case_type.scope in (Scope.unit, Scope.multi_unit)
    )


def fix_tasks(
    case_type: CaseType,
    priority: Priority,
    now: datetime,
    response_minutes: dict[Priority, int | None],
) -> list[TaskSpec]:
    """The on-site work of a unit defect, for the unit fix ticket: one task per notified team that
    does the work. They do not block closing; the property manager's confirmation does."""
    due = due_at(priority, now, response_minutes)
    specs: list[TaskSpec] = []
    for team in case_type.notify_teams:
        kind = _EXECUTION_KIND.get(team)
        if team == case_type.team or kind is None:
            continue
        verb = "Clean" if kind is TaskKind.cleaning else "Fix on site"
        specs.append(
            TaskSpec(
                team=team,
                kind=kind,
                title=f"{verb}: {case_type.name}",
                blocks_closure=False,
                priority=priority,
                due_at=due,
            )
        )
    return specs


def expand_case(
    case_type: CaseType,
    priority: Priority,
    now: datetime,
    response_minutes: dict[Priority, int | None],
) -> list[TaskSpec]:
    """The deterministic task set for a new case of this type (plan C.1).

    - an owner/decision task for the owning team (not for guest_comms: its guest task covers it);
    - an execution task per notified team that does the work (maintenance, cleaning, field ops);
    - a guest_contact task: Guest Communication stays responsible for the guest;
    - an info task for every other notified team (never blocks closure).
    """
    due = due_at(priority, now, response_minutes)
    name = case_type.name
    specs: list[TaskSpec] = []
    separate_fix = is_unit_defect(case_type)
    if case_type.team != "guest_comms" and not separate_fix:
        kind = _OWNER_KIND.get(case_type.team, TaskKind.approval)
        title = f"Fix on site: {name}" if kind in _WORK_KINDS else f"Decide and coordinate: {name}"
        specs.append(
            TaskSpec(
                team=case_type.team,
                kind=kind,
                title=title,
                blocks_closure=True,
                priority=priority,
                due_at=due,
            )
        )
    for team in case_type.notify_teams:
        if team == case_type.team or team == "guest_comms":
            continue
        kind = _EXECUTION_KIND.get(team)
        if kind is not None and separate_fix:
            continue  # the unit fix ticket carries the on-site work
        if kind is not None:
            verb = "Clean" if kind is TaskKind.cleaning else "Fix on site"
            specs.append(
                TaskSpec(
                    team=team,
                    kind=kind,
                    title=f"{verb}: {name}",
                    blocks_closure=True,
                    priority=priority,
                    due_at=due,
                )
            )
        else:
            specs.append(
                TaskSpec(
                    team=team,
                    kind=TaskKind.info,
                    title=f"Informed: {name}",
                    blocks_closure=False,
                    priority=priority,
                )
            )
    specs.append(
        TaskSpec(
            team="guest_comms",
            kind=TaskKind.guest_contact,
            title="Tell the guest the outcome",
            blocks_closure=True,
            priority=priority,
            due_at=due,
        )
    )
    return specs


def closure_blockers(case: Case) -> list[str]:
    """Why the case cannot be resolved yet. Empty list = it may be resolved."""
    blockers: list[str] = []
    if case.fix_confirmed_at is None:
        blockers.append("The fix is not confirmed")
    if case.guest_informed_at is None:
        blockers.append("The guest has not been told")
    for task in case.open_blocking_tasks():
        blockers.append(f"Task not done: {task.title} ({task.team})")
    if not (case.resolution_note or "").strip():
        blockers.append("There is no resolution note")
    if case.has_active_hold:
        blockers.append("unit hold not released")
    return blockers


def can_resolve(case: Case) -> bool:
    return not closure_blockers(case)


def derived_status(case: Case) -> TicketStatus:
    """Waiting if every open blocking task waits, in progress if any is in progress, else open."""
    open_tasks = case.open_blocking_tasks()
    if open_tasks and all(t.status is TaskStatus.waiting for t in open_tasks):
        return TicketStatus.waiting
    if any(t.status is TaskStatus.in_progress for t in open_tasks):
        return TicketStatus.in_progress
    return TicketStatus.open


def lead_task(case: Case) -> Task | None:
    """The task that answers 'who fixes it': open work first, then the decision task."""
    open_tasks = [t for t in case.open_blocking_tasks() if t.kind is not TaskKind.guest_contact]
    for wanted in (_WORK_KINDS, None):
        for task in open_tasks:
            if wanted is None or task.kind in wanted:
                return task
    return None


def owner_line(case: Case, team_names: dict[str, str]) -> str:
    """`Fix: {team · assignee} · Guest: {guest owner}`. Empty segments say so, never blank."""
    lead = lead_task(case)
    if lead is None:
        fix = NOT_DECIDED
    else:
        fix = team_names.get(lead.team, lead.team)
        if lead.assignee_name:
            fix += f" · {lead.assignee_name}"
    guest = case.guest_owner_name or NOT_DECIDED
    return f"Fix: {fix} · Guest: {guest}"
