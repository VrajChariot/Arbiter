"""Golden eval runner.

    cd BE && uv run python -m evals.run --mode agent --classifier decision
    cd BE && uv run python -m evals.run --mode triage --classifier flash

`agent` runs the real `handle_guest_message` path (fast-tier agent on real Gemini) for every
golden line. Each line gets its own copy of its reservation, so cases never share a conversation
or open cases. The run uses a throwaway database seeded from `data/arbio`, dropped at the end.
The agent turn does not call the classifier, so `--classifier` has no effect in agent mode.

`triage` runs the `Classifier` port (Decision 1 or Flash, called directly, no fallback) on each
message and scores the category against `expected.triage`.

Every run writes `evals/results/<mode>-<classifier>-<timestamp>.json` and exits 1 when the pass rate
is below the threshold (0.8).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.adapters.arbio_import import import_arbio, load_arbio
from app.adapters.db import chat_repo
from app.adapters.db.models import Base, Conversation, Reservation, Ticket
from app.adapters.gemini.decision import GeminiDecisionClassifier
from app.adapters.gemini.flash_classifier import FlashClassifier
from app.adapters.gemini.llm import GeminiLLM
from app.adapters.playbook.yaml_provider import YamlPlaybookProvider
from app.adapters.tavily.lookup import TavilyWebLookup
from app.agent.follow_up import FOLLOW_UP_KIND
from app.config import get_settings
from app.domain.enums import MessageRole, TicketStatus
from app.domain.playbook import Playbook
from app.ports.classifier import ChoiceQ, Classifier
from app.use_cases.handle_guest_message import handle_guest_message
from app.use_cases.ingest_event import TRIAGE_OPTIONS
from evals.scoring import (
    AGENT_FIELDS,
    PASS_THRESHOLD,
    case_passed,
    field_matches,
    outcome_from,
    summarize_agent,
    summarize_triage,
    triage_correct,
    validate_golden_line,
)

EVALS_DIR = Path(__file__).resolve().parent
BE_ROOT = EVALS_DIR.parent
GOLDEN_PATH = EVALS_DIR / "golden.jsonl"
FIXTURE_PATH = EVALS_DIR / "fixture_context.json"
RESULTS_DIR = EVALS_DIR / "results"
SENDER_ROLE = {
    "guest": MessageRole.guest,
    "agent": MessageRole.agent,
    "staff": MessageRole.human,
}
TRIAGE_QUESTION = ChoiceQ(
    instructions="Which option best describes this guest message?", options=TRIAGE_OPTIONS
)


def resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else BE_ROOT / p


def load_golden(path: Path = GOLDEN_PATH) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def check_golden(cases: list[dict[str, Any]], playbook: Playbook) -> list[str]:
    ids = frozenset(ct.id for ct in playbook.case_types)
    problems = [f"{c.get('id')}: {p}" for c in cases for p in validate_golden_line(c, ids)]
    seen: set[str] = set()
    for c in cases:
        if c.get("id") in seen:
            problems.append(f"{c.get('id')}: duplicate id")
        seen.add(c.get("id"))
    return problems


async def create_database(url: Any, name: str) -> None:
    admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


async def drop_database(url: Any, name: str) -> None:
    admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()


async def seed(engine: Any, data_dir: Path) -> dict[str, Any]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    dataset = load_arbio(data_dir)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        report = await import_arbio(db, dataset)
        await db.commit()
    return report


async def clone_reservation(db: AsyncSession, source_id: str, new_id: str) -> None:
    src = await db.get(Reservation, source_id)
    if src is None:
        raise LookupError(f"reservation {source_id} is not in the seeded data")
    db.add(
        Reservation(
            id=new_id,
            unit_id=src.unit_id,
            guest_id=src.guest_id,
            check_in=src.check_in,
            check_out=src.check_out,
            status=src.status,
            raw=src.raw,
        )
    )
    await db.flush()


async def observe(db: AsyncSession, reservation_id: str, ticket_ids: list[Any], reply: Any) -> dict:
    """What the turn did, read back from the database and the reply's meta."""
    conv = await db.scalar(
        sa.select(Conversation).where(Conversation.reservation_id == reservation_id)
    )
    tickets: list[Ticket] = []
    if ticket_ids:
        query = sa.select(Ticket).where(Ticket.id.in_(ticket_ids)).order_by(Ticket.number)
        tickets = list((await db.scalars(query)).all())
    meta = dict(reply.llm_meta or {}) if reply is not None else {}
    needs_staff = (conv is not None and conv.attention_reason is not None) or any(
        t.status != TicketStatus.resolved_by_agent for t in tickets
    )
    primary = tickets[0] if tickets else None
    actual = {
        "case_type": primary.case_type if primary else None,
        "team": primary.team if primary else None,
        "priority": str(primary.priority) if primary else None,
        "outcome": outcome_from(
            emergency=meta.get("kind") == "emergency",
            needs_staff=needs_staff,
            follow_up=meta.get("kind") == FOLLOW_UP_KIND and not tickets,
        ),
    }
    return {
        "actual": actual,
        "reply": reply.text if reply is not None else None,
        "reply_kind": meta.get("kind"),
        "cost_usd": meta.get("cost_usd"),
        "tickets": [t.number for t in tickets],
        "ticket_statuses": [str(t.status) for t in tickets],
        "attention_reason": conv.attention_reason if conv is not None else None,
    }


