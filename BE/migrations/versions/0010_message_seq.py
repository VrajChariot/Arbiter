"""message order column

Revision ID: 0010_message_seq
Revises: 0009_outbound
Create Date: 2026-11-28 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010_message_seq"
down_revision: str | Sequence[str] | None = "0009_outbound"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("messages", sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False))
    op.create_unique_constraint(op.f("uq_messages_seq"), "messages", ["seq"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("uq_messages_seq"), "messages", type_="unique")
    op.drop_column("messages", "seq")
