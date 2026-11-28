"""Failure-mode checks (plan C.3): what Arbio says often goes wrong, as pure rules.

Source: HOW_WE_WORK.md "What often goes wrong". Each issue is shown as a flag on the board.
The unit-hold checks (plan C.9) are added with the holds.
Note: `job_done_but_problem_persists` is raised by the reconciler (rule 9), not here.
"""

import re
import uuid
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel

from app.domain.enums import CLOSED_STATUSES, HoldStatus, TicketStatus
from app.domain.playbook import Playbook
from app.domain.tasks import Case

UNOWNED_AFTER = timedelta(minutes=15)


class IssueCode(StrEnum):
    closed_without_guest_informed = "closed_without_guest_informed"
    guest_waiting_without_time = "guest_waiting_without_time"
    task_without_owner = "task_without_owner"
    task_overdue = "task_overdue"
    no_next_step = "no_next_step"
    cleaning_not_moved_with_checkout = "cleaning_not_moved_with_checkout"
    departure_cleaning_after_extension = "departure_cleaning_after_extension"
    request_with_wrong_team = "request_with_wrong_team"
    repeat_issue_on_unit = "repeat_issue_on_unit"
    held_unit_occupied = "held_unit_occupied"
    hold_overdue = "hold_overdue"
    moved_guest_without_hold = "moved_guest_without_hold"


class Issue(BaseModel):
    code: IssueCode
    ticket_id: uuid.UUID
    task_id: uuid.UUID | None = None
    message: str


class CleaningFacts(BaseModel):
    """The departure cleaning of this stay next to the stay's check-out (from the cleaning plan)."""

    checkout_at: datetime
    departure_cleaning_at: datetime | None  # None: no departure cleaning is planned


class CheckContext(BaseModel):
    last_guest_facing_message: str | None = None  # the last thing the guest was told
    cleaning: CleaningFacts | None = None
    repeat_of_closed_case: bool = False  # the caller found a closed case of this type on the unit


# Heuristic, EN and DE: a message that promises waiting but names no time or deadline.
_WAITING = re.compile(
    r"\b(soon|shortly|in a moment|momentarily|as soon as possible|asap|bald|gleich|in kürze|"
    r"demnächst|baldmöglichst|so schnell wie möglich)\b",
    re.IGNORECASE,
)
_TIME = re.compile(
    r"(\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(am|pm|uhr|h)\b|\bwithin\b|\bin \d+\b|\binnerhalb\b|"
    r"\b(today|tonight|tomorrow|heute|heute abend|morgen|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|until|bis)\b)",
    re.IGNORECASE,
)


def promises_wait_without_time(text: str | None) -> bool:
    return bool(text and _WAITING.search(text) and not _TIME.search(text))


def find_issues(
    case: Case, playbook: Playbook, context: CheckContext, now: datetime
) -> list[Issue]:
    issues: list[Issue] = []

    def add(code: IssueCode, message: str, task_id: uuid.UUID | None = None) -> None:
        issues.append(Issue(code=code, ticket_id=case.id, task_id=task_id, message=message))

    if (
        case.status in (CLOSED_STATUSES | {TicketStatus.close_proposed})
        and case.guest_informed_at is None
    ):
        add(
            IssueCode.closed_without_guest_informed,
            "Closed or proposed, but the guest was not told",
        )

    if promises_wait_without_time(context.last_guest_facing_message):
        add(
            IssueCode.guest_waiting_without_time,
            "The guest was told to wait without a time. Say until when, or when you write again",
        )

    if case.is_open:
        for task in case.tasks:
            if not task.is_open:
                continue
            unowned = task.assignee_user_id is None and task.assignee_ref is None
            old = task.created_at is not None and now - task.created_at >= UNOWNED_AFTER
            if task.blocks_closure and unowned and old:
                add(IssueCode.task_without_owner, f"No one owns: {task.title}", task.id)
            if task.due_at is not None and task.due_at < now:
                add(IssueCode.task_overdue, f"Overdue: {task.title} ({task.team})", task.id)
        if case.status is not TicketStatus.close_proposed and not case.open_blocking_tasks():
            add(IssueCode.no_next_step, "Open case with no open task: nobody has the next step")

    if context.repeat_of_closed_case and case.is_open:
        add(
            IssueCode.repeat_issue_on_unit,
            "The same problem was closed earlier on this unit: look for the cause, "
            "not only the symptom",
        )

    case_type = playbook.case(case.case_type) if case.case_type else None
    if case_type is not None:
        allowed = {case_type.team, *case_type.notify_teams, "guest_comms"}
        for task in case.tasks:
            if task.is_open and task.team not in allowed:
                add(
                    IssueCode.request_with_wrong_team,
                    f"{task.title} sits with {task.team}, which the playbook does not name",
                    task.id,
                )

    facts = context.cleaning
    if facts is not None and facts.departure_cleaning_at is not None:
        cleaning, checkout = facts.departure_cleaning_at, facts.checkout_at
        if cleaning.date() < checkout.date():
            add(
                IssueCode.departure_cleaning_after_extension,
                "The stay was extended but the old departure cleaning is still planned: "
                "a cleaner would arrive during the stay",
            )
        elif cleaning < checkout:
            add(
                IssueCode.cleaning_not_moved_with_checkout,
                "The cleaning starts before the guest leaves: the cleaning time did not move "
                "with the check-out time",
            )
    return issues


class HoldFacts(BaseModel):
    """One unit hold of a case, as the store reports it."""

    status: HoldStatus
    placed_at: datetime
    max_age_hours: int | None  # from the playbook hold rule
    unit_occupied: bool  # a guest is booked into the unit now


def hold_issues(
    case: Case, holds: list[HoldFacts], *, moved_without_hold: bool, now: datetime
) -> list[Issue]:
    """Hold checks (plan C.9): a held unit still occupied, a hold older than its rule allows,
    and a guest moved out of a unit with no hold placed on it."""
    issues: list[Issue] = []

    def add(code: IssueCode, message: str) -> None:
        issues.append(Issue(code=code, ticket_id=case.id, message=message))

    open_holds = [h for h in holds if h.status != HoldStatus.released]
    if any(h.unit_occupied for h in open_holds):
        add(IssueCode.held_unit_occupied, "A held unit is still occupied by a guest")
    for h in open_holds:
        if h.max_age_hours is not None and now - h.placed_at >= timedelta(hours=h.max_age_hours):
            add(IssueCode.hold_overdue, f"Unit hold older than {h.max_age_hours} hours")
            break
    if moved_without_hold:
        add(IssueCode.moved_guest_without_hold, "The guest was moved but the unit is not held")
    return issues
