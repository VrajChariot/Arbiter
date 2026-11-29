"""call summary: stored outcome, follow-ups and summary time on each call

Revision ID: 0016_call_summary
Revises: 0015_calls
Create Date: 2026-12-01 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0016_call_summary"
down_revision: str | Sequence[str] | None = "0015_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("calls", sa.Column("summary", sa.Text(), nullable=True))
    op.add_column("calls", sa.Column("outcome", sa.Text(), nullable=True))
    op.add_column(
        "calls",
        sa.Column(
            "follow_ups",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "calls",
        sa.Column("summary_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("calls", "summary_at")
    op.drop_column("calls", "follow_ups")
    op.drop_column("calls", "outcome")
    op.drop_column("calls", "summary")
