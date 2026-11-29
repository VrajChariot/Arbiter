"""Run as `uv run python -m app.cli <command>`."""

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.arbio_people import SeedUser, staff_from_people
from app.adapters.clock import SimulatedClock
from app.adapters.db.models import Guest, Reservation, Ticket, Unit, User
from app.adapters.gemini.decision import GeminiDecisionClassifier
from app.adapters.gemini.flash_classifier import FallbackClassifier, FlashClassifier
from app.adapters.gemini.llm import GeminiLLM
from app.adapters.mail.notifier import MailpitNotifier
from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.auth import sessions
from app.auth.passwords import hash_password
from app.config import get_settings
from app.db import SessionLocal, engine
from app.domain.auth import Role
from app.domain.enums import CLOSED_STATUSES
from app.realtime.hub import Hub
from app.use_cases.guest_links import ReservationCancelled, issue_guest_link
from app.use_cases.guest_owner import assign_guest_owners
from app.use_cases.replay import (
    BERLIN,
    Replayer,
    UnknownSituation,
    load_situation,
    parse_include,
    snapshot_at,
)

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
        # A phone from the data pack is authoritative; otherwise keep the one set by `set-phone`.
        set_["phone"] = func.coalesce(stmt.excluded.phone, User.phone)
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


async def assign_guest_owners_cmd() -> int:
    """Backfill: gives every open ticket without a guest contact to the least-loaded specialist."""
    async with SessionLocal() as db:
        ids = list(
            (
                await db.execute(
                    select(Ticket.id).where(
                        Ticket.guest_owner_user_id.is_(None),
                        Ticket.status.not_in(CLOSED_STATUSES),
                    )
                )
            ).scalars()
        )
        await assign_guest_owners(db, ids, now=datetime.now(BERLIN))
        await db.commit()
    print(f"checked {len(ids)} open tickets without a guest contact")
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


PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


async def set_phone_cmd(email: str, phone: str) -> int:
    """Sets the 2FA phone (E.164). Never invents numbers: the operator supplies it."""
    phone = phone.strip().replace(" ", "")
    if not PHONE_RE.match(phone):
        print("phone must be E.164, e.g. +4915112345678", file=sys.stderr)
        return 1
    async with SessionLocal() as db:
        result = await db.execute(
            update(User).where(User.email == email.strip().lower()).values(phone=phone)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            print(f"no staff user {email}", file=sys.stderr)
            return 1
        await db.commit()
    print(f"phone set for {email.strip().lower()}")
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


async def _ask(prompt: str) -> str:
    """Reads one line from the terminal without blocking the event loop."""
    return (await asyncio.to_thread(input, prompt)).strip()


async def replay_cmd(sid: str, *, step: bool, until: str | None, include: str | None) -> int:
    """Replays one data-pack situation against the real model (plan B6)."""
    settings = get_settings()
    data_dir = _data_dir()
    if not settings.gemini_api_key:
        print(
            "GEMINI_API_KEY is empty: set it in BE/.env (the replay runs the real model).",
            file=sys.stderr,
        )
        return 2
    try:
        situation = load_situation(sid, data_dir)
    except UnknownSituation as exc:
        print(exc, file=sys.stderr)
        return 2
    until_at = None
    if until:
        until_at = datetime.fromisoformat(until)
        if until_at.tzinfo is None:
            until_at = until_at.replace(tzinfo=BERLIN)
    path = Path(settings.playbook_path)
    playbook = YamlPlaybookProvider(path if path.is_absolute() else BE_ROOT / path).get()
    hub = Hub()
    llm = GeminiLLM(
        api_key=settings.gemini_api_key,
        models={
            "lite": settings.gemini_lite_model,
            "fast": settings.gemini_fast_model,
            "strong": settings.gemini_strong_model,
        },
    )
    classifier = FallbackClassifier(
        GeminiDecisionClassifier(api_key=settings.gemini_api_key, model=settings.decision_model),
        FlashClassifier(llm),
    )
    notifier = MailpitNotifier(
        hub=hub,
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        mail_from=settings.mail_from,
    )
    replayer = Replayer(
        sessions=SessionLocal,
        clock=SimulatedClock(snapshot_at(data_dir)),
        situation=situation,
        playbook=playbook,
        llm=llm,
        classifier=classifier,
        notifier=notifier,
        hub=hub,
    )
    bootstrapped = await replayer.bootstrap(data_dir)
    if bootstrapped is None:
        print("bootstrap: already done")
    else:
        print(f"bootstrap: {bootstrapped} history messages before the snapshot")
    allowed = set(parse_include(include))
    while True:
        event = replayer.next_event(True)
        if event is None:
            break
        if until_at and event.at > until_at:
            break
        if event.conditional and event.hhmm not in allowed:
            answer = ""
            if step:
                answer = await _ask(f"fire conditional {event.hhmm} ({event.by})? [y/N] ")
            if answer.lower() != "y":
                replayer.skip(event)
                print(f"{event.hhmm} skipped (conditional)")
                continue
            allowed.add(event.hhmm)
        elif (
            step
            and (await _ask(f"fire {event.hhmm} {event.kind} ({event.by})? [Enter/q] ")).lower()
            == "q"
        ):
            break
        for line in (await replayer.fire(event)).lines:
            print(line)
    if until_at:
        for line in (await replayer.finish(until_at)).lines:
            print(line)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed-staff")
    sub.add_parser("assign-guest-owners", help="give open tickets a guest-comms specialist")
    sub.add_parser("import-arbio")
    phone_cmd = sub.add_parser("set-phone", help="set a staff member's phone for 2FA (E.164)")
    phone_cmd.add_argument("email")
    phone_cmd.add_argument("phone", help="E.164, e.g. +4915112345678")
    sub.add_parser("smoke")
    links = sub.add_parser("issue-guest-links")
    links.add_argument("--limit", type=int, default=10)
    links.add_argument(
        "--reservation", action="append", default=[], help="reservation id (repeatable)"
    )
    replay = sub.add_parser("replay", help="replay a data-pack situation through the real intake")
    replay.add_argument("situation", help="situation id, e.g. S01")
    replay.add_argument("--step", action="store_true", help="confirm each event")
    replay.add_argument("--until", help="final tick time, e.g. 2026-11-28T17:10 (Berlin if naive)")
    replay.add_argument(
        "--include-conditional",
        help="comma-separated HH:MM of conditional events to fire (Berlin time)",
    )
    args = parser.parse_args()

    async def run() -> int:
        try:
            if args.cmd == "seed-staff":
                return await seed_staff()
            if args.cmd == "assign-guest-owners":
                return await assign_guest_owners_cmd()
            if args.cmd == "smoke":
                from app.smoke import run_smoke

                path = Path(get_settings().playbook_path)
                return await run_smoke(path if path.is_absolute() else BE_ROOT / path)
            if args.cmd == "import-arbio":
                return await import_arbio_cmd()
            if args.cmd == "set-phone":
                return await set_phone_cmd(args.email, args.phone)
            if args.cmd == "replay":
                return await replay_cmd(
                    args.situation,
                    step=args.step,
                    until=args.until,
                    include=args.include_conditional,
                )
            return await issue_guest_links_cmd(args.limit, args.reservation)
        finally:
            await engine.dispose()

    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
