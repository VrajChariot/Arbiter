import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from app.adapters.db.models import Notification
from app.auth.deps import DbDep, StaffRead
from app.ports.notifier import NotificationView

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

NOTIFICATION_LIMIT = 50


def _view(row: Notification) -> NotificationView:
    return NotificationView(
        id=str(row.id),
        kind=row.kind,
        title=row.title,
        body=row.body,
        link=row.link,
        ticket_id=str(row.ticket_id) if row.ticket_id else None,
        conversation_id=str(row.conversation_id) if row.conversation_id else None,
        created_at=row.created_at,
        read_at=row.read_at,
    )


@router.get("", operation_id="listNotifications")
async def list_notifications(me: StaffRead, db: DbDep) -> list[NotificationView]:
    rows = (
        await db.execute(
            sa.select(Notification)
            .where(Notification.user_id == me.id)
            .order_by(Notification.created_at.desc(), Notification.id)
            .limit(NOTIFICATION_LIMIT)
        )
    ).scalars()
    return [_view(r) for r in rows]


@router.post("/{notification_id}/read", operation_id="readNotification")
async def read_notification(
    notification_id: uuid.UUID, me: StaffRead, db: DbDep
) -> NotificationView:
    row = (
        await db.execute(
            sa.select(Notification).where(
                Notification.id == notification_id, Notification.user_id == me.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    if row.read_at is None:
        row.read_at = datetime.now(UTC)
        await db.flush()
    return _view(row)
