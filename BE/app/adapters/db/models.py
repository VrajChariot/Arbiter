import uuid
from datetime import date, datetime
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.domain.auth import Role
from app.domain.enums import (
    CallState,
    ConversationOwner,
    CreatedBy,
    EventActor,
    HoldKind,
    HoldPlacer,
    HoldStatus,
    MessageRole,
    OutboundStatus,
    Priority,
    Scope,
    TaskKind,
    TaskStatus,
    TicketEventKind,
    TicketStatus,
)


class SessionKind(StrEnum):
    staff = "staff"
    guest = "guest"


class Base(DeclarativeBase):
    # Named constraints so Alembic can drop/alter them in later migrations.
    metadata = sa.MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(sa.Text, unique=True)
    name: Mapped[str] = mapped_column(sa.Text)
    role: Mapped[Role] = mapped_column(sa.Enum(Role, native_enum=False, length=16))
    team: Mapped[str | None] = mapped_column(sa.Text)
    password_hash: Mapped[str | None] = mapped_column(sa.Text)
    phone: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        sa.CheckConstraint(
            "(kind = 'staff' AND user_id IS NOT NULL AND reservation_id IS NULL) OR "
            "(kind = 'guest' AND reservation_id IS NOT NULL AND user_id IS NULL)",
            name="principal",
        ),
    )

    token_hash: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    kind: Mapped[SessionKind] = mapped_column(sa.Enum(SessionKind, native_enum=False, length=16))
    user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    reservation_id: Mapped[str | None] = mapped_column(sa.ForeignKey("reservations.id"))
    link_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("guest_access_links.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class Unit(Base):
    __tablename__ = "units"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text)
    address: Mapped[str | None] = mapped_column(sa.Text)
    city: Mapped[str | None] = mapped_column(sa.Text)
    building: Mapped[str | None] = mapped_column(sa.Text)
    access_notes: Mapped[str | None] = mapped_column(sa.Text)
    raw: Mapped[dict] = mapped_column(JSONB)


class Guest(Base):
    __tablename__ = "guests"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text)
    email: Mapped[str | None] = mapped_column(sa.Text)
    phone: Mapped[str | None] = mapped_column(sa.Text)
    language: Mapped[str] = mapped_column(sa.Text, server_default="en")
    emergency_contact: Mapped[dict | None] = mapped_column(JSONB)
    raw: Mapped[dict] = mapped_column(JSONB)


class Reservation(Base):
    __tablename__ = "reservations"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    unit_id: Mapped[str] = mapped_column(sa.ForeignKey("units.id"))
    guest_id: Mapped[str] = mapped_column(sa.ForeignKey("guests.id"))
    check_in: Mapped[date] = mapped_column(sa.Date)
    check_out: Mapped[date] = mapped_column(sa.Date)
    status: Mapped[str] = mapped_column(sa.Text)
    raw: Mapped[dict] = mapped_column(JSONB)


class GuestAccessLink(Base):
    __tablename__ = "guest_access_links"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    reservation_id: Mapped[str] = mapped_column(sa.ForeignKey("reservations.id"))
    token_hash: Mapped[str] = mapped_column(sa.Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))


def _enum(py_enum: type[StrEnum]) -> sa.Enum:
    return sa.Enum(py_enum, native_enum=False, length=32)


class Ticket(Base):
    """The case (display `ARB-{number}`)."""

    __tablename__ = "tickets"
    __table_args__ = (
        sa.Index(
            "uq_tickets_conversation_id",
            "conversation_id",
            unique=True,
            postgresql_where=sa.text("conversation_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    number: Mapped[int] = mapped_column(sa.Integer, sa.Identity(), unique=True)
    title: Mapped[str] = mapped_column(sa.Text)
    guest_title: Mapped[str | None] = mapped_column(sa.Text)
    case_type: Mapped[str | None] = mapped_column(sa.Text)
    scope: Mapped[Scope] = mapped_column(_enum(Scope))
    status: Mapped[TicketStatus] = mapped_column(_enum(TicketStatus))
    team: Mapped[str] = mapped_column(sa.Text)
    priority: Mapped[Priority] = mapped_column(_enum(Priority))
    priority_reason: Mapped[str | None] = mapped_column(sa.Text)
    problem: Mapped[str] = mapped_column(sa.Text, server_default="")
    state: Mapped[dict] = mapped_column(JSONB, server_default=sa.text("'{}'::jsonb"))
    resolution_note: Mapped[str | None] = mapped_column(sa.Text)
    created_by: Mapped[CreatedBy] = mapped_column(_enum(CreatedBy))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("tickets.id"))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("conversations.id")
    )  # FK added with conversations
    guest_owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id"), index=True
    )
    fix_confirmed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    guest_informed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    closed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    agent_notes: Mapped[str | None] = mapped_column(sa.Text)
    context_edited_by: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    context_edited_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class TicketReservation(Base):
    __tablename__ = "ticket_reservations"

    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"), primary_key=True)
    reservation_id: Mapped[str] = mapped_column(
        sa.ForeignKey("reservations.id"), primary_key=True, index=True
    )


