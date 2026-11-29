"""agent context on tickets

Revision ID: 0013_agent_context
Revises: 0012_ticket_threads
Create Date: 2026-11-28 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013_agent_context"
down_revision: str | Sequence[str] | None = "0012_ticket_threads"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("tickets", sa.Column("agent_notes", sa.Text(), nullable=True))
    op.add_column("tickets", sa.Column("context_edited_by", sa.Uuid(), nullable=True))
    op.add_column(
        "tickets",
        sa.Column("context_edited_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_tickets_context_edited_by_users"),
        "tickets",
        "users",
        ["context_edited_by"],
        ["id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("fk_tickets_context_edited_by_users"), "tickets", type_="foreignkey")
    op.drop_column("tickets", "context_edited_at")
    op.drop_column("tickets", "context_edited_by")
    op.drop_column("tickets", "agent_notes")
