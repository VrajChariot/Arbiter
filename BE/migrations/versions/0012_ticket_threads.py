"""ticket threads

Revision ID: 0012_ticket_threads
Revises: 0011_guest_owner
Create Date: 2026-11-29 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012_ticket_threads"
down_revision: str | Sequence[str] | None = "0011_guest_owner"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(op.f("uq_conversations_reservation_id"), "conversations", type_="unique")
    op.create_index(
        op.f("ix_conversations_reservation_id"), "conversations", ["reservation_id"], unique=False
    )
    op.add_column("tickets", sa.Column("guest_title", sa.Text(), nullable=True))
    # A thread shared by several tickets stays on the lowest-numbered one; the rest lose the link.
    op.execute(
        """
        UPDATE tickets SET conversation_id = NULL
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (PARTITION BY conversation_id ORDER BY number) AS rn
                FROM tickets
                WHERE conversation_id IS NOT NULL
            ) ranked
            WHERE rn > 1
        )
        """
    )
    op.create_index(
        "uq_tickets_conversation_id",
        "tickets",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("conversation_id IS NOT NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_tickets_conversation_id", table_name="tickets")
    op.drop_column("tickets", "guest_title")
    op.drop_index(op.f("ix_conversations_reservation_id"), table_name="conversations")
    op.create_unique_constraint(
        op.f("uq_conversations_reservation_id"), "conversations", ["reservation_id"]
    )
