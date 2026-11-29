"""Manager performance summary (plan 6.7). Every value is an aggregate over `tickets`
and `ticket_events`; nothing is stored separately."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.db.models import Ticket, TicketEventRow
from app.domain.enums import TicketEventKind, TicketStatus
from app.domain.manager import MetricsSummary, TriageModelStats

ev = TicketEventRow


def _num(key: str):  # JSONB field as a number; missing or null stays NULL
    return sa.cast(ev.data[key].astext, sa.Float)


def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


async def metrics_summary(db: AsyncSession) -> MetricsSummary:
    total = (await db.execute(sa.select(sa.func.count(Ticket.id)))).scalar_one()
    resolved_by_agent = (
        await db.execute(
            sa.select(sa.func.count(Ticket.id)).where(
                Ticket.status == TicketStatus.resolved_by_agent
            )
        )
    ).scalar_one()
    handoffs = (
        await db.execute(sa.select(sa.func.count(ev.id)).where(ev.kind == TicketEventKind.handoff))
    ).scalar_one()

    turns = ev.kind == TicketEventKind.agent_turn
    tokens, cost, costed, p50 = (
        await db.execute(
            sa.select(
                sa.func.coalesce(sa.func.sum(_num("input_tokens") + _num("output_tokens")), 0),
                sa.func.sum(_num("cost_usd")),
                sa.func.count(_num("cost_usd")),
                sa.func.percentile_cont(0.5).within_group(_num("latency_ms")),
            ).where(turns)
        )
    ).one()

    triage_rows = (
        await db.execute(
            sa.select(
                ev.data["model"].astext.label("model"),
                sa.func.count(ev.id).label("calls"),
                sa.func.avg(_num("latency_ms")).label("avg_latency"),
                sa.func.count(ev.id).filter(ev.data["error"].astext.isnot(None)).label("fallbacks"),
            )
            .where(turns)
            .group_by("model")
            .order_by("model")
        )
    ).all()

    return MetricsSummary(
        tickets_total=total,
        resolved_by_agent_pct=_pct(resolved_by_agent, total),
        handoffs=handoffs,
        avg_tokens_per_ticket=round(float(tokens) / total, 1) if total else 0.0,
        avg_cost_per_ticket_usd=(
            round(float(str(cost)) / total, 6) if costed and total and cost is not None else None
        ),
        agent_turn_p50_latency_ms=float(p50) if p50 is not None else None,
        triage=[
            TriageModelStats(
                model=r.model or "unknown",
                calls=r.calls,
                avg_latency_ms=round(float(r.avg_latency), 1)
                if r.avg_latency is not None
                else None,
                fallback_count=r.fallbacks,
            )
            for r in triage_rows
        ],
    )
