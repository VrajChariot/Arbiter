import json
from collections import Counter
from pathlib import Path

from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.use_cases.ingest_event import TRIAGE_OPTIONS
from evals.scoring import (
    AGENT_FIELDS,
    PASS_THRESHOLD,
    TRIAGE_LABELS,
    case_passed,
    field_matches,
    meets_threshold,
    outcome_from,
    pass_rate,
    summarize_agent,
    summarize_triage,
    triage_correct,
    validate_golden_line,
)

BE = Path(__file__).resolve().parents[2]
GOLDEN = BE / "evals" / "golden.jsonl"

EXPECTED = {
    "case_type": "house_info",
    "team": "guest_comms",
    "priority": "low",
    "outcome": "resolved",
}


def test_outcome_emergency_wins_over_staff_work() -> None:
    assert outcome_from(emergency=True, needs_staff=True) == "emergency"
    assert outcome_from(emergency=True, needs_staff=False) == "emergency"


def test_outcome_handoff_when_staff_has_work() -> None:
    assert outcome_from(emergency=False, needs_staff=True) == "handoff"


def test_outcome_resolved_when_agent_answered_alone() -> None:
    assert outcome_from(emergency=False, needs_staff=False) == "resolved"


def test_outcome_follow_up_when_the_agent_asked_instead_of_opening_a_ticket() -> None:
    assert outcome_from(emergency=False, needs_staff=False, follow_up=True) == "follow_up"
    assert outcome_from(emergency=True, needs_staff=False, follow_up=True) == "emergency"


def test_follow_up_golden_line_has_no_ticket_fields() -> None:
    ids = frozenset({"item_request"})
    line = {
        "id": "thin",
        "lang": "en",
        "history": [],
        "message": "Something is wrong.",
        "expected": {
            "case_type": None,
            "team": None,
            "priority": None,
            "outcome": "follow_up",
            "triage": "new_issue",
        },
    }
    assert validate_golden_line(line, ids) == []
    line["expected"] = {**line["expected"], "team": "guest_comms"}
    problems = validate_golden_line(line, ids)
    assert problems == ["expected.team must be null when outcome is follow_up"]


def test_field_matches_exact_and_per_field() -> None:
    assert field_matches(EXPECTED, dict(EXPECTED)) == {f: True for f in AGENT_FIELDS}
    wrong_priority = dict(EXPECTED, priority="high")
    matches = field_matches(EXPECTED, wrong_priority)
    assert matches == {"case_type": True, "team": True, "priority": False, "outcome": True}


def test_field_matches_missing_actual_field_is_a_miss() -> None:
    assert field_matches(EXPECTED, {})["team"] is False


def test_case_passed_requires_every_field() -> None:
    assert case_passed({f: True for f in AGENT_FIELDS}) is True
    assert case_passed({"case_type": True, "team": True, "priority": True}) is False
    assert case_passed({f: True for f in AGENT_FIELDS} | {"outcome": False}) is False


def test_pass_rate_empty_is_zero_and_mixed_is_fraction() -> None:
    assert pass_rate([]) == 0.0
    assert pass_rate([True, True, True, False]) == 0.75


def test_threshold_boundary_is_inclusive() -> None:
    assert PASS_THRESHOLD == 0.8
    assert meets_threshold(0.8) is True
    assert meets_threshold(0.79) is False


def test_triage_correct_needs_a_prediction() -> None:
    assert triage_correct("noise", "noise") is True
    assert triage_correct("noise", "new_issue") is False
    assert triage_correct("noise", None) is False


def test_triage_labels_match_the_classifier_options() -> None:
    assert set(TRIAGE_LABELS) == set(TRIAGE_OPTIONS)


def _agent_row(passed: bool, latency: float, cost: float | None, error: str | None = None) -> dict:
    matches = {f: passed for f in AGENT_FIELDS}
    return {
        "passed": passed,
        "matches": matches,
        "latency_ms": latency,
        "cost_usd": cost,
        "error": error,
    }


def test_summarize_agent_counts_rate_latency_and_cost() -> None:
    rows = [
        _agent_row(True, 1000.0, 0.001),
        _agent_row(True, 3000.0, None),
        _agent_row(False, 2000.0, 0.003, error="boom"),
        _agent_row(True, 2000.0, 0.002),
        _agent_row(True, 4000.0, 0.004),
    ]
    s = summarize_agent(rows)
    assert s["cases"] == 5
    assert s["passed"] == 4
    assert s["pass_rate"] == 0.8
    assert s["meets_threshold"] is True
    assert s["mean_latency_ms"] == 2400.0
    assert s["total_cost_usd"] == 0.01
    assert s["mean_cost_usd"] == 0.0025
    assert s["errors"] == 1
    assert s["field_accuracy"] == {f: 0.8 for f in AGENT_FIELDS}


def test_summarize_agent_without_any_cost_reports_none() -> None:
    s = summarize_agent([_agent_row(False, 10.0, None)])
    assert s["total_cost_usd"] is None
    assert s["mean_cost_usd"] is None
    assert s["meets_threshold"] is False


def test_summarize_triage_accuracy_and_cost() -> None:
    rows = [
        {"correct": True, "latency_ms": 400.0, "cost_usd": 0.0001, "error": None},
        {"correct": False, "latency_ms": 600.0, "cost_usd": 0.0003, "error": None},
        {"correct": True, "latency_ms": 500.0, "cost_usd": None, "error": None},
    ]
    s = summarize_triage(rows)
    assert s["correct"] == 2
    assert s["accuracy"] == 0.6667
    assert s["mean_latency_ms"] == 500.0
    assert s["total_cost_usd"] == 0.0004
    assert s["meets_threshold"] is False


def test_golden_file_is_well_formed_and_covers_the_plan() -> None:
    playbook = YamlPlaybookProvider(BE / "playbook" / "playbook.yaml").get()
    ids = frozenset(ct.id for ct in playbook.case_types)
    lines = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line]

    assert len(lines) >= 24
    assert len({line["id"] for line in lines}) == len(lines)
    problems = [p for line in lines for p in validate_golden_line(line, ids)]
    assert problems == []

    langs = {line["lang"] for line in lines}
    assert {"en", "de", "it", "fr", "es"} <= langs

    cases = Counter(line["expected"]["case_type"] for line in lines)
    for info_case in ("house_info", "checkin_instructions", "local_tip"):
        assert cases[info_case] >= 2, info_case
    assert cases["emergency"] >= 2

    outcomes = Counter(line["expected"]["outcome"] for line in lines)
    assert outcomes["resolved"] and outcomes["handoff"] and outcomes["emergency"]
    assert {line["expected"]["triage"] for line in lines} <= set(TRIAGE_LABELS)


def test_validate_golden_line_reports_bad_fields() -> None:
    ids = frozenset({"house_info"})
    bad = {
        "id": "x",
        "lang": "pt",
        "message": "  ",
        "history": [{"sender": "bot", "text": "hi"}],
        "expected": {
            "case_type": "made_up",
            "team": "guest_comms",
            "priority": "later",
            "outcome": "maybe",
            "triage": "other",
        },
    }
    problems = validate_golden_line(bad, ids)
    assert any("lang" in p for p in problems)
    assert any("message" in p for p in problems)
    assert any("bad history" in p for p in problems)
    assert any("made_up" in p for p in problems)
    assert any("priority" in p for p in problems)
    assert any("outcome" in p for p in problems)
