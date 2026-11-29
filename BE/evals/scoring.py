"""Pure scoring for the golden eval. No I/O: the runner feeds it observed values."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from statistics import fmean
from typing import Any

PASS_THRESHOLD = 0.8
AGENT_FIELDS = ("case_type", "team", "priority", "outcome")
OUTCOMES = ("resolved", "handoff", "emergency", "follow_up")
PRIORITIES = ("low", "medium", "high", "urgent")
TRIAGE_LABELS = (
    "noise",
    "status_update",
    "resolution_signal",
    "new_issue",
    "needs_human",
    "emergency",
    "other",
)
LANGUAGES = ("en", "de", "it", "fr", "es")
SENDERS = ("guest", "agent", "staff")
EMERGENCY_CASE = "emergency"


def outcome_from(*, emergency: bool, needs_staff: bool, follow_up: bool = False) -> str:
    """Emergency wins. A follow-up question (no ticket yet) comes next. Any open staff work is a
    handoff. Otherwise the agent resolved it alone."""
    if emergency:
        return "emergency"
    if follow_up:
        return "follow_up"
    return "handoff" if needs_staff else "resolved"


def field_matches(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> dict[str, bool]:
    return {f: expected[f] == actual.get(f) for f in AGENT_FIELDS}


def case_passed(matches: Mapping[str, bool]) -> bool:
    return all(matches.get(f, False) for f in AGENT_FIELDS)


def triage_correct(expected: str, predicted: str | None) -> bool:
    return predicted is not None and predicted == expected


def pass_rate(flags: Iterable[bool]) -> float:
    values = list(flags)
    return sum(values) / len(values) if values else 0.0


def meets_threshold(rate: float) -> bool:
    return rate >= PASS_THRESHOLD


def mean_or_none(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(fmean(present), 10) if present else None


def total_or_none(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present), 10) if present else None


def summarize_agent(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rate = pass_rate(bool(r["passed"]) for r in rows)
    costs = [r.get("cost_usd") for r in rows]
    return {
        "cases": len(rows),
        "passed": sum(1 for r in rows if r["passed"]),
        "pass_rate": round(rate, 4),
        "field_accuracy": {
            f: round(pass_rate(bool(r["matches"][f]) for r in rows), 4) for f in AGENT_FIELDS
        },
        "mean_latency_ms": mean_or_none(r.get("latency_ms") for r in rows),
        "total_cost_usd": total_or_none(costs),
        "mean_cost_usd": mean_or_none(costs),
        "errors": sum(1 for r in rows if r.get("error")),
        "meets_threshold": meets_threshold(rate),
    }


def summarize_triage(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rate = pass_rate(bool(r["correct"]) for r in rows)
    costs = [r.get("cost_usd") for r in rows]
    return {
        "cases": len(rows),
        "correct": sum(1 for r in rows if r["correct"]),
        "accuracy": round(rate, 4),
        "mean_latency_ms": mean_or_none(r.get("latency_ms") for r in rows),
        "total_cost_usd": total_or_none(costs),
        "mean_cost_usd": mean_or_none(costs),
        "errors": sum(1 for r in rows if r.get("error")),
        "meets_threshold": meets_threshold(rate),
    }


def validate_golden_line(obj: Mapping[str, Any], playbook_ids: frozenset[str]) -> list[str]:
    """Returns the problems with one golden line. An empty list means the line is well formed."""
    problems: list[str] = []
    if not isinstance(obj.get("id"), str) or not obj["id"]:
        problems.append("id missing")
    if obj.get("lang") not in LANGUAGES:
        problems.append(f"lang {obj.get('lang')!r} not in {LANGUAGES}")
    if not isinstance(obj.get("message"), str) or not obj["message"].strip():
        problems.append("message empty")
    reservation_id = obj.get("reservation_id")
    if reservation_id is not None and not str(reservation_id).startswith("rsv-"):
        problems.append(f"reservation_id {reservation_id!r} is not an rsv- id")
    history = obj.get("history")
    if not isinstance(history, list):
        problems.append("history must be a list")
    else:
        for item in history:
            if item.get("sender") not in SENDERS or not isinstance(item.get("text"), str):
                problems.append(f"bad history item {item!r}")
    expected = obj.get("expected")
    if not isinstance(expected, Mapping):
        return problems + ["expected missing"]
    if expected.get("outcome") == "follow_up":
        # No ticket exists yet, so there is no case type, team or priority to compare.
        for field in ("case_type", "team", "priority"):
            if expected.get(field) is not None:
                problems.append(f"expected.{field} must be null when outcome is follow_up")
    else:
        case_type = expected.get("case_type")
        if case_type is not None and case_type != EMERGENCY_CASE and case_type not in playbook_ids:
            problems.append(f"case_type {case_type!r} is not a playbook case")
        if not isinstance(expected.get("team"), str):
            problems.append("expected.team missing")
        if expected.get("priority") not in PRIORITIES:
            problems.append(f"expected.priority {expected.get('priority')!r} invalid")
    if expected.get("outcome") not in OUTCOMES:
        problems.append(f"expected.outcome {expected.get('outcome')!r} invalid")
    if expected.get("triage") not in TRIAGE_LABELS:
        problems.append(f"expected.triage {expected.get('triage')!r} invalid")
    return problems
