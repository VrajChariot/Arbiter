"""guest owner index

Revision ID: 0011_guest_owner
Revises: 0010_message_seq
Create Date: 2026-11-28 21:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011_guest_owner"
down_revision: str | Sequence[str] | None = "0010_message_seq"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        "ix_tickets_guest_owner_user_id", "tickets", ["guest_owner_user_id"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_tickets_guest_owner_user_id", table_name="tickets")