async def run_agent_case(
    sf: async_sessionmaker[AsyncSession],
    case: dict[str, Any],
    *,
    reservation_id: str,
    llm: GeminiLLM,
    playbook: Playbook,
    web_lookup: TavilyWebLookup | None,
    now: datetime,
) -> dict[str, Any]:
    clone_id = f"rsv-eval-{case['id']}"
    async with sf() as db:
        await clone_reservation(db, reservation_id, clone_id)
        conv = await chat_repo.create_conversation(db, clone_id, case["lang"], now)
        history = case["history"]
        for i, item in enumerate(history):
            await chat_repo.add_message(
                db,
                conversation_id=conv.id,
                role=SENDER_ROLE[item["sender"]],
                text=item["text"],
                at=now - timedelta(minutes=len(history) - i),
                llm_meta={"kind": item["kind"]} if "kind" in item else None,
            )
        await db.commit()

    error: str | None = None
    observed: dict[str, Any] = {"actual": {}, "reply": None, "reply_kind": None, "cost_usd": None}
    started = time.perf_counter()
    async with sf() as db:
        try:
            turn = await handle_guest_message(
                db,
                llm=llm,
                playbook=playbook,
                reservation_id=clone_id,
                text=case["message"],
                now=now,
                draft_conversation_id=conv.id,
                web_lookup=web_lookup,
                notifier=None,
            )
            observed = await observe(db, clone_id, list(turn.ticket_ids), turn.reply)
        except Exception as exc:  # noqa: BLE001 - one failing case must not stop the run
            error = f"{type(exc).__name__}: {exc}"[:300]
    latency_ms = round((time.perf_counter() - started) * 1000, 1)

    expected = case["expected"]
    if error is None:
        matches = field_matches(expected, observed["actual"])
    else:
        matches = {f: False for f in AGENT_FIELDS}
    return {
        "id": case["id"],
        "lang": case["lang"],
        "message": case["message"],
        "expected": expected,
        "actual": observed["actual"],
        "matches": matches,
        "passed": error is None and case_passed(matches),
        "latency_ms": latency_ms,
        "cost_usd": observed["cost_usd"],
        "reply_kind": observed["reply_kind"],
        "tickets": observed["tickets"] if error is None else [],
        "ticket_statuses": observed.get("ticket_statuses", []),
        "attention_reason": observed.get("attention_reason"),
        "reply": observed["reply"],
        "error": error,
    }


async def run_triage_case(classifier: Classifier, case: dict[str, Any]) -> dict[str, Any]:
    expected = case["expected"]["triage"]
    predicted: str | None = None
    model: str | None = None
    cost: float | None = None
    fallback = False
    error: str | None = None
    started = time.perf_counter()
    try:
        cls = await classifier.classify(case["message"], {"category": TRIAGE_QUESTION})
        predicted = str(cls.answers["category"].value)
        model, cost, fallback = cls.model, cls.cost_usd, cls.fallback
    except Exception as exc:  # noqa: BLE001 - a failed call is a wrong answer, not a crash
        error = f"{type(exc).__name__}: {exc}"[:300]
    return {
        "id": case["id"],
        "lang": case["lang"],
        "message": case["message"],
        "expected": expected,
        "predicted": predicted,
        "correct": triage_correct(expected, predicted),
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "cost_usd": cost,
        "model": model,
        "fallback": fallback,
        "error": error,
    }


def describe_agent(row: dict[str, Any]) -> str:
    if row["error"]:
        return f"ERROR {row['error']}"
    misses = [
        f"{f}: want {row['expected'][f]}, got {row['actual'].get(f)}"
        for f in AGENT_FIELDS
        if not row["matches"][f]
    ]
    return "ok" if not misses else "; ".join(misses)


def print_row(row: dict[str, Any], detail: str) -> None:
    status = "PASS" if (row.get("passed") or row.get("correct")) else "FAIL"
    cost = "n/a" if row["cost_usd"] is None else f"${row['cost_usd']:.6f}"
    print(f"[{status}] {row['id']:<26} {row['latency_ms'] / 1000:6.2f}s  {cost:>12}  {detail}")


