"""call message bounds: the message seq range a call covers, for its transcript

Revision ID: 0017_call_message_bounds
Revises: 0016_call_summary
Create Date: 2026-12-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017_call_message_bounds"
down_revision: str | Sequence[str] | None = "0016_call_summary"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("calls", sa.Column("first_seq", sa.BigInteger(), nullable=True))
    op.add_column("calls", sa.Column("last_seq", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("calls", "last_seq")
    op.drop_column("calls", "first_seq")
