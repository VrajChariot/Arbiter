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
