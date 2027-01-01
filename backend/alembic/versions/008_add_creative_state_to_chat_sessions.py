"""Add creative_state JSONB to chat_sessions for living document

Revision ID: 008
Revises: 007
Create Date: 2026-09-08
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "chat_sessions" not in sa.inspect(bind).get_table_names():
        return
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("creative_state", JSONB, nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "chat_sessions" not in sa.inspect(bind).get_table_names():
        return
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.drop_column("creative_state")