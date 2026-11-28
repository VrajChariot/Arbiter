from datetime import date

from app.adapters.arbio_import import load_arbio, map_unit
from app.agent.decision import AgentDecision
from app.agent.unit_facts import compact_unit_facts


def test_agent_decision_json_schema_has_no_empty_enum_values():
    # Gemini response_schema rejects "" inside any enum (`enum[i]: cannot be empty`).
    schema = AgentDecision.model_json_schema()
    for name, prop in schema.get("properties", {}).items():
        if "enum" in prop:
            assert all(v != "" for v in prop["enum"]), f"{name} has an empty enum value"
    for name, defn in schema.get("$defs", {}).items():
        if "enum" in defn:
            assert all(v != "" for v in defn["enum"]), f"{name} has an empty enum value"


def test_unit_facts_include_wifi_equipment_and_strip_money():
    ds = load_arbio("data/arbio")
    by_pms = {p["pmsId"]: p for p in ds.properties}
    loft = next(u for u in ds.units if u["profile"]["name"] == "Lindenhof Loft 31")
    mapped = map_unit(loft, by_pms)

    facts = compact_unit_facts(
        unit_name=mapped["name"],
        address=mapped["address"],
        city=mapped["city"],
        check_in=date(2026, 11, 27),
        check_out=date(2026, 11, 30),
        unit_raw=mapped["raw"],
    )

    assert "SSID=Lindenhof-31" in facts
    assert "password=Dachboden-3376" in facts
    assert "Electric heater" in facts
    assert "Cupboard in the hallway" in facts
    assert "no pets allowed" in facts
    # Prices from city nearby notes ("55 to 70 EUR") must not enter the guest prompt.
    assert "EUR" not in facts
    assert "€" not in facts
    # Internal operational notes (technician names, backup PINs) must not enter unit_facts.
    assert "Kowalczyk" not in facts
