"""obsidian integration tables: obsidian_user_configs + obsidian_sync_records

Revision ID: 025_obsidian_tables
Revises: 024_pcp_detail_refresh
Create Date: 2026-12-04

Obsidian 集成建表（修复 P0：模型已上线但建表从未进迁移链，运行时 MySQL
缺表导致 agent 调 obsidian_* 技能一律撞 "Table doesn't exist"）：

1. obsidian_user_configs — 用户级 Local REST API 连接配置（每用户一行，
   user_id 唯一）。API Key 为 AES-GCM 密文（AAD=user_id:obsidian）。
2. obsidian_sync_records — 出站同步记录：(perf_id, note_type) 唯一，
   pulse_id 是笔记 frontmatter 稳定标识；perf_snapshot 存附件路径→SHA256。

字段与 app/db/models.py 的 ObsidianUserConfig / ObsidianSyncRecord 一一对应；
JSONB 用通用 sa.JSON()（迁移独立于 app.db.session 的 JSONB monkeypatch）。
防御性建表：表已存在时跳过（兼容曾被 lifespan 的 create_all 提前建出的环境）。
"""

import sqlalchemy as sa

from alembic import op

revision = "025_obsidian_tables"
down_revision = "024_pcp_detail_refresh"
branch_labels = None
depends_on = None


def _table_exists(conn, name: str) -> bool:
    from sqlalchemy import inspect

    return name in inspect(conn).get_table_names()


def upgrade() -> None:
    conn = op.get_bind()

    if not _table_exists(conn, "obsidian_user_configs"):
        op.create_table(
            "obsidian_user_configs",
            sa.Column("id", sa.String(length=26), primary_key=True),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column(
                "base_url", sa.String(length=256), nullable=False,
                server_default="https://127.0.0.1:27124",
            ),
            # MySQL 限制：TEXT 列不允许默认值；ORM 层 default="" 兜底 insert
            sa.Column("encrypted_api_key", sa.Text(), nullable=False),
            sa.Column("insecure", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("works_dir", sa.String(length=256), nullable=False,
                      server_default="PulseStudio/作品"),
            sa.Column("topics_dir", sa.String(length=256), nullable=False,
                      server_default="PulseStudio/选题"),
            sa.Column("review_dir", sa.String(length=256), nullable=False,
                      server_default="PulseStudio/复盘"),
            sa.Column("attachments_dir", sa.String(length=256), nullable=False,
                      server_default="PulseStudio/附件"),
            sa.Column("ingest_dir", sa.String(length=256), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
        )
        op.create_index(
            "ix_obs_conf_user_id", "obsidian_user_configs", ["user_id"], unique=True
        )

    if not _table_exists(conn, "obsidian_sync_records"):
        op.create_table(
            "obsidian_sync_records",
            sa.Column("pulse_id", sa.String(length=26), primary_key=True),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("perf_id", sa.String(length=26), nullable=False),
            sa.Column("note_type", sa.String(length=16), nullable=False,
                      server_default="work"),
            sa.Column("note_path", sa.String(length=512), nullable=False, server_default=""),
            sa.Column("attachments", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False,
                      server_default="synced"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("perf_snapshot", sa.JSON(), nullable=True),
        )
        op.create_index("ix_obs_sync_perf_id", "obsidian_sync_records", ["perf_id"])
        op.create_index("ix_obs_sync_user_id", "obsidian_sync_records", ["user_id"])
        op.create_index(
            "ix_obs_sync_perf_type", "obsidian_sync_records", ["perf_id", "note_type"],
            unique=True,
        )


def downgrade() -> None:
    op.drop_index("ix_obs_sync_perf_type", table_name="obsidian_sync_records")
    op.drop_index("ix_obs_sync_user_id", table_name="obsidian_sync_records")
    op.drop_index("ix_obs_sync_perf_id", table_name="obsidian_sync_records")
    op.drop_table("obsidian_sync_records")
    op.drop_index("ix_obs_conf_user_id", table_name="obsidian_user_configs")
    op.drop_table("obsidian_user_configs")