class TicketUnit(Base):
    __tablename__ = "ticket_units"

    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"), primary_key=True)
    unit_id: Mapped[str] = mapped_column(sa.ForeignKey("units.id"), primary_key=True, index=True)


class TaskRow(Base):
    __tablename__ = "tasks"
    __table_args__ = (sa.UniqueConstraint("ticket_id", "seq"),)

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"))
    seq: Mapped[int] = mapped_column(sa.Integer)  # display ARB-{n}.{seq}
    team: Mapped[str] = mapped_column(sa.Text)
    kind: Mapped[TaskKind] = mapped_column(_enum(TaskKind))
    title: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[TaskStatus] = mapped_column(_enum(TaskStatus))
    assignee_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    assignee_ref: Mapped[str | None] = mapped_column(sa.Text)  # people id (external assignee)
    assignee_name: Mapped[str | None] = mapped_column(sa.Text)
    waiting_on: Mapped[str | None] = mapped_column(sa.Text)
    due_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    priority: Mapped[Priority] = mapped_column(_enum(Priority))
    blocks_closure: Mapped[bool] = mapped_column(sa.Boolean)
    result_note: Mapped[str | None] = mapped_column(sa.Text)
    playbook_step: Mapped[str | None] = mapped_column(sa.Text)
    created_by: Mapped[CreatedBy] = mapped_column(_enum(CreatedBy))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    closed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class TicketEventRow(Base):
    """Append-only audit trail: every change to a case or task, with its cause."""

    __tablename__ = "ticket_events"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), unique=True)  # event order
    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("tasks.id"))
    at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    actor: Mapped[EventActor] = mapped_column(_enum(EventActor))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    kind: Mapped[TicketEventKind] = mapped_column(_enum(TicketEventKind))
    cause: Mapped[str] = mapped_column(sa.Text)
    data: Mapped[dict] = mapped_column(JSONB, server_default=sa.text("'{}'::jsonb"))


class UnitHold(Base):
    """A unit taken out of offer while a case needs it. One open hold per unit and case."""

    __tablename__ = "unit_holds"
    __table_args__ = (
        sa.Index(
            "uq_unit_holds_open_per_ticket",
            "unit_id",
            "ticket_id",
            unique=True,
            postgresql_where=sa.text("status <> 'released'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    unit_id: Mapped[str] = mapped_column(sa.ForeignKey("units.id"), index=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("tasks.id"))
    kind: Mapped[HoldKind] = mapped_column(_enum(HoldKind))
    reason: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[HoldStatus] = mapped_column(_enum(HoldStatus), index=True)
    placed_by: Mapped[HoldPlacer] = mapped_column(_enum(HoldPlacer))
    placed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    release_proposed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    released_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    released_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    release_note: Mapped[str | None] = mapped_column(sa.Text)


class Conversation(Base):
    """One guest thread; bound to at most one ticket (`tickets.conversation_id`).

    A thread without a ticket is a draft.
    """

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    reservation_id: Mapped[str] = mapped_column(sa.ForeignKey("reservations.id"), index=True)
    owner: Mapped[ConversationOwner] = mapped_column(
        _enum(ConversationOwner), server_default=ConversationOwner.agent.value
    )
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    language: Mapped[str] = mapped_column(sa.Text, server_default="en")
    handoff_card: Mapped[dict | None] = mapped_column(JSONB)
    agent_confidence: Mapped[float | None] = mapped_column(sa.Float)
    guest_frustration: Mapped[float | None] = mapped_column(sa.Float)
    attention_reason: Mapped[str | None] = mapped_column(sa.Text)
    # A voice turn decided staff must ring before any call existed; the next call starts ringing.
    ring_pending: Mapped[bool] = mapped_column(sa.Boolean, default=False, server_default=sa.false())
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class Notification(Base):
    """In-app staff notification row (plan 4.3)."""

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("users.id"), index=True)
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("tickets.id"))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("conversations.id"))
    kind: Mapped[str] = mapped_column(sa.Text)
    title: Mapped[str] = mapped_column(sa.Text)
    body: Mapped[str] = mapped_column(sa.Text)
    link: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    read_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("conversations.id"))
    role: Mapped[MessageRole] = mapped_column(_enum(MessageRole))
    text: Mapped[str] = mapped_column(sa.Text)
    at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    seq: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), unique=True)  # order within ties
    llm_meta: Mapped[dict | None] = mapped_column(JSONB)


