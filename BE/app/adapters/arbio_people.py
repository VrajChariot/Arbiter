"""Derives the login-capable users from the Arbio people list (BE/data/arbio/people.json).

Roles are a mapping decision, not Arbio policy:
- Guest Communication employees      -> specialist (password)
- Property managers, Guest Experience -> manager (password)
- Field Ops employees, technician and cleaning-partner companies with an email
                                         -> field (no password)
Everyone else (Central Ops, FinOps, owners, individual cleaners, tools) gets no login.
"""

from dataclasses import dataclass
from typing import Any

from app.domain.auth import Role


@dataclass(frozen=True)
class SeedUser:
    email: str
    name: str
    role: Role
    team: str | None
    phone: str | None


def _contact(person: dict[str, Any], kind: str) -> str | None:
    for c in person.get("contacts", []):
        if c["type"] == kind:
            return c["value"]
    return None


def _role_team(person: dict[str, Any]) -> tuple[Role, str] | None:
    kind, desc = person["type"], person.get("description", "")
    if kind == "Employee":
        if desc.startswith("Guest Communication"):
            return Role.specialist, "guest_comms"
        if desc.startswith("Property Manager"):
            return Role.manager, "property_management"
        if desc.startswith("Guest Experience"):
            return Role.manager, "guest_experience"
        if desc.startswith("Field Ops"):
            return Role.field, "field_ops"
    elif kind == "Technician":
        return Role.field, "maintenance"
    elif kind == "Team" and "Cleaning partner" in desc:
        return Role.field, "cleaning"
    return None


def staff_from_people(people: list[dict[str, Any]]) -> list[SeedUser]:
    users: list[SeedUser] = []
    for person in people:
        if person.get("status") != "active":
            continue
        rt = _role_team(person)
        email = _contact(person, "email")
        if rt is None or email is None:
            continue
        role, team = rt
        users.append(
            SeedUser(
                email=email.strip().lower(),
                name=person["name"],
                role=role,
                team=team,
                phone=_contact(person, "phone"),
            )
        )
    return users
