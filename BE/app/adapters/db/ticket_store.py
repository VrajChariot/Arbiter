"""Postgres adapter for the TicketStore port: loads cases and applies reconciler commands.

The closure rule is enforced here: a case reaches a resolved status only through a path that checks
`closure_blockers`. Everything that changes a case writes an audit event with its cause.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    TaskRow,
    Ticket,
    TicketEventRow,
    TicketReservation,
    TicketUnit,
    UnitHold,
    User,
)
from app.domain.enums import (
    CLOSED_STATUSES,
    FINISHED_TASK_STATUSES,
    CreatedBy,
    EventActor,
    HoldStatus,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)
from app.domain.reconcile import (
    AddTask,
    Command,
    CreateCase,
    Flag,
    LinkCase,
    ProposeClose,
    Reopen,
    SetFacts,
    SetPriority,
    UpdateCase,
    UpdateTask,
)
from app.domain.sla import due_at as sla_due_at
from app.domain.tasks import Case, Task, TaskSpec, closure_blockers, derived_status
from app.ports.tickets import ApplyResult

BOARD_CLOSED_LIMIT = 50  # the staff board shows every open case and this many closed ones


def _task(row: TaskRow) -> Task:
    return Task(
        id=row.id,
        seq=row.seq,
        team=row.team,
        kind=row.kind,
        title=row.title,
        blocks_closure=row.blocks_closure,
        priority=row.priority,
        due_at=row.due_at,
        playbook_step=row.playbook_step,
        status=row.status,
        assignee_user_id=row.assignee_user_id,
        assignee_ref=row.assignee_ref,
        assignee_name=row.assignee_name,
        waiting_on=row.waiting_on,
        result_note=row.result_note,
        created_by=row.created_by,
        created_at=row.created_at,
        closed_at=row.closed_at,
    )


class PostgresTicketStore:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ---- reads -------------------------------------------------------------------------------

    async def _cases(self, tickets: list[Ticket]) -> list[Case]:
        if not tickets:
            return []
        ids = [t.id for t in tickets]
        tasks = (
            (
                await self.db.execute(
                    select(TaskRow).where(TaskRow.ticket_id.in_(ids)).order_by(TaskRow.seq)
                )
            )
            .scalars()
            .all()
        )
        reservations = (
            await self.db.execute(
                select(TicketReservation).where(TicketReservation.ticket_id.in_(ids))
            )
        ).scalars()
        units = (
            await self.db.execute(select(TicketUnit).where(TicketUnit.ticket_id.in_(ids)))
        ).scalars()
        owner_ids = {t.guest_owner_user_id for t in tickets if t.guest_owner_user_id}
        owner_names: dict[uuid.UUID, str] = {}
        if owner_ids:
            owner_rows = await self.db.execute(
                select(User.id, User.name).where(User.id.in_(owner_ids))
            )
            owner_names = {row.id: row.name for row in owner_rows}
        res_by: dict[uuid.UUID, list[str]] = {}
        for r in reservations:
            res_by.setdefault(r.ticket_id, []).append(r.reservation_id)
        unit_by: dict[uuid.UUID, list[str]] = {}
        for u in units:
            unit_by.setdefault(u.ticket_id, []).append(u.unit_id)
        tasks_by: dict[uuid.UUID, list[Task]] = {}
        for row in tasks:
            tasks_by.setdefault(row.ticket_id, []).append(_task(row))
        held_ids = set(
            (
                await self.db.execute(
                    select(UnitHold.ticket_id).where(
                        UnitHold.ticket_id.in_(ids), UnitHold.status != HoldStatus.released
                    )
                )
            ).scalars()
        )
        return [
            Case(
                id=t.id,
                number=t.number,
                case_type=t.case_type,
                title=t.title,
                scope=t.scope,
                status=t.status,
                priority=t.priority,
                team=t.team,
                problem=t.problem,
                guest_owner_name=owner_names.get(t.guest_owner_user_id)
                if t.guest_owner_user_id
                else None,
                fix_confirmed_at=t.fix_confirmed_at,
                guest_informed_at=t.guest_informed_at,
                resolution_note=t.resolution_note,
                reservation_ids=sorted(res_by.get(t.id, [])),
                unit_ids=sorted(unit_by.get(t.id, [])),
                has_active_hold=t.id in held_ids,
                created_at=t.created_at,
                updated_at=t.updated_at,
                tasks=tasks_by.get(t.id, []),
            )
            for t in tickets
        ]

    async def get_case(self, ticket_id: uuid.UUID) -> Case | None:
        ticket = await self.db.get(Ticket, ticket_id)
        return (await self._cases([ticket]))[0] if ticket else None

    async def list_cases(self, closed_limit: int = BOARD_CLOSED_LIMIT) -> list[Case]:
        """The staff board: all open cases plus the `closed_limit` most recently closed."""
        recent_closed = (
            select(Ticket.id)
            .where(Ticket.status.in_(CLOSED_STATUSES))
            .order_by(Ticket.updated_at.desc())
            .limit(closed_limit)
        )
        rows = (
            (
                await self.db.execute(
                    select(Ticket)
                    .where(
                        or_(
                            Ticket.status.not_in(CLOSED_STATUSES),
                            Ticket.id.in_(recent_closed),
                        )
                    )
                    .order_by(Ticket.updated_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return await self._cases(list(rows))

    async def open_cases(
        self, reservation_id: str | None = None, unit_id: str | None = None
    ) -> list[Case]:
        """Open cases for this reservation or unit (ID routing, no LLM)."""
        conditions = []
        if reservation_id:
            conditions.append(
                Ticket.id.in_(
                    select(TicketReservation.ticket_id).where(
                        TicketReservation.reservation_id == reservation_id
                    )
                )
            )
        if unit_id:
            conditions.append(
                Ticket.id.in_(select(TicketUnit.ticket_id).where(TicketUnit.unit_id == unit_id))
            )
        if not conditions:
            return []
        rows = (
            (
                await self.db.execute(
                    select(Ticket)
                    .where(Ticket.status.not_in(CLOSED_STATUSES), or_(*conditions))
                    .order_by(Ticket.number)
                )
            )
            .scalars()
            .all()
        )
        return await self._cases(list(rows))

    async def all_open_cases(self) -> list[Case]:
        """Every open case, for the scheduler tick (`open_cases` needs an ID filter)."""
        rows = (
            (
                await self.db.execute(
                    select(Ticket)
                    .where(Ticket.status.not_in(CLOSED_STATUSES))
                    .order_by(Ticket.number)
                )
            )
            .scalars()
            .all()
        )
        return await self._cases(list(rows))

    # ---- writes ------------------------------------------------------------------------------

    async def apply(
        self,
        commands: list[Command],
        now: datetime,
        actor: EventActor = EventActor.system,
        actor_user_id: uuid.UUID | None = None,
        created_by: CreatedBy = CreatedBy.agent,
    ) -> ApplyResult:
        run = _Run(self.db, now, actor, actor_user_id, created_by)
        for command in commands:
            await run.handle(command)
        await self.db.flush()
        return run.result


class _Run:
    """One batch of commands inside the caller's transaction."""

    def __init__(
        self,
        db: AsyncSession,
        now: datetime,
        actor: EventActor,
        actor_user_id: uuid.UUID | None,
        created_by: CreatedBy,
    ) -> None:
        self.db, self.now = db, now
        self.actor, self.actor_user_id, self.created_by = actor, actor_user_id, created_by
        self.result = ApplyResult()
        self._new_ticket_id: uuid.UUID | None = None  # the case created in this batch

    # -- helpers
    def _event(
        self,
        ticket_id: uuid.UUID,
        kind: TicketEventKind,
        cause: str,
        task_id: uuid.UUID | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            TicketEventRow(
                ticket_id=ticket_id,
                task_id=task_id,
                at=self.now,
                actor=self.actor,
                actor_user_id=self.actor_user_id,
                kind=kind,
                cause=cause,
                data=data or {},
            )
        )
        self.result.touched.add(ticket_id)

    async def _ticket(self, ticket_id: uuid.UUID) -> Ticket:
        ticket = await self.db.get(Ticket, ticket_id)
        if ticket is None:
            raise LookupError(f"ticket {ticket_id} not found")
        ticket.updated_at = self.now
        return ticket

    async def _open_blocking_rows(self, ticket_id: uuid.UUID) -> list[TaskRow]:
        rows = await self.db.execute(
            select(TaskRow).where(
                TaskRow.ticket_id == ticket_id,
                TaskRow.blocks_closure.is_(True),
                TaskRow.status.not_in(FINISHED_TASK_STATUSES),
            )
        )
        return list(rows.scalars())

    async def _case(self, ticket: Ticket) -> Case:
        await self.db.flush()
        return (await PostgresTicketStore(self.db)._cases([ticket]))[0]

    async def _recompute_status(self, ticket: Ticket) -> None:
        if ticket.status not in (TicketStatus.open, TicketStatus.in_progress, TicketStatus.waiting):
            return
        new = derived_status(await self._case(ticket))
        if new is not ticket.status:
            self._event(
                ticket.id,
                TicketEventKind.status_changed,
                "Status follows the open tasks",
                data={"from": ticket.status.value, "to": new.value},
            )
            ticket.status = new

    async def _add_tasks(self, ticket_id: uuid.UUID, specs: list[TaskSpec], start: int = 1) -> None:
        for offset, spec in enumerate(specs):
            self.db.add(
                TaskRow(
                    ticket_id=ticket_id,
                    seq=start + offset,
                    status=TaskStatus.todo,
                    created_by=self.created_by,
                    created_at=self.now,
                    updated_at=self.now,
                    **spec.model_dump(),
                )
            )

    # -- commands
    async def handle(self, command: Command) -> None:
        match command:
            case CreateCase():
                await self._create(command)
            case UpdateCase():
                await self._ticket(command.ticket_id)
                self._event(
                    command.ticket_id,
                    TicketEventKind.updated,
                    command.cause,
                    data={"note": command.note},
                )
            case AddTask():
                await self._add_task(command)
            case UpdateTask():
                await self._update_task(command)
            case Reopen():
                await self._reopen(command)
            case SetFacts():
                await self._set_facts(command)
            case ProposeClose():
                await self._propose_close(command)
            case SetPriority():
                ticket = await self._ticket(command.ticket_id)
                self._event(
                    ticket.id,
                    TicketEventKind.priority_overridden,
                    command.reason,
                    data={"from": ticket.priority.value, "to": command.priority.value},
                )
                ticket.priority, ticket.priority_reason = command.priority, command.reason
                for row in await self._open_blocking_rows(ticket.id):
                    row.priority = command.priority
                    row.due_at = sla_due_at(
                        command.priority, ticket.created_at, command.response_minutes
                    )
                    row.updated_at = self.now
            case LinkCase():
                await self._link(command)
            case Flag():
                self.result.flags.append(command)
                self._event(
                    command.ticket_id,
                    TicketEventKind.check_flag,
                    command.message,
                    data={"code": command.code},
                )

    async def _create(self, c: CreateCase) -> None:
        resolved = c.status in CLOSED_STATUSES
        ticket = Ticket(
            title=c.title,
            case_type=c.case_type_id,
            scope=c.scope,
            status=c.status,
            team=c.team,
            priority=c.priority,
            priority_reason=c.priority_reason,
            problem=c.summary,
            resolution_note=c.resolution_note,
            created_by=self.created_by,
            fix_confirmed_at=self.now if c.fix_confirmed else None,
            guest_informed_at=self.now if c.guest_informed else None,
            created_at=self.now,
            updated_at=self.now,
            closed_at=self.now if resolved else None,
        )
        self.db.add(ticket)
        await self.db.flush()  # assigns id and number
        await self._add_tasks(ticket.id, c.tasks)
        for rid in dict.fromkeys(c.reservation_ids):
            self.db.add(TicketReservation(ticket_id=ticket.id, reservation_id=rid))
        for uid in dict.fromkeys(c.unit_ids):
            self.db.add(TicketUnit(ticket_id=ticket.id, unit_id=uid))
        if resolved:
            # The agent answered alone: its guest task is done. The closure rule must still hold.
            for spec_row in (
                await self.db.execute(select(TaskRow).where(TaskRow.ticket_id == ticket.id))
            ).scalars():
                if spec_row.kind is TaskKind.guest_contact:
                    spec_row.status, spec_row.closed_at = TaskStatus.done, self.now
            blockers = closure_blockers(await self._case(ticket))
            if blockers:
                raise ValueError(f"cannot create a resolved case: {blockers}")
        self.result.created.append(ticket.id)
        self._event(
            ticket.id,
            TicketEventKind.created,
            c.cause,
            data={"tasks": [t.title for t in c.tasks], "status": c.status.value},
        )
        if c.priority_reason:
            self._event(
                ticket.id,
                TicketEventKind.priority_overridden,
                c.priority_reason,
                data={"to": c.priority.value},
            )
        self._new_ticket_id = ticket.id

    async def _add_task(self, c: AddTask) -> None:
        ticket = await self._ticket(c.ticket_id)
        top = (
            await self.db.execute(
                select(func.max(TaskRow.seq)).where(TaskRow.ticket_id == ticket.id)
            )
        ).scalar_one()
        await self._add_tasks(ticket.id, [c.spec], start=(top or 0) + 1)
        self._event(ticket.id, TicketEventKind.task_created, c.cause, data={"title": c.spec.title})
        await self._recompute_status(ticket)

    async def _update_task(self, c: UpdateTask) -> None:
        ticket = await self._ticket(c.ticket_id)
        row = await self.db.get(TaskRow, c.task_id)
        if row is None or row.ticket_id != ticket.id:
            raise LookupError(f"task {c.task_id} not on ticket {ticket.id}")
        data: dict[str, Any] = {}
        if c.status is not None:
            row.status = c.status
            row.closed_at = self.now if c.status in FINISHED_TASK_STATUSES else None
            data["status"] = c.status.value
            if c.status is not TaskStatus.waiting:
                row.waiting_on = None
        if c.waiting_on is not None:
            row.waiting_on = c.waiting_on
            data["waiting_on"] = c.waiting_on
        if c.due_at is not None:
            row.due_at = c.due_at
            data["due_at"] = c.due_at.isoformat()
        if c.assignee_user_id is not None:
            user = await self.db.get(User, c.assignee_user_id)
            if user is None:
                raise LookupError(f"user {c.assignee_user_id} not found")
            row.assignee_user_id, row.assignee_name, row.assignee_ref = user.id, user.name, None
            data["assignee"] = user.name
        if c.note:
            data["note"] = c.note
            if c.status is TaskStatus.done:
                row.result_note = c.note
        row.updated_at = self.now
        kind = (
            TicketEventKind.task_done
            if c.status is TaskStatus.done
            else TicketEventKind.task_updated
        )
        self._event(ticket.id, kind, c.cause, task_id=row.id, data=data)
        await self._recompute_status(ticket)

    async def _reopen(self, c: Reopen) -> None:
        ticket = await self._ticket(c.ticket_id)
        task_id = None
        if c.task_id is not None:
            row = await self.db.get(TaskRow, c.task_id)
            if row is None or row.ticket_id != ticket.id:
                raise LookupError(f"task {c.task_id} not on ticket {ticket.id}")
            row.status, row.closed_at, row.updated_at = TaskStatus.in_progress, None, self.now
            task_id = row.id
        if ticket.status in CLOSED_STATUSES or ticket.status is TicketStatus.close_proposed:
            ticket.status, ticket.closed_at = TicketStatus.open, None
        # The fix must be confirmed again, and the guest told again, after the problem came back.
        cleared = [
            fact
            for fact, at in (
                ("fix_confirmed", ticket.fix_confirmed_at),
                ("guest_informed", ticket.guest_informed_at),
            )
            if at is not None
        ]
        ticket.fix_confirmed_at = None
        ticket.guest_informed_at = None
        self._event(
            ticket.id,
            TicketEventKind.reopened,
            c.reason,
            task_id=task_id,
            data={"cleared": cleared},
        )
        await self._recompute_status(ticket)

    async def _set_facts(self, c: SetFacts) -> None:
        ticket = await self._ticket(c.ticket_id)
        if c.fix_confirmed and ticket.fix_confirmed_at is None:
            ticket.fix_confirmed_at = self.now
            self._event(ticket.id, TicketEventKind.fix_confirmed, c.cause)
        if c.guest_informed and ticket.guest_informed_at is None:
            ticket.guest_informed_at = self.now
            self._event(ticket.id, TicketEventKind.guest_informed, c.cause)

    async def _propose_close(self, c: ProposeClose) -> None:
        ticket = await self._ticket(c.ticket_id)
        if not (ticket.resolution_note or "").strip():
            ticket.resolution_note = c.note
        case = await self._case(ticket)
        if c.outcome == "resolve":
            # The agent told the guest, so its guest task counts as done. Judge the closure on a
            # copy; the task rows change only when the case really resolves.
            told = case.model_copy(
                update={
                    "tasks": [
                        t.model_copy(update={"status": TaskStatus.done, "closed_at": self.now})
                        if t.kind is TaskKind.guest_contact and t.is_open
                        else t
                        for t in case.tasks
                    ]
                }
            )
            if not closure_blockers(told):
                for row in (
                    await self.db.execute(select(TaskRow).where(TaskRow.ticket_id == ticket.id))
                ).scalars():
                    if (
                        row.kind is TaskKind.guest_contact
                        and row.status not in FINISHED_TASK_STATUSES
                    ):
                        row.status, row.closed_at, row.updated_at = (
                            TaskStatus.done,
                            self.now,
                            self.now,
                        )
                ticket.status, ticket.closed_at = TicketStatus.resolved_by_agent, self.now
                self._event(ticket.id, TicketEventKind.closed, c.note, data={"by": "agent"})
                return
        # Never a silent close: a person confirms, and the blockers are on the record.
        ticket.status = TicketStatus.close_proposed
        self._event(
            ticket.id,
            TicketEventKind.close_proposed,
            c.note,
            data={"blockers": closure_blockers(case)},
        )

    async def _link(self, c: LinkCase) -> None:
        parent_id = self._new_ticket_id if c.parent == "new" else c.parent
        if parent_id is None:
            raise ValueError("LinkCase to 'new' without a CreateCase in the same batch")
        child = await self._ticket(c.child_ticket_id)
        child.parent_id = parent_id
        self._event(
            child.id,
            TicketEventKind.linked,
            "Linked to a building-wide case",
            data={"parent": str(parent_id)},
        )
        self._event(
            parent_id, TicketEventKind.linked, "Child case linked", data={"child": str(child.id)}
        )
