"""Add work_id to chat_sessions for conversation isolation

Revision ID: 007
Revises: 006
Create Date: 2026-09-03
"""
import sqlalchemy as sa

from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "chat_sessions" not in sa.inspect(bind).get_table_names():
        return
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("work_id", sa.String(100), nullable=True),
        )
    op.create_index(
        "ix_chat_sessions_work_id",
        "chat_sessions",
        ["work_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if "chat_sessions" not in sa.inspect(bind).get_table_names():
        return
    op.drop_index("ix_chat_sessions_work_id", table_name="chat_sessions")
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.drop_column("work_id")