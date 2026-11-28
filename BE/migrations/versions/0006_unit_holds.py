"""unit_holds

Revision ID: 0006_unit_holds
Revises: 0005_handoff_and_notifications
Create Date: 2026-11-28 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_unit_holds"
down_revision: str | Sequence[str] | None = "0005_handoff_and_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "unit_holds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Text(), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column(
            "kind",
            sa.Enum(
                "defect",
                "pests",
                "safety",
                "closure",
                name="holdkind",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "release_proposed",
                "released",
                name="holdstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "placed_by",
            sa.Enum("agent", "human", "system", name="holdplacer", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("release_proposed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["unit_id"], ["units.id"], name=op.f("fk_unit_holds_unit_id_units")
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"], ["tickets.id"], name=op.f("fk_unit_holds_ticket_id_tickets")
        ),
        sa.ForeignKeyConstraint(
            ["task_id"], ["tasks.id"], name=op.f("fk_unit_holds_task_id_tasks")
        ),
        sa.ForeignKeyConstraint(
            ["released_by_user_id"],
            ["users.id"],
            name=op.f("fk_unit_holds_released_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_unit_holds")),
    )
    op.create_index(op.f("ix_unit_holds_unit_id"), "unit_holds", ["unit_id"], unique=False)
    op.create_index(op.f("ix_unit_holds_ticket_id"), "unit_holds", ["ticket_id"], unique=False)
    op.create_index(op.f("ix_unit_holds_status"), "unit_holds", ["status"], unique=False)
    op.create_index(
        "uq_unit_holds_open_per_ticket",
        "unit_holds",
        ["unit_id", "ticket_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'released'"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_unit_holds_open_per_ticket", table_name="unit_holds")
    op.drop_index(op.f("ix_unit_holds_status"), table_name="unit_holds")
    op.drop_index(op.f("ix_unit_holds_ticket_id"), table_name="unit_holds")
    op.drop_index(op.f("ix_unit_holds_unit_id"), table_name="unit_holds")
    op.drop_table("unit_holds")
