"""Compacts `Unit.raw` and `Reservation` into guest-safe, prompt-ready facts (plan 4.1).

Rules:
- Include Wi-Fi, equipment and its status, facilities, technical notes, guest FAQs, check-in steps
  (without staff-only backup keybox PINs), house rules, pet limits, address/city, and stay dates.
- Strip currency/fee figures so the model is never tempted to echo amounts into a guest reply.
"""

import re
from datetime import date
from typing import Any

_MONEY_SENTENCE = re.compile(
    r"[^.!?\n]*(?:[€$£]|\b\d+(?:[.,]\d+)?\s*(?:eur|euro|euros|usd)\b)[^.!?\n]*[.!?]?",
    re.IGNORECASE,
)


def _strip_money(text: str) -> str:
    cleaned = _MONEY_SENTENCE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def compact_unit_facts(
    *,
    unit_name: str,
    address: str | None,
    city: str | None,
    check_in: date,
    check_out: date,
    unit_raw: dict[str, Any] | None,
) -> str:
    raw = unit_raw or {}
    unit = raw.get("unit") or {}
    building = raw.get("building") or {}
    prop = raw.get("property") or {}
    city_layer = raw.get("city") or {}
    profile = unit.get("profile") or {}

    lines: list[str] = [
        f"Stay dates: check-in {check_in.isoformat()}, check-out {check_out.isoformat()}",
        f"Apartment: {unit_name}",
    ]
    if address:
        lines.append(f"Address: {address}")
    elif city:
        lines.append(f"City: {city}")

    loc = profile.get("locationInBuilding")
    if loc:
        lines.append(f"Location in building: {loc}")
    if unit.get("maxOccupancy") is not None:
        pets = unit.get("maxPetsAllowed", 0)
        pets_note = "no pets allowed" if pets == 0 else f"up to {pets} pet(s)"
        lines.append(f"Capacity: max {unit['maxOccupancy']} guests; pets: {pets_note}")

    wifi = profile.get("wifiDetails") or {}
    if wifi.get("ssid") or wifi.get("password"):
        parts = [f"SSID={wifi.get('ssid') or '-'}", f"password={wifi.get('password') or '-'}"]
        if wifi.get("routerLocation"):
            parts.append(f"router location={wifi['routerLocation']}")
        if wifi.get("instructions"):
            parts.append(f"notes={wifi['instructions']}")
        lines.append("Wi-Fi: " + "; ".join(parts))

    tech = profile.get("technical") or {}
    tech_parts = [f"{k}: {v}" for k, v in tech.items() if v]
    if tech_parts:
        lines.append("Technical: " + " | ".join(tech_parts))

    fac = profile.get("facilities") or {}
    fac_parts = [f"{k}: {_strip_money(str(v))}" for k, v in fac.items() if v]
    if fac_parts:
        lines.append("Facilities: " + " | ".join(p for p in fac_parts if p))

    for layer in (prop, building, unit):
        parking = ((layer.get("accessInfo") or {}).get("parking") or {}).get("instructions")
        if parking:
            cleaned = _strip_money(str(parking))
            if cleaned:
                lines.append(f"Parking: {cleaned}")
            break

    steps: list[tuple[int, str]] = []
    for layer in (prop, building, unit):
        for step in (layer.get("accessInfo") or {}).get("checkInSteps") or []:
            order = int(step.get("order") or 99)
            name = step.get("name") or "Step"
            desc = step.get("description")
            methods = [
                m.get("instructions")
                for m in (step.get("accessMethods") or [])
                if m.get("instructions")
            ]
            detail = " ".join(x for x in ([desc] if desc else []) + methods if x)
            if detail:
                steps.append((order, f"{order}. {name}: {detail}"))
    if steps:
        steps.sort(key=lambda item: item[0])
        lines.append("Check-in steps:\n" + "\n".join(f"  {text}" for _, text in steps))

    equip_lines: list[str] = []
    for item in unit.get("equipmentAndAmenities") or []:
        if item.get("suppressed"):
            continue
        name = item.get("name")
        if not name:
            continue
        status = item.get("status") or "operational"
        bits = [status]
        if item.get("brand"):
            bits.append(str(item["brand"]))
        if item.get("location"):
            bits.append(f"in {item['location']}")
        if item.get("availabilityType") == "on_request" or item.get("isOnDemand"):
            bits.append("on request")
        if item.get("statusNote"):
            bits.append(str(item["statusNote"]))
        equip_lines.append(f"  - {name} ({', '.join(bits)})")
    if equip_lines:
        lines.append("Equipment and amenities:\n" + "\n".join(equip_lines))

    faqs: list[str] = []
    for layer in (city_layer, prop, building, unit):
        for faq in (layer.get("operationalInfo") or {}).get("faqs") or []:
            if (
                faq.get("category") in (None, "guest")
                and faq.get("title")
                and faq.get("description")
            ):
                faqs.append(f"  - {faq['title']}: {_strip_money(str(faq['description']))}")
    if faqs:
        lines.append("Guest FAQs:\n" + "\n".join(faqs))

    rules = unit.get("houseRules") or building.get("houseRules") or prop.get("houseRules")
    if rules:
        lines.append(f"House rules: {_strip_money(str(rules))}")

    nearby: list[str] = []
    for layer in (unit, building, prop, city_layer):
        for place in layer.get("nearby") or []:
            if place.get("title") and place.get("description"):
                desc = _strip_money(str(place["description"]))
                if desc:
                    nearby.append(f"  - {place['title']}: {desc}")
    if nearby:
        lines.append("Nearby:\n" + "\n".join(nearby[:6]))

    return "\n".join(lines)
