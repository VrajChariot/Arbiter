"""conversations.ring_pending: a ring decided before the call row exists

Revision ID: 0019_conversation_ring_pending
Revises: 0018_drop_suggestions
Create Date: 2026-12-02 13:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019_conversation_ring_pending"
down_revision: str | Sequence[str] | None = "0018_drop_suggestions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "conversations",
        sa.Column("ring_pending", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("conversations", "ring_pending")
