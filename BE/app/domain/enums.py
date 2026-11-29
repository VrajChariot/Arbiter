from enum import StrEnum


class Priority(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"
    urgent = "urgent"


class Scope(StrEnum):
    reservation = "reservation"
    unit = "unit"
    multi_unit = "multi_unit"


class TicketStatus(StrEnum):
    open = "open"
    in_progress = "in_progress"
    waiting = "waiting"
    close_proposed = "close_proposed"
    resolved_by_agent = "resolved_by_agent"
    resolved = "resolved"


CLOSED_STATUSES = frozenset({TicketStatus.resolved_by_agent, TicketStatus.resolved})


class TaskStatus(StrEnum):
    todo = "todo"
    in_progress = "in_progress"
    waiting = "waiting"
    done = "done"
    cancelled = "cancelled"


FINISHED_TASK_STATUSES = frozenset({TaskStatus.done, TaskStatus.cancelled})


class TaskKind(StrEnum):
    fix = "fix"
    cleaning = "cleaning"
    guest_contact = "guest_contact"
    approval = "approval"
    owner_consent = "owner_consent"
    calendar = "calendar"
    payment = "payment"
    info = "info"


class CreatedBy(StrEnum):
    agent = "agent"
    human = "human"
    manager_event = "manager_event"
    system = "system"


class EventActor(StrEnum):
    agent = "agent"
    human = "human"
    field = "field"
    system = "system"


class TicketEventKind(StrEnum):
    created = "created"
    updated = "updated"
    status_changed = "status_changed"
    priority_overridden = "priority_overridden"
    assigned = "assigned"
    close_proposed = "close_proposed"
    closed = "closed"
    note = "note"
    suggestion = "suggestion"
    agent_error = "agent_error"
    task_created = "task_created"
    task_updated = "task_updated"
    task_done = "task_done"
    reopened = "reopened"
    guest_informed = "guest_informed"
    fix_confirmed = "fix_confirmed"
    external_event = "external_event"
    check_flag = "check_flag"
    chased = "chased"
    overdue = "overdue"
    linked = "linked"
    agent_turn = "agent_turn"
    handoff = "handoff"
    triage = "triage"
    hold_placed = "hold_placed"
    hold_release_proposed = "hold_release_proposed"
    hold_released = "hold_released"
    hold_escalated = "hold_escalated"
    outbound_sent = "outbound_sent"
    outbound_rejected = "outbound_rejected"
    reservation_moved = "reservation_moved"
    relocation_offered = "relocation_offered"
    context_edited = "context_edited"
    knowledge_learned = "knowledge_learned"
    fix_requested = "fix_requested"
    fix_reminded = "fix_reminded"


class HoldKind(StrEnum):
    defect = "defect"
    pests = "pests"
    safety = "safety"
    closure = "closure"


class HoldStatus(StrEnum):
    active = "active"
    release_proposed = "release_proposed"
    released = "released"


class HoldPlacer(StrEnum):
    agent = "agent"
    human = "human"
    system = "system"


class ConversationOwner(StrEnum):
    agent = "agent"
    human = "human"


class MessageRole(StrEnum):
    guest = "guest"
    agent = "agent"
    human = "human"
    system = "system"


class SuggestionOutcome(StrEnum):
    accepted = "accepted"
    edited = "edited"
    ignored = "ignored"


class OutboundStatus(StrEnum):
    draft = "draft"
    sent = "sent"
    rejected = "rejected"
