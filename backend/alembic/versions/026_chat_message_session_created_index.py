"""chat_messages: composite (session_id, created_at, id) index

Revision ID: 026_chat_message_session_created_index
Revises: 025_obsidian_tables
Create Date: 2026-12-06

会话历史查询从“升序取最早 N 条”改为“倒序取最近 N 条”，排序为
(created_at DESC, id DESC)。补充复合索引，避免长会话按 session 过滤后
再做内存排序；id 参与索引用于同秒写入的稳定 tie-break。
"""

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import mysql

from alembic import op

# 必须 <= 32 字符：alembic_version.version_num 默认 VARCHAR(32)。
revision = "026_chat_msg_session_idx"
down_revision = "025_obsidian_tables"
branch_labels = None
depends_on = None

_INDEX_NAME = "ix_chat_messages_session_created"


def upgrade() -> None:
    conn = op.get_bind()
    if "chat_messages" not in inspect(conn).get_table_names():
        # 全新库由 app 启动时的 create_all 建表（模型自带复合索引）。
        return
    indexes = {idx["name"] for idx in inspect(conn).get_indexes("chat_messages")}
    if _INDEX_NAME not in indexes:
        op.create_index(
            _INDEX_NAME,
            "chat_messages",
            ["session_id", "created_at", "id"],
            unique=False,
        )

    # MySQL 的 TEXT 只有 64KB；长文案/口播稿会触发 Data truncated。
    if conn.dialect.name == "mysql":
        columns = {c["name"]: c for c in inspect(conn).get_columns("chat_messages")}
        content_type = (columns.get("content") or {}).get("type")
        if not isinstance(content_type, mysql.LONGTEXT):
            op.alter_column(
                "chat_messages",
                "content",
                existing_type=sa.Text(),
                type_=mysql.LONGTEXT(),
                existing_nullable=False,
            )


def downgrade() -> None:
    conn = op.get_bind()
    if "chat_messages" not in inspect(conn).get_table_names():
        return
    if conn.dialect.name == "mysql":
        columns = {c["name"]: c for c in inspect(conn).get_columns("chat_messages")}
        content_type = (columns.get("content") or {}).get("type")
        if isinstance(content_type, mysql.LONGTEXT):
            op.alter_column(
                "chat_messages",
                "content",
                existing_type=mysql.LONGTEXT(),
                type_=sa.Text(),
                existing_nullable=False,
            )

    indexes = {idx["name"] for idx in inspect(conn).get_indexes("chat_messages")}
    if _INDEX_NAME in indexes:
        op.drop_index(_INDEX_NAME, table_name="chat_messages")
