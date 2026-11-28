"""case_engine_and_guest_links

Revision ID: 0004_case_engine
Revises: 0003_conversations
Create Date: 2026-11-29 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0004_case_engine'
down_revision: Union[str, Sequence[str], None] = '0003_conversations'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('auth_sessions', sa.Column('link_id', sa.Uuid(), nullable=True))
    op.create_foreign_key(op.f('fk_auth_sessions_link_id_guest_access_links'), 'auth_sessions', 'guest_access_links', ['link_id'], ['id'], ondelete='CASCADE')
    op.add_column('conversations', sa.Column('attention_reason', sa.Text(), nullable=True))
    op.add_column('ticket_events', sa.Column('seq', sa.BigInteger(), sa.Identity(), nullable=False))
    op.create_unique_constraint(op.f('uq_ticket_events_seq'), 'ticket_events', ['seq'])
    op.create_index(op.f('ix_ticket_events_ticket_id'), 'ticket_events', ['ticket_id'], unique=False)
    op.create_index(op.f('ix_ticket_reservations_reservation_id'), 'ticket_reservations', ['reservation_id'], unique=False)
    op.create_index(op.f('ix_ticket_units_unit_id'), 'ticket_units', ['unit_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_ticket_units_unit_id'), table_name='ticket_units')
    op.drop_index(op.f('ix_ticket_reservations_reservation_id'), table_name='ticket_reservations')
    op.drop_index(op.f('ix_ticket_events_ticket_id'), table_name='ticket_events')
    op.drop_constraint(op.f('uq_ticket_events_seq'), 'ticket_events', type_='unique')
    op.drop_column('ticket_events', 'seq')
    op.drop_column('conversations', 'attention_reason')
    op.drop_constraint(op.f('fk_auth_sessions_link_id_guest_access_links'), 'auth_sessions', type_='foreignkey')
    op.drop_column('auth_sessions', 'link_id')
