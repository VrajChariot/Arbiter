"""drop suggestions: the copilot replaces drafted reply options

Revision ID: 0018_drop_suggestions
Revises: 0017_call_message_bounds
Create Date: 2026-12-02 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0018_drop_suggestions"
down_revision: str | Sequence[str] | None = "0017_call_message_bounds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("DELETE FROM ticket_events WHERE kind = 'suggestion'")
    op.drop_table("suggestions")


def downgrade() -> None:
    """Downgrade schema. The table comes back empty; the deleted events are not restored."""
    op.create_table(
        "suggestions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "outcome",
            sa.Enum("accepted", "edited", "ignored", native_enum=False, length=32),
            nullable=True,
        ),
        sa.Column("chosen_text", sa.Text(), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