async def run_agent_mode(
    cases: list[dict[str, Any]],
    *,
    settings: Any,
    llm: GeminiLLM,
    playbook: Playbook,
    now: datetime,
    fixture: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    url = make_url(settings.database_url)
    name = f"arbiter_eval_{datetime.now(UTC):%Y%m%d%H%M%S}_{uuid.uuid4().hex[:6]}"
    await create_database(url, name)
    engine = create_async_engine(url.set(database=name), connect_args={"prepare_threshold": None})
    rows: list[dict[str, Any]] = []
    try:
        seed_report = await seed(engine, resolve(settings.arbio_data_dir))
        sf = async_sessionmaker(engine, expire_on_commit=False)
        web = TavilyWebLookup(api_key=settings.tavily_api_key) if settings.tavily_api_key else None
        for case in cases:
            row = await run_agent_case(
                sf,
                case,
                reservation_id=case.get("reservation_id") or fixture["default_reservation_id"],
                llm=llm,
                playbook=playbook,
                web_lookup=web,
                now=now,
            )
            print_row(row, describe_agent(row))
            rows.append(row)
    finally:
        await engine.dispose()
        await drop_database(url, name)
    return rows, summarize_agent(rows), seed_report


async def run_triage_mode(
    cases: list[dict[str, Any]], *, classifier: Classifier
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for case in cases:
        row = await run_triage_case(classifier, case)
        detail = (
            f"ERROR {row['error']}"
            if row["error"]
            else f"want {row['expected']}, got {row['predicted']}"
        )
        print_row(row, detail)
        rows.append(row)
    return rows, summarize_triage(rows)


def build_classifier(name: str, settings: Any, llm: GeminiLLM) -> Classifier:
    if name == "decision":
        return GeminiDecisionClassifier(
            api_key=settings.gemini_api_key, model=settings.decision_model
        )
    return FlashClassifier(llm)


def print_summary(mode: str, summary: dict[str, Any]) -> None:
    cost = summary["total_cost_usd"]
    cost_txt = "n/a" if cost is None else f"${cost:.6f} total, ${summary['mean_cost_usd']:.6f} mean"
    latency = summary["mean_latency_ms"]
    latency_txt = "n/a" if latency is None else f"{latency:.0f} ms"
    if mode == "agent":
        head = (
            f"{summary['passed']}/{summary['cases']} passed, pass rate {summary['pass_rate']:.3f}"
        )
        fields = ", ".join(f"{f} {v:.2f}" for f, v in summary["field_accuracy"].items())
    else:
        head = (
            f"{summary['correct']}/{summary['cases']} correct, accuracy {summary['accuracy']:.3f}"
        )
        fields = ""
    print(f"\n{mode}: {head} (threshold {PASS_THRESHOLD})")
    print(f"mean latency {latency_txt}, cost {cost_txt}, errors {summary['errors']}")
    if fields:
        print(f"field accuracy: {fields}")


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is not set (BE/.env)")
        return 2
    playbook = YamlPlaybookProvider(resolve(settings.playbook_path)).get()
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    now = datetime.fromisoformat(fixture["now"])
    cases = load_golden()
    if args.only:
        cases = [c for c in cases if args.only in c["id"]]
    problems = check_golden(load_golden(), playbook)
    if problems:
        print("golden.jsonl is malformed:\n  " + "\n  ".join(problems))
        return 2
    if not cases:
        print(f"no golden case matches --only {args.only!r}")
        return 2

    llm = GeminiLLM(
        api_key=settings.gemini_api_key,
        models={
            "lite": settings.gemini_lite_model,
            "fast": settings.gemini_fast_model,
            "strong": settings.gemini_strong_model,
        },
    )
    started_at = datetime.now(UTC)
    extra: dict[str, Any] = {}
    if args.mode == "agent":
        rows, summary, seed_report = await run_agent_mode(
            cases, settings=settings, llm=llm, playbook=playbook, now=now, fixture=fixture
        )
        extra["seed_report"] = seed_report
    else:
        classifier = build_classifier(args.classifier, settings, llm)
        rows, summary = await run_triage_mode(cases, classifier=classifier)
    print_summary(args.mode, summary)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"{args.mode}-{args.classifier}-{started_at:%Y%m%dT%H%M%SZ}.json"
    payload = {
        "mode": args.mode,
        "classifier": args.classifier,
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "now": fixture["now"],
        "threshold": PASS_THRESHOLD,
        "summary": summary,
        "cases": rows,
        **extra,
    }
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"wrote {out.relative_to(BE_ROOT)}")
    return 0 if summary["meets_threshold"] else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__)
    parser.add_argument("--mode", choices=["agent", "triage"], required=True)
    parser.add_argument("--classifier", choices=["decision", "flash"], default="decision")
    parser.add_argument("--only", default=None, help="run only golden ids containing this text")
    raise SystemExit(asyncio.run(main_async(parser.parse_args())))


if __name__ == "__main__":
    main()
