"""Run as `uv run python -m app.cli <command>`."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import SeedUser, staff_from_people
from app.adapters.db.models import Guest, Reservation, Unit, User
from app.auth import sessions
from app.auth.passwords import hash_password
from app.config import get_settings
from app.db import SessionLocal, engine
from app.domain.auth import Role
from app.use_cases.guest_links import ReservationCancelled, issue_guest_link

BE_ROOT = Path(__file__).resolve().parent.parent


def _data_dir() -> Path:
    path = Path(get_settings().arbio_data_dir)
    return path if path.is_absolute() else BE_ROOT / path


async def apply_staff(db: AsyncSession, users: list[SeedUser], password_hash: str) -> list[str]:
    """Upserts staff. Existing password hashes are kept (coalesce); field users never get one.
    Sessions end for users who became field staff or left the directory (login disabled).
    Returns the emails that were removed."""
    existing = {u.email: u for u in (await db.execute(select(User))).scalars()}
    for u in users:
        prior = existing.get(u.email)
        values = {
            "email": u.email,
            "name": u.name,
            "role": u.role,
            "team": u.team,
            "phone": u.phone,
            "password_hash": None if u.role is Role.field else password_hash,
        }
        stmt = insert(User).values(**values)
        set_: dict[str, Any] = {
            k: v for k, v in values.items() if k not in ("email", "password_hash")
        }
        set_["password_hash"] = (
            None
            if u.role is Role.field
            else func.coalesce(User.password_hash, stmt.excluded.password_hash)
        )
        await db.execute(stmt.on_conflict_do_update(index_elements=["email"], set_=set_))
        if prior is not None and u.role is Role.field and prior.role is not Role.field:
            await sessions.revoke_for_user(db, prior.id)
    seeded = {u.email for u in users}
    removed = sorted(email for email in existing if email not in seeded)
    for email in removed:
        await sessions.revoke_for_user(db, existing[email].id)
        await db.execute(
            update(User).where(User.id == existing[email].id).values(password_hash=None)
        )
    return removed


async def seed_staff() -> int:
    settings = get_settings()
    if not settings.seed_staff_password:
        print("SEED_STAFF_PASSWORD is required", file=sys.stderr)
        return 1
    users = staff_from_people(load_arbio(_data_dir()).people)
    async with SessionLocal() as db:
        removed = await apply_staff(db, users, hash_password(settings.seed_staff_password))
        await db.commit()
    for email in removed:
        print(f"removed {email}: sessions revoked, login disabled")
    for u in users:
        print(f"{u.role.value:10} {u.team or '-':20} {u.email}  {u.name}")
    return 0


async def import_arbio_cmd() -> int:
    data_dir = _data_dir()
    ds = load_arbio(data_dir)
    async with SessionLocal() as db:
        result = await import_arbio(db, ds)
        await db.commit()
    # Example cases are copied verbatim for the golden eval (plan 4.6).
    cases = BE_ROOT / "evals" / "arbio_cases.jsonl"
    cases.parent.mkdir(parents=True, exist_ok=True)
    cases.write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in ds.situations), encoding="utf-8"
    )
    print(
        f"units={result['units']} guests={result['guests']} "
        f"reservations={result['reservations']} knowledge={result['knowledge']} "
        f"people={result['people']} jobs={result['jobs']} "
        f"smart_devices={result['smart_devices']} access_codes={result['access_codes']} "
        f"inbound_emails={result['inbound_emails']} "
        f"orphans={result['orphans']}"
    )
    return 0


async def issue_guest_links_cmd(limit: int, reservations: list[str]) -> int:
    async with SessionLocal() as db:
        query = (
            select(Reservation, Guest, Unit)
            .join(Guest, Guest.id == Reservation.guest_id)
            .join(Unit, Unit.id == Reservation.unit_id)
            .order_by(Reservation.check_in)
        )
        if reservations:
            query = query.where(Reservation.id.in_(reservations))
        else:
            query = query.where(
                Reservation.status.in_(("during_stay", "pre_checkin", "confirmed"))
            ).limit(limit)
        rows = (await db.execute(query)).all()
        missing = set(reservations) - {r.id for r, _, _ in rows}
        if missing:
            print(f"unknown reservation(s): {sorted(missing)}", file=sys.stderr)
            return 1
        for reservation, guest, unit in rows:
            try:
                url = await issue_guest_link(db, reservation.id, None)
            except ReservationCancelled:
                print(f"{reservation.id} is cancelled: no link issued", file=sys.stderr)
                return 1
            print(f"{reservation.id}  {guest.name}  {unit.name}  {url}")
        await db.commit()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed-staff")
    sub.add_parser("import-arbio")
    sub.add_parser("smoke")
    links = sub.add_parser("issue-guest-links")
    links.add_argument("--limit", type=int, default=10)
    links.add_argument(
        "--reservation", action="append", default=[], help="reservation id (repeatable)"
    )
    args = parser.parse_args()

    async def run() -> int:
        try:
            if args.cmd == "seed-staff":
                return await seed_staff()
            if args.cmd == "smoke":
                from app.smoke import run_smoke

                path = Path(get_settings().playbook_path)
                return await run_smoke(path if path.is_absolute() else BE_ROOT / path)
            if args.cmd == "import-arbio":
                return await import_arbio_cmd()
            return await issue_guest_links_cmd(args.limit, args.reservation)
        finally:
            await engine.dispose()

    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