class Call(Base):
    """A voice call on a ticket thread (plan 7.2 B1). At most one live call per conversation."""

    __tablename__ = "calls"
    __table_args__ = (
        sa.Index(
            "uq_calls_live_conversation",
            "conversation_id",
            unique=True,
            postgresql_where=sa.text("state <> 'ended'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("conversations.id"), index=True
    )
    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"))
    state: Mapped[CallState] = mapped_column(_enum(CallState), server_default=CallState.agent.value)
    reason: Mapped[str | None] = mapped_column(sa.Text)
    emergency: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    ring_stage: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    declined_user_ids: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    guard_blocks: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    claimed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    started_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    needs_human_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    summary: Mapped[str | None] = mapped_column(sa.Text)
    outcome: Mapped[str | None] = mapped_column(sa.Text)
    follow_ups: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    summary_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    first_seq: Mapped[int | None] = mapped_column(sa.BigInteger)  # newest message seq at call start
    last_seq: Mapped[int | None] = mapped_column(sa.BigInteger)  # newest message seq at call end


class KnowledgeItem(Base):
    """Published, AI-eligible knowledge entries imported from knowledge.json."""

    __tablename__ = "knowledge_items"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    title: Mapped[str] = mapped_column(sa.Text)
    tags: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    body: Mapped[str] = mapped_column(sa.Text)
    links: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))


class UnitKnowledge(Base):
    """A learned answer about one apartment, saved by a colleague from a guest conversation."""

    __tablename__ = "unit_knowledge"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    unit_id: Mapped[str] = mapped_column(sa.ForeignKey("units.id"), index=True)
    question: Mapped[str] = mapped_column(sa.Text)
    answer: Mapped[str] = mapped_column(sa.Text)
    source_ticket_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("tickets.id"))
    answered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))


class Person(Base):
    """Arbio people directory (staff, technicians, cleaners, owners, tools)."""

    __tablename__ = "people"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    kind: Mapped[str] = mapped_column(sa.Text)  # Employee, Technician, Team, Cleaner, Owner, ...
    name: Mapped[str] = mapped_column(sa.Text)
    description: Mapped[str] = mapped_column(sa.Text, server_default="")
    team_id: Mapped[str | None] = mapped_column(sa.Text)  # parent people id
    status: Mapped[str] = mapped_column(sa.Text)
    city: Mapped[str | None] = mapped_column(sa.Text)
    email: Mapped[str | None] = mapped_column(sa.Text)
    phone: Mapped[str | None] = mapped_column(sa.Text)
    raw: Mapped[dict] = mapped_column(JSONB)


class Job(Base):
    """Cleaning and repair jobs from Arbio (cleaning_and_repairs.json)."""

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    unit_id: Mapped[str | None] = mapped_column(sa.ForeignKey("units.id"))
    reservation_id: Mapped[str | None] = mapped_column(sa.Text)
    name: Mapped[str] = mapped_column(sa.Text)
    department: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.Text)
    status_name: Mapped[str] = mapped_column(sa.Text)
    scheduled_date: Mapped[date | None] = mapped_column(sa.Date)
    scheduled_time: Mapped[str | None] = mapped_column(sa.Text)
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    assignees: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    notes: Mapped[str | None] = mapped_column(sa.Text)
    raw: Mapped[dict] = mapped_column(JSONB)


class SmartDevice(Base):
    """Smart locks and pinpads (smart_locks.json devices)."""

    __tablename__ = "smart_devices"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text)
    provider: Mapped[str] = mapped_column(sa.Text)
    external_id: Mapped[str] = mapped_column(sa.Text)
    device_kind: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.Text)
    battery_level: Mapped[int | None] = mapped_column(sa.Integer)
    last_seen_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    raw: Mapped[dict] = mapped_column(JSONB)


class AccessCode(Base):
    """Guest door codes (smart_locks.json accessCodes). Never sent to guests by the agent."""

    __tablename__ = "access_codes"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    device_id: Mapped[str] = mapped_column(sa.ForeignKey("smart_devices.id"))
    reservation_id: Mapped[str | None] = mapped_column(sa.Text)
    code: Mapped[str] = mapped_column(sa.Text)
    valid_from: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    status: Mapped[str] = mapped_column(sa.Text)


class InboundEmail(Base):
    """Owner, partner and vendor mail imported from emails.json; routed by ingest_event."""

    __tablename__ = "inbound_emails"

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    from_name: Mapped[str | None] = mapped_column(sa.Text)
    from_email: Mapped[str] = mapped_column(sa.Text)
    subject: Mapped[str] = mapped_column(sa.Text)
    body: Mapped[str] = mapped_column(sa.Text)
    attachments: Mapped[list] = mapped_column(JSONB, server_default=sa.text("'[]'::jsonb"))
    read: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    mailbox: Mapped[str] = mapped_column(sa.Text)
    raw: Mapped[dict] = mapped_column(JSONB)


class OutboundMessage(Base):
    """A guest-facing draft written for a child case. Nothing reaches a guest before approval."""

    __tablename__ = "outbound_messages"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    ticket_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("tickets.id"))
    reservation_id: Mapped[str] = mapped_column(sa.ForeignKey("reservations.id"))
    text: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[OutboundStatus] = mapped_column(_enum(OutboundStatus))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
