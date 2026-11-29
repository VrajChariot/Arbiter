import uuid
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.adapters.db.models import Ticket, User
from app.auth.deps import DbDep, StaffRead, require_roles
from app.domain.auth import Role, StaffMe
from app.domain.enums import CLOSED_STATUSES
from app.use_cases.guest_owner import GUEST_COMMS

ManagerMe = Annotated[StaffMe, Depends(require_roles(Role.manager))]


router = APIRouter(prefix="/api", tags=["staff"])


class StaffOut(BaseModel):
    id: uuid.UUID
    name: str
    role: Role
    team: str | None


@router.get("/staff", operation_id="listStaff")
async def list_staff(_: StaffRead, db: DbDep) -> list[StaffOut]:
    """Staff and field users for the board filters and the assignee picker."""
    rows = (await db.execute(sa.select(User).order_by(User.name))).scalars().all()
    return [StaffOut(id=u.id, name=u.name, role=u.role, team=u.team) for u in rows]


class StaffLoad(BaseModel):
    user_id: str
    name: str
    open_tickets: int


@router.get("/staff/guest-comms-load", operation_id="guestCommsLoad")
async def guest_comms_load(_: ManagerMe, db: DbDep) -> list[StaffLoad]:
    """Open tickets per guest-communication specialist, for the manager's team-load strip."""
    specialists = (
        (
            await db.execute(
                sa.select(User)
                .where(User.role == Role.specialist, User.team == GUEST_COMMS)
                .order_by(User.name)
            )
        )
        .scalars()
        .all()
    )
    counts = dict(
        (
            await db.execute(
                sa.select(Ticket.guest_owner_user_id, sa.func.count())
                .where(
                    Ticket.guest_owner_user_id.in_([u.id for u in specialists]),
                    Ticket.status.not_in(CLOSED_STATUSES),
                )
                .group_by(Ticket.guest_owner_user_id)
            )
        ).all()
    )
    return [
        StaffLoad(user_id=str(u.id), name=u.name, open_tickets=counts.get(u.id, 0))
        for u in specialists
    ]
