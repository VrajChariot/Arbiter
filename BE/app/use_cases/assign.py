import uuid
from collections import Counter
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Job, Person, TaskRow, TicketEventRow, TicketUnit, Unit, User
from app.domain.enums import EventActor, TicketEventKind
from app.domain.tasks import FINISHED_TASK_STATUSES

# Field team -> the `people.kind` that does that work (plan B2).
TEAM_PEOPLE_KIND: dict[str, str] = {
    "maintenance": "Technician",
    "field_ops": "Technician",
    "cleaning": "Cleaner",
}
# Field team -> the Arbio job department it corresponds to (for "who did this unit before").
TEAM_DEPARTMENT: dict[str, str] = {
    "maintenance": "maintenance",
    "field_ops": "maintenance",
    "cleaning": "housekeeping",
}


async def _field_user(db: AsyncSession, person: Person) -> User | None:
    """The field `users` row seeded from this person (matched on email, then exact name)."""
    if person.email:
        user = (
            await db.execute(
                sa.select(User).where(sa.func.lower(User.email) == person.email.lower())
            )
        ).scalar_one_or_none()
        if user is not None:
            return user
    return (
        await db.execute(sa.select(User).where(User.name == person.name))
    ).scalar_one_or_none()


async def _candidates(db: AsyncSession, team: str, city: str) -> list[Person]:
    return list(
        (
            await db.execute(
                sa.select(Person).where(
                    Person.kind == TEAM_PEOPLE_KIND[team],
                    Person.status == "active",
                    Person.city == city,
                )
            )
        )
        .scalars()
        .all()
    )


async def _past_job_counts(db: AsyncSession, unit_id: str, team: str) -> Counter[str]:
    """How often each name appears in `jobs.assignees` for this unit and department."""
    rows = (
        await db.execute(
            sa.select(Job.assignees).where(
                Job.unit_id == unit_id, Job.department == TEAM_DEPARTMENT[team]
            )
        )
    ).scalars()
    counts: Counter[str] = Counter()
    for assignees in rows:
        for name in assignees or []:
            counts[str(name)] += 1
    return counts


async def assign_tasks(
    db: AsyncSession, ticket_ids: list[uuid.UUID], *, now: datetime
) -> list[uuid.UUID]:
    """Assigns open, unowned field tasks by rule. Returns the ids of the tasks assigned.

    No match leaves the task unassigned; the `task_without_owner` check then fires."""
    if not ticket_ids:
        return []
    tasks = (
        (
            await db.execute(
                sa.select(TaskRow)
                .where(
                    TaskRow.ticket_id.in_(ticket_ids),
                    TaskRow.status.not_in(FINISHED_TASK_STATUSES),
                    TaskRow.assignee_user_id.is_(None),
                    TaskRow.assignee_ref.is_(None),
                )
                .order_by(TaskRow.ticket_id, TaskRow.seq)
            )
        )
        .scalars()
        .all()
    )
    assigned: list[uuid.UUID] = []
    for task in tasks:
        if task.team not in TEAM_PEOPLE_KIND:
            continue
        unit_id = (
            await db.execute(
                sa.select(TicketUnit.unit_id)
                .where(TicketUnit.ticket_id == task.ticket_id)
                .order_by(TicketUnit.unit_id)
                .limit(1)
            )
        ).scalar_one_or_none()
        unit = await db.get(Unit, unit_id) if unit_id else None
        if unit is None or not unit.city:
            continue
        people = await _candidates(db, task.team, unit.city)
        if not people:
            continue
        counts = await _past_job_counts(db, unit.id, task.team)
        person = min(people, key=lambda p: (-counts[p.name], p.name))
        user = await _field_user(db, person)
        if user is None:
            continue
        task.assignee_user_id = user.id
        task.assignee_ref = person.id
        task.assignee_name = person.name
        task.updated_at = now
        db.add(
            TicketEventRow(
                id=uuid.uuid4(),
                ticket_id=task.ticket_id,
                task_id=task.id,
                at=now,
                actor=EventActor.system,
                kind=TicketEventKind.assigned,
                cause=(
                    f"Assigned by rule: {task.team} technician in {unit.city}, "
                    f"{counts[person.name]} past job(s) on this unit"
                ),
                data={"assignee": person.name, "person_id": person.id, "unit_id": unit.id},
            )
        )
        assigned.append(task.id)
    await db.flush()
    return assigned
