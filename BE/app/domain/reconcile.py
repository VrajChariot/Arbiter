"""Reconciler v2 (plan C.2): turn one event plus its triage into commands. Pure: no IO, no LLM.

Invariants: a problem that already has a case updates it (never a duplicate); a closure needs both
facts (fix confirmed, guest told); a partner or owner event never creates a case.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.domain.enums import (
    Priority,
    Scope,
    TaskKind,
    TaskStatus,
    TicketStatus,
)
from app.domain.events import PARTNER_KINDS, Analysis, EventKind, NormalizedEvent
from app.domain.playbook import CaseType, Playbook
from app.domain.tasks import Case, Task, TaskSpec, expand_case, is_unit_defect

FIX_KINDS = frozenset({TaskKind.fix, TaskKind.cleaning})
EMERGENCY_CASE_TYPE = "emergency"
FALLBACK_PRIORITY = Priority.medium


class CreateCase(BaseModel):
    op: Literal["create_case"] = "create_case"
    case_type_id: str | None
    title: str
    summary: str
    scope: Scope
    team: str
    priority: Priority
    priority_reason: str | None = None
    tasks: list[TaskSpec]
    status: TicketStatus = TicketStatus.open
    resolution_note: str | None = None
    fix_confirmed: bool = False
    guest_informed: bool = False
    reservation_ids: list[str] = []
    unit_ids: list[str] = []
    cause: str


class UpdateCase(BaseModel):
    op: Literal["update_case"] = "update_case"
    ticket_id: uuid.UUID
    note: str
    cause: str


class AddTask(BaseModel):
    op: Literal["add_task"] = "add_task"
    ticket_id: uuid.UUID
    spec: TaskSpec
    cause: str


class UpdateTask(BaseModel):
    op: Literal["update_task"] = "update_task"
    ticket_id: uuid.UUID
    task_id: uuid.UUID
    status: TaskStatus | None = None
    waiting_on: str | None = None
    due_at: datetime | None = None
    assignee_user_id: uuid.UUID | None = None
    note: str = ""
    cause: str


class Reopen(BaseModel):
    op: Literal["reopen"] = "reopen"
    ticket_id: uuid.UUID
    task_id: uuid.UUID | None  # None: the case itself reopens (close was proposed, problem is back)
    reason: str


class SetFacts(BaseModel):
    op: Literal["set_facts"] = "set_facts"
    ticket_id: uuid.UUID
    fix_confirmed: bool | None = None
    guest_informed: bool | None = None
    cause: str


class ProposeClose(BaseModel):
    op: Literal["propose_close"] = "propose_close"
    ticket_id: uuid.UUID
    # 'resolve': low priority and the agent may resolve alone. 'propose': a person confirms.
    outcome: Literal["resolve", "propose"]
    note: str


class SetPriority(BaseModel):
    op: Literal["set_priority"] = "set_priority"
    ticket_id: uuid.UUID
    priority: Priority
    # The playbook's response times: open blocking tasks get the due time of the new priority.
    response_minutes: dict[Priority, int | None]
    reason: str


class LinkCase(BaseModel):
    op: Literal["link_case"] = "link_case"
    parent: Literal["new"] | uuid.UUID  # "new" = the case created by the CreateCase in this batch
    child_ticket_id: uuid.UUID


class Flag(BaseModel):
    op: Literal["flag"] = "flag"
    ticket_id: uuid.UUID
    code: str
    message: str


Command = Annotated[
    CreateCase
    | UpdateCase
    | AddTask
    | UpdateTask
    | Reopen
    | SetFacts
    | ProposeClose
    | SetPriority
    | LinkCase
    | Flag,
    Field(discriminator="op"),
]


def _known_case_type(playbook: Playbook, case_type_id: str | None) -> CaseType | None:
    """Rule 1: an unknown case type id is treated as no case type."""
    return playbook.case(case_type_id) if case_type_id else None


def _match(analysis: Analysis, event: NormalizedEvent, candidates: list[Case]) -> Case | None:
    """The existing case this event belongs to. Plain matching, in order of certainty."""
    open_cases = [c for c in candidates if c.is_open]
    if event.ticket_id:
        hit = next((c for c in open_cases if c.id == event.ticket_id), None)
        if hit:
            return hit
    if analysis.ticket_number is not None:
        hit = next((c for c in open_cases if c.number == analysis.ticket_number), None)
        if hit:
            return hit  # an unknown number falls through: rule 3, it becomes a create
    if analysis.case_type_id:
        same = [c for c in open_cases if c.case_type == analysis.case_type_id]
        if same:
            return same[0]
        return None
    if len(open_cases) == 1 and analysis.category in (
        "status_update",
        "resolution_signal",
        "noise",
    ):
        return open_cases[0]
    return None


def _priority(case_type: CaseType | None, analysis: Analysis) -> tuple[Priority, str | None]:
    """Rule 4: the playbook sets the priority; an override needs a stated reason."""
    base = case_type.default_priority if case_type else FALLBACK_PRIORITY
    override = analysis.priority_override
    if override and override.reason.strip() and override.priority != base:
        return override.priority, override.reason.strip()
    return base, None


def _owning_team(playbook: Playbook, case: Case | CreateCase) -> str:
    """The team the playbook gives this case type; a unit defect's ticket stays with guest comms
    while the playbook still names who owns the problem."""
    case_type = playbook.case(case.case_type or "") if isinstance(case, Case) else None
    if isinstance(case, CreateCase):
        case_type = playbook.case(case.case_type_id or "")
    return case_type.team if case_type is not None else case.team


def _create(
    event: NormalizedEvent,
    analysis: Analysis,
    playbook: Playbook,
    case_type: CaseType | None,
    now: datetime,
    cause: str,
) -> CreateCase:
    priority, reason = _priority(case_type, analysis)
    summary = analysis.summary or event.text
    if case_type is None:
        title = (analysis.summary or "").strip()[:80] or "New guest message"
        specs = [
            TaskSpec(
                team="guest_comms",
                kind=TaskKind.guest_contact,
                title="Tell the guest the outcome",
                blocks_closure=True,
                priority=priority,
            )
        ]
        scope, team = Scope.reservation, "guest_comms"
    else:
        title = case_type.name
        specs = expand_case(case_type, priority, now, playbook.response_minutes)
        scope = case_type.scope
        # A unit defect stays with guest comms; its on-site fix is the unit fix ticket's job.
        team = "guest_comms" if is_unit_defect(case_type) else case_type.team
    return CreateCase(
        case_type_id=case_type.id if case_type else None,
        title=title,
        summary=summary,
        scope=scope,
        team=team,
        priority=priority,
        priority_reason=reason,
        tasks=specs,
        reservation_ids=[event.reservation_id] if event.reservation_id else [],
        unit_ids=analysis.affected_unit_ids or ([event.unit_id] if event.unit_id else []),
        cause=cause,
    )


def _create_resolved(
    event: NormalizedEvent, analysis: Analysis, case_type: CaseType, now: datetime
) -> CreateCase:
    """Rule 6: every case gets a ticket, also when the agent answers alone."""
    summary = analysis.summary or event.text
    done = [
        TaskSpec(
            team="guest_comms",
            kind=TaskKind.guest_contact,
            title="Tell the guest the outcome",
            blocks_closure=True,
            priority=case_type.default_priority,
        )
    ]
    return CreateCase(
        case_type_id=case_type.id,
        title=case_type.name,
        summary=summary,
        scope=case_type.scope,
        team=case_type.team,
        priority=case_type.default_priority,
        tasks=done,
        status=TicketStatus.resolved_by_agent,
        resolution_note=summary or case_type.name,
        fix_confirmed=True,
        guest_informed=True,
        reservation_ids=[event.reservation_id] if event.reservation_id else [],
        unit_ids=[event.unit_id] if event.unit_id else [],
        cause="Question answered by the agent from the unit data",
    )


def _done_fix_task(case: Case) -> Task | None:
    return next(
        (t for t in case.tasks if t.kind in FIX_KINDS and t.status is TaskStatus.done), None
    )


def _reopen(case: Case, event: NormalizedEvent, analysis: Analysis) -> list[Command]:
    """Rule 9: the problem is reported again after the fix task was done, or after a close."""
    task = _done_fix_task(case)
    if task is None and case.status is not TicketStatus.close_proposed:
        return []
    if task is None:
        # No fix task was done, but a close was proposed and the problem is back: reopen the case.
        why = f"Reported again after the close was proposed: {analysis.summary or event.text}"
        return [
            Reopen(ticket_id=case.id, task_id=None, reason=why),
            Flag(ticket_id=case.id, code="job_done_but_problem_persists", message=why),
        ]
    why = f"Reported again after the fix was marked done: {analysis.summary or event.text}"
    return [
        Reopen(ticket_id=case.id, task_id=task.id, reason=why),
        Flag(ticket_id=case.id, code="job_done_but_problem_persists", message=why),
    ]


def _closure(
    case: Case,
    playbook: Playbook,
    fix_confirmed: bool,
    guest_informed: bool,
    note: str,
) -> list[Command]:
    """Rules 5 and 12: propose a close only when both facts hold; otherwise name the missing one."""
    fix = fix_confirmed or case.fix_confirmed_at is not None
    informed = guest_informed or case.guest_informed_at is not None
    if fix and informed:
        case_type = _known_case_type(playbook, case.case_type)
        alone = (
            case.priority is Priority.low
            and case_type is not None
            and case_type.agent_may_resolve
            and not case.has_active_hold
        )
        return [
            ProposeClose(ticket_id=case.id, outcome="resolve" if alone else "propose", note=note)
        ]
    missing = "the guest has not been told" if fix else "the fix is not confirmed"
    return [Flag(ticket_id=case.id, code="close_blocked", message=f"Not closing: {missing}")]


def _case_of_partner(event: NormalizedEvent, candidates: list[Case]) -> Case | None:
    """The single open case holding an open task of this partner (by person, else by team).
    The triage category does not decide this; two candidates mean a person decides."""
    team = "property_management" if event.kind is EventKind.owner_email else event.actor_team
    by_person = [
        c
        for c in candidates
        if c.is_open
        and event.actor_ref
        and any(t.is_open and t.assignee_ref == event.actor_ref for t in c.tasks)
    ]
    if len(by_person) == 1:
        return by_person[0]
    if by_person or not team:
        return None
    by_team = [
        c for c in candidates if c.is_open and any(t.is_open and t.team == team for t in c.tasks)
    ]
    return by_team[0] if len(by_team) == 1 else None


def _partner_commands(
    event: NormalizedEvent,
    analysis: Analysis,
    candidates: list[Case],
    playbook: Playbook,
    now: datetime,
) -> list[Command]:
    """Rule 10: a note from a technician, partner, owner or caller updates the task it concerns."""
    case = _match(analysis, event, candidates) or _case_of_partner(event, candidates)
    if case is None:
        # No open case matches: a person decides, so the note becomes a case, never a dropped one.
        cause = f"{event.source}: no open case matched"
        return [_create(event, analysis, playbook, None, now, cause)]
    open_tasks = [t for t in case.tasks if t.is_open]
    # Owners only ever talk to Property Management.
    team = "property_management" if event.kind is EventKind.owner_email else event.actor_team
    task = None
    if event.actor_ref:
        task = next((t for t in open_tasks if t.assignee_ref == event.actor_ref), None)
    if task is None and team:
        task = next((t for t in open_tasks if t.team == team), None)
    if task is None:
        return [
            UpdateCase(
                ticket_id=case.id, note=f"{event.source}: {event.text}", cause="External event"
            ),
            Flag(
                ticket_id=case.id,
                code="no_task_for_sender",
                message=f"{event.source} wrote, but no open task belongs to them",
            ),
        ]
    commands: list[Command] = []
    if analysis.problem_persists and task.status is TaskStatus.done:
        return _reopen(case, event, analysis)
    commands.append(
        UpdateTask(
            ticket_id=case.id,
            task_id=task.id,
            status=analysis.task_status,
            waiting_on=analysis.waiting_on,
            due_at=analysis.due_at,
            note=analysis.summary or event.text,
            cause=f"{event.source}: {analysis.summary or event.text}"[:200],
        )
    )
    if analysis.task_status is TaskStatus.done and task.kind in FIX_KINDS:
        still_open = [
            t for t in case.tasks if t.kind in FIX_KINDS and t.is_open and t.id != task.id
        ]
        if not still_open:
            commands.append(
                SetFacts(
                    ticket_id=case.id, fix_confirmed=True, cause=f"{event.source} reports it fixed"
                )
            )
            contact = next((t for t in open_tasks if t.kind is TaskKind.guest_contact), None)
            if contact:
                commands.append(
                    UpdateTask(
                        ticket_id=case.id,
                        task_id=contact.id,
                        status=TaskStatus.in_progress,
                        note="The fix is confirmed: tell the guest",
                        cause="Fix confirmed, guest still to be told",
                    )
                )
            commands += _closure(case, playbook, True, False, analysis.summary or event.text)
    return commands


def reconcile(
    event: NormalizedEvent,
    analysis: Analysis,
    candidates: list[Case],
    playbook: Playbook,
    now: datetime,
) -> list[Command]:
    """`candidates`: cases found by ID routing (reservation, unit, ticket id), open or not."""
    if event.kind in PARTNER_KINDS:
        return _partner_commands(event, analysis, candidates, playbook, now)

    case_type = _known_case_type(playbook, analysis.case_type_id)
    case = _match(analysis, event, candidates)
    commands: list[Command] = []
    category = analysis.category

    if category == "emergency":
        existing = next(
            (c for c in candidates if c.is_open and c.case_type == EMERGENCY_CASE_TYPE), None
        )
        if existing:
            return [
                UpdateCase(
                    ticket_id=existing.id, note=event.text[:200], cause="Emergency continues"
                )
            ]
        spec = TaskSpec(
            team="guest_comms",
            kind=TaskKind.guest_contact,
            title="Guest emergency: a person talks to the guest now",
            blocks_closure=True,
            priority=Priority.urgent,
            due_at=now,
        )
        return [
            CreateCase(
                case_type_id=EMERGENCY_CASE_TYPE,
                title="Guest emergency",
                summary="Guest reported a possible medical emergency",  # no health details copied
                scope=Scope.reservation,
                team="guest_comms",
                priority=Priority.urgent,
                tasks=[spec],
                reservation_ids=[event.reservation_id] if event.reservation_id else [],
                unit_ids=[event.unit_id] if event.unit_id else [],
                cause="Triage: emergency",
            )
        ]

    if event.kind is EventKind.outbound_message:
        # Arbiter or staff told the guest the outcome: the second closure fact.
        # Before the fix is confirmed, a message to the guest is not the outcome: no fact yet.
        if case is None or case.fix_confirmed_at is None:
            return []
        commands.append(
            SetFacts(ticket_id=case.id, guest_informed=True, cause="The guest was told the outcome")
        )
        commands += _closure(case, playbook, False, True, analysis.summary or event.text)
        return commands

    if category in ("noise", "status_update") and not analysis.problem_persists:
        # Rule 7: an update changes an open case. Without one, a status update is kept for a person.
        if case:
            commands.append(
                UpdateCase(
                    ticket_id=case.id, note=analysis.summary or event.text, cause=event.source
                )
            )
            return commands
        if category == "noise":
            return []
        cause = f"{event.source}: update, no open case"
        return [_create(event, analysis, playbook, None, now, cause)]

    if category == "resolution_signal" or analysis.resolved:
        if case is None:
            # Says it is fixed but matches no open case: a person decides which problem it is.
            cause = f"{event.source}: says it is fixed, no open case"
            return [_create(event, analysis, playbook, None, now, cause)]
        from_guest = event.kind is EventKind.guest_message
        commands.append(
            SetFacts(
                ticket_id=case.id,
                fix_confirmed=True,
                guest_informed=True if from_guest else None,
                cause=f"{event.source} says it is fixed",
            )
        )
        return commands + _closure(case, playbook, True, from_guest, analysis.summary or event.text)

    # new_issue, needs_human, question and persisting problems from here on.
    if case is not None and case_type is not None and case.case_type != case_type.id:
        case = None  # rule 8: a different case type is a different case
    if case is not None:
        if analysis.problem_persists or (_done_fix_task(case) and category == "new_issue"):
            reopen = _reopen(case, event, analysis)
            if reopen:
                return reopen
        commands.append(
            UpdateCase(
                ticket_id=case.id,
                note=analysis.summary or event.text,
                cause=f"{event.source}: same problem, existing case updated",
            )
        )
        override = analysis.priority_override
        if override and override.reason.strip() and override.priority != case.priority:
            commands.append(
                SetPriority(
                    ticket_id=case.id,
                    priority=override.priority,
                    reason=override.reason.strip(),
                    response_minutes=playbook.response_minutes,
                )
            )
        return commands

    if category == "question":
        if case_type is not None and case_type.agent_may_resolve:
            return [_create_resolved(event, analysis, case_type, now)]
        if case_type is None:
            return []  # information the agent answered alone: the message is the record
        # A typed question the playbook does not let the agent close (an extension request, an
        # item request) is work for a person: it falls through to a normal case.

    create = _create(event, analysis, playbook, case_type, now, f"{event.source}: new problem")
    commands.append(create)
    if create.scope is Scope.multi_unit:
        # Rule 11: a building-wide problem is a parent. Open cases of the same owning team in the
        # affected units (for example one flat's "no hot water") become its children.
        affected = set(create.unit_ids)
        for other in candidates:
            if (
                other.is_open
                and other.scope is not Scope.multi_unit
                and _owning_team(playbook, other) == _owning_team(playbook, create)
                and affected.intersection(other.unit_ids)
            ):
                commands.append(LinkCase(parent="new", child_ticket_id=other.id))
    return commands
