"""Expand chat_files.content_text for large analysis reports

Revision ID: 006
Revises: 005
Create Date: 2026-09-03
"""
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    # 全新库上该表由 app 启动时的 create_all 创建（模型已是 LONGTEXT），
    # 迁移阶段不存在时直接跳过。
    if "chat_files" not in sa.inspect(bind).get_table_names():
        return
    with op.batch_alter_table("chat_files") as batch_op:
        batch_op.alter_column(
            "content_text",
            existing_type=sa.Text(),
            type_=mysql.LONGTEXT(),
            existing_nullable=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    if "chat_files" not in sa.inspect(bind).get_table_names():
        return
    with op.batch_alter_table("chat_files") as batch_op:
        batch_op.alter_column(
            "content_text",
            existing_type=mysql.LONGTEXT(),
            type_=sa.Text(),
            existing_nullable=True,
        )
