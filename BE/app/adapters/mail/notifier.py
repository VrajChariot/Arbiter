import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from email.message import EmailMessage

import aiosmtplib
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Notification, User
from app.ports.notifier import NotificationIn, PendingDelivery
from app.realtime.hub import Hub

log = logging.getLogger(__name__)


def _tags(user: User | None, kind: str) -> tuple[str, ...]:
    """Mailpit shows these as filterable tags: who the mail is for, their team, what it is about."""
    tags = [kind]
    if user is not None:
        tags = [user.role.value, *([user.team] if user.team else []), kind]
    return tuple(dict.fromkeys(t.replace(" ", "_") for t in tags))


class MailpitNotifier:
    """In-app notifications stored in Postgres plus realtime push and optional SMTP (Mailpit)."""

    def __init__(self, *, hub: Hub, smtp_host: str, smtp_port: int, mail_from: str) -> None:
        self._hub = hub
        self._smtp_host = smtp_host
        self._smtp_port = smtp_port
        self._mail_from = mail_from

    async def record(
        self, db: AsyncSession, items: Sequence[NotificationIn], *, now: datetime
    ) -> list[PendingDelivery]:
        out: list[PendingDelivery] = []
        ids = {item.user_id for item in items}
        users = (
            {u.id: u for u in (await db.execute(sa.select(User).where(User.id.in_(ids)))).scalars()}
            if ids
            else {}
        )
        for item in items:
            nid = uuid.uuid4()
            db.add(
                Notification(
                    id=nid,
                    user_id=item.user_id,
                    ticket_id=item.ticket_id,
                    conversation_id=item.conversation_id,
                    kind=item.kind,
                    title=item.title,
                    body=item.body,
                    link=item.link,
                    created_at=now,
                )
            )
            out.append(
                PendingDelivery(
                    id=nid,
                    user_id=item.user_id,
                    kind=item.kind,
                    title=item.title,
                    body=item.body,
                    link=item.link,
                    ticket_id=item.ticket_id,
                    conversation_id=item.conversation_id,
                    created_at=now,
                    email=item.email,
                    recipient_email=item.recipient_email,
                    tags=_tags(users.get(item.user_id), item.kind),
                )
            )
        if out:
            await db.flush()
        return out

    async def deliver(self, deliveries: Sequence[PendingDelivery]) -> None:
        for item in deliveries:
            self._hub.publish(
                f"user:{item.user_id}",
                {
                    "type": "notification",
                    "notification_id": str(item.id),
                    "kind": item.kind,
                },
            )
            if item.email and item.recipient_email:
                await self._send_email(item)

    async def _send_email(self, item: PendingDelivery) -> None:
        msg = EmailMessage()
        msg["From"] = self._mail_from
        msg["To"] = item.recipient_email or ""
        if item.tags:
            msg["X-Tags"] = ", ".join(item.tags)
        msg["Subject"] = item.title
        body = f"{item.body}\n\n{item.link}" if item.link else item.body
        msg.set_content(body)
        try:
            await aiosmtplib.send(msg, hostname=self._smtp_host, port=self._smtp_port, timeout=5)
        except Exception:
            log.warning("smtp send failed for notification=%s", item.id, exc_info=True)
