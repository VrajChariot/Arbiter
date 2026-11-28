import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.domain.playbook import Playbook

PLAYBOOK = Path(__file__).resolve().parents[2] / "playbook" / "playbook.yaml"


@pytest.fixture
def raw() -> dict:
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))


def test_shipped_playbook_is_valid(raw):
    pb = Playbook.model_validate(raw)
    assert len(pb.case_types) >= 5
    case = pb.case("no_heating_hot_water")
    assert case is not None and case.team == "property_management"


def test_unknown_team_is_rejected_with_a_clear_message(raw):
    raw["case_types"][0]["team"] = "plumbing"
    with pytest.raises(ValidationError, match="unknown team 'plumbing'"):
        Playbook.model_validate(raw)


def test_unknown_notify_team_is_rejected(raw):
    raw["case_types"][0]["notify_teams"] = ["nobody"]
    with pytest.raises(ValidationError, match="unknown team 'nobody'"):
        Playbook.model_validate(raw)


def test_duplicate_case_ids_are_rejected(raw):
    raw["case_types"].append(copy.deepcopy(raw["case_types"][0]))
    with pytest.raises(ValidationError, match="duplicate case type ids"):
        Playbook.model_validate(raw)


@pytest.mark.parametrize("lang", ["en", "de"])
def test_emergency_needs_en_and_de(raw, lang):
    del raw["emergency"]["guest_message"][lang]
    with pytest.raises(ValidationError, match=f"needs a '{lang}' text"):
        Playbook.model_validate(raw)


def test_every_emergency_text_must_name_112(raw):
    raw["emergency"]["guest_message"]["it"] = "Chiama aiuto."
    with pytest.raises(ValidationError, match="must contain 112"):
        Playbook.model_validate(raw)


def test_every_priority_needs_a_response_target(raw):
    del raw["response_targets"]["urgent"]
    with pytest.raises(ValidationError, match="response_targets missing"):
        Playbook.model_validate(raw)


def test_unknown_fields_are_rejected(raw):
    raw["case_types"][0]["colour"] = "red"
    with pytest.raises(ValidationError, match="colour"):
        Playbook.model_validate(raw)


def test_no_money_amounts_in_guest_facing_text(raw):
    """The playbook never carries amounts: that is a person's decision."""
    import re

    pb = Playbook.model_validate(raw)
    texts = [c.guest_message for c in pb.case_types] + pb.unit_closure.guest_options
    texts += list(pb.emergency.guest_message.values())
    assert not [t for t in texts if re.search(r"[€$]|\d+\s?(EUR|euro|%)", t, re.I)]


def test_cases_without_a_written_arbio_process_are_marked_as_assumptions(raw):
    """HOW_WE_WORK.md has no process for these; the playbook must say its steps are assumptions."""
    pb = Playbook.model_validate(raw)
    for case_id in ("pests", "noise_or_house_rules", "pet_request"):
        case = pb.case(case_id)
        assert case is not None
        assert any("No written Arbio process" in u for u in case.unsettled), case_id


def test_hold_rules_ship_for_the_unit_cases(raw):
    pb = Playbook.model_validate(raw)
    modes = {c.id: (c.hold.mode, c.hold.kind) for c in pb.case_types}
    assert modes["pests"] == ("auto", "pests")
    assert modes["safety_device"] == ("auto", "safety")
    assert modes["mould_or_health_hazard"] == ("auto", "safety")
    assert modes["broken_in_flat"] == ("propose", "defect")
    assert modes["wifi_internet"] == ("propose", "defect")
    assert modes["no_heating_hot_water"] == ("auto", "defect")
    assert modes["building_emergency"] == ("auto", "defect")
    house = pb.case("house_info")
    pests = pb.case("pests")
    assert house is not None and pests is not None
    assert house.hold.mode == "none"
    assert pests.relocation_autonomy == "auto"


def test_hold_rule_rejects_unknown_mode(raw):
    raw["case_types"][0]["hold"] = {"mode": "always"}
    with pytest.raises(ValidationError):
        Playbook.model_validate(raw)
