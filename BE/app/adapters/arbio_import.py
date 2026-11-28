"""Loads the Arbio mock data pack (BE/data/arbio) and upserts the directory tables.

Field mapping is documented in the repo README under "Data mapping".
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import (
    AccessCode,
    Guest,
    InboundEmail,
    Job,
    KnowledgeItem,
    Person,
    Reservation,
    SmartDevice,
    Unit,
)

Record = dict[str, Any]


@dataclass
class ArbioDataset:
    snapshot_at: str
    units: list[Record]
    properties: list[Record]  # city, property and building layers
    reservations: list[Record]
    people: list[Record]
    situations: list[Record] = field(default_factory=list)
    knowledge: list[Record] = field(default_factory=list)
    jobs: list[Record] = field(default_factory=list)
    devices: list[Record] = field(default_factory=list)
    access_codes: list[Record] = field(default_factory=list)
    emails: list[Record] = field(default_factory=list)


def _load(directory: Path, name: str) -> Any:
    return json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))


def load_arbio(directory: str | Path) -> ArbioDataset:
    d = Path(directory)
    return ArbioDataset(
        snapshot_at=_load(d, "_meta")["snapshotAt"],
        units=_load(d, "units"),
        properties=_load(d, "properties"),
        reservations=_load(d, "reservations"),
        people=_load(d, "people"),
        jobs=_load(d, "cleaning_and_repairs"),
        devices=_load(d, "smart_locks")["devices"],
        access_codes=_load(d, "smart_locks")["accessCodes"],
        emails=_load(d, "emails"),
        situations=_load(d, "situations"),
        knowledge=_load(d, "knowledge"),
    )


def _layers(unit: Record, by_pms: dict[str, Record]) -> dict[str, Record | None]:
    """Walks unit -> building -> property -> city through pmsId / parent."""
    building = by_pms.get(unit["parent"])
    prop = by_pms.get(building["parent"]) if building else None
    city = by_pms.get(prop["parent"]) if prop else None
    return {"unit": unit, "building": building, "property": prop, "city": city}


def map_unit(unit: Record, by_pms: dict[str, Record]) -> Record:
    layers = _layers(unit, by_pms)
    prop, building, city = layers["property"], layers["building"], layers["city"]
    address = None
    for layer in (unit, building, prop):  # a unit's own value wins over inherited ones
        a = ((layer or {}).get("profile") or {}).get("address")
        if a and a.get("fullAddress"):
            address = a["fullAddress"]
            break
    return {
        "id": unit["resourceId"],
        "name": unit["profile"]["name"],
        "address": address,
        "city": (city or {}).get("city"),
        "building": (building or {}).get("idReference"),
        "access_notes": (unit.get("operationalInfo") or {}).get("notes"),
        "raw": layers,
    }


def map_reservation(res: Record) -> tuple[Record, Record]:
    g = res["guest"]
    guest_id = f"{res['resourceId']}-guest"
    guest = {
        "id": guest_id,
        "name": g.get("fullName") or f"{g.get('firstName', '')} {g.get('lastName', '')}".strip(),
        "email": g.get("email"),
        "phone": g.get("phone"),
        "language": g.get("preferredLanguage") or "en",
        "emergency_contact": None,
        "raw": g,
    }
    reservation = {
        "id": res["resourceId"],
        "unit_id": res["unitResourceId"],
        "guest_id": guest_id,
        "check_in": date.fromisoformat(res["arrivalDate"]),
        "check_out": date.fromisoformat(res["departureDate"]),
        "status": res["lifecycleState"],
        "raw": res,
    }
    return guest, reservation


def is_ai_knowledge(item: Record) -> bool:
    """Only published entries the operator marked as safe for the agent reach the prompt."""
    return item.get("status") == "published" and item.get("aiEligible") is True


def map_knowledge(item: Record) -> Record:
    rev = item["latestRevision"]
    return {
        "id": item["resourceId"],
        "title": rev["title"],
        "tags": rev.get("tags") or [],
        "body": rev["bodyMarkdown"],
        "links": item.get("links") or [],
    }


async def _upsert(db: AsyncSession, model: Any, rows: list[Record]) -> None:
    if not rows:
        return
    stmt = insert(model).values(rows)
    updates = {c: stmt.excluded[c] for c in rows[0] if c != "id"}
    await db.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=updates))


def map_person(p: Record) -> Record:
    attrs = p.get("attributes") or {}
    contacts = {c["type"]: c["value"] for c in p.get("contacts", [])}
    return {
        "id": p["_id"],
        "kind": p["type"],
        "name": p["name"],
        "description": p.get("description") or "",
        "team_id": p.get("parent"),
        "status": p["status"],
        "city": attrs.get("city"),
        "email": (contacts.get("email") or "").strip().lower() or None,
        "phone": contacts.get("phone"),
        "raw": p,
    }


def map_job(j: Record, unit_ids: set[str]) -> Record | None:
    if j["unitResourceId"] not in unit_ids:
        return None
    return {
        "id": str(j["jobId"]),
        "unit_id": j["unitResourceId"],
        "reservation_id": j.get("reservationResourceId"),
        "name": j["name"],
        "department": j["department"],
        "status": j["status"],
        "status_name": j["statusName"],
        "scheduled_date": _day(j.get("scheduledDate")),
        "scheduled_time": j.get("scheduledTime"),
        "finished_at": _dt(j.get("finishedAt")),
        "assignees": j.get("assignees") or [],
        "notes": j.get("notes"),
        "raw": j,
    }


def map_device(d: Record) -> Record:
    return {
        "id": d["resourceId"],
        "name": d["name"],
        "provider": d["provider"],
        "external_id": d["externalId"],
        "device_kind": d["deviceKind"],
        "status": d["status"],
        "battery_level": d.get("batteryLevel"),
        "last_seen_at": _dt(d.get("lastSeenAt")),
        "raw": d,
    }


def map_access_code(c: Record) -> Record:
    return {
        "id": c["resourceId"],
        "device_id": c["smartLockResourceId"],
        "reservation_id": c.get("reservationResourceId"),
        "code": c["code"],
        "valid_from": _dt(c["validFrom"]),
        "valid_until": _dt(c["validUntil"]),
        "status": c["status"],
    }


def map_email(e: Record) -> Record:
    sender = e["from"]
    return {
        "id": e["id"],
        "received_at": _dt(e["receivedAt"]),
        "from_name": sender.get("name"),
        "from_email": sender["email"].strip().lower(),
        "subject": e["subject"],
        "body": e["body"],
        "attachments": e.get("attachments") or [],
        "read": bool(e.get("read")),
        "mailbox": e["mailbox"],
        "raw": e,
    }


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


async def import_arbio(db: AsyncSession, ds: ArbioDataset) -> dict[str, Any]:
    """Upserts by id. Rows with unknown units or devices are skipped and reported as orphans."""
    by_pms = {p["pmsId"]: p for p in ds.properties}
    units = [map_unit(u, by_pms) for u in ds.units]
    unit_ids = {u["id"] for u in units}
    guests: list[Record] = []
    reservations: list[Record] = []
    orphans: list[str] = []
    for res in ds.reservations:
        if res["unitResourceId"] not in unit_ids:
            orphans.append(res["resourceId"])
            continue
        guest, reservation = map_reservation(res)
        guests.append(guest)
        reservations.append(reservation)
    jobs: list[Record] = []
    for j in ds.jobs:
        row = map_job(j, unit_ids)
        if row is None:
            orphans.append(f"job:{j['jobId']}")
        else:
            jobs.append(row)
    devices = [map_device(d) for d in ds.devices]
    device_ids = {d["id"] for d in devices}
    codes: list[Record] = []
    for c in ds.access_codes:
        if c["smartLockResourceId"] not in device_ids:
            orphans.append(f"code:{c['resourceId']}")
        else:
            codes.append(map_access_code(c))
    people = [map_person(p) for p in ds.people]
    emails = [map_email(e) for e in ds.emails]
    await _upsert(db, Unit, units)
    await _upsert(db, Guest, guests)
    await _upsert(db, Reservation, reservations)
    await _upsert(db, Person, people)
    await _upsert(db, Job, jobs)
    await _upsert(db, SmartDevice, devices)
    await _upsert(db, AccessCode, codes)
    await _upsert(db, InboundEmail, emails)
    knowledge = [map_knowledge(k) for k in ds.knowledge if is_ai_knowledge(k)]
    await _upsert(db, KnowledgeItem, knowledge)
    # Entries that stopped qualifying (unpublished, not AI-eligible, or gone) must leave the prompt.
    await db.execute(
        delete(KnowledgeItem).where(KnowledgeItem.id.not_in([k["id"] for k in knowledge]))
    )
    return {
        "units": len(units),
        "guests": len(guests),
        "reservations": len(reservations),
        "knowledge": len(knowledge),
        "people": len(people),
        "jobs": len(jobs),
        "smart_devices": len(devices),
        "access_codes": len(codes),
        "inbound_emails": len(emails),
        "orphans": orphans,
    }
