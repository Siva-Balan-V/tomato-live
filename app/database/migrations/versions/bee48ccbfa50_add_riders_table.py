"""add riders table

Revision ID: bee48ccbfa50
Revises: 5c52804fecc7
Create Date: 2026-12-23 10:35:16.373005

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'bee48ccbfa50'
down_revision: Union[str, Sequence[str], None] = '5c52804fecc7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'riders',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('max_capacity', sa.Integer(), server_default='1', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('is_available', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('max_capacity >= 1 AND max_capacity <= 20', name='ck_riders_max_capacity_range'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_riders_user_id'), 'riders', ['user_id'], unique=True)


def downgrade() -> None:
    op.drop_index(op.f('ix_riders_user_id'), table_name='riders')
    op.drop_table('riders')
