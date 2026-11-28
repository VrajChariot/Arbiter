"""handoff_and_notifications

Revision ID: 0005_handoff_and_notifications
Revises: 0004_case_engine
Create Date: 2026-11-28 16:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0005_handoff_and_notifications'
down_revision: Union[str, Sequence[str], None] = '0004_case_engine'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('conversations', sa.Column('owner_user_id', sa.Uuid(), nullable=True))
    op.add_column('conversations', sa.Column('handoff_card', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('conversations', sa.Column('agent_confidence', sa.Float(), nullable=True))
    op.add_column('conversations', sa.Column('guest_frustration', sa.Float(), nullable=True))
    op.create_foreign_key(op.f('fk_conversations_owner_user_id_users'), 'conversations', 'users', ['owner_user_id'], ['id'])
    op.create_table(
        'notifications',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('ticket_id', sa.Uuid(), nullable=True),
        sa.Column('conversation_id', sa.Uuid(), nullable=True),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('link', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], name=op.f('fk_notifications_conversation_id_conversations')),
        sa.ForeignKeyConstraint(['ticket_id'], ['tickets.id'], name=op.f('fk_notifications_ticket_id_tickets')),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_notifications_user_id_users')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_notifications')),
    )
    op.create_index(op.f('ix_notifications_user_id'), 'notifications', ['user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_notifications_user_id'), table_name='notifications')
    op.drop_table('notifications')
    op.drop_constraint(op.f('fk_conversations_owner_user_id_users'), 'conversations', type_='foreignkey')
    op.drop_column('conversations', 'guest_frustration')
    op.drop_column('conversations', 'agent_confidence')
    op.drop_column('conversations', 'handoff_card')
    op.drop_column('conversations', 'owner_user_id')
