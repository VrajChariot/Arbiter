import uuid

import sqlalchemy as sa
from fastapi import APIRouter
from pydantic import BaseModel

from app.adapters.db.models import User
from app.auth.deps import DbDep, StaffRead
from app.domain.auth import Role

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
