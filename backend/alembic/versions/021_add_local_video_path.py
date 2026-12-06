"""add local_video_path to published_content_performance

Revision ID: 021_local_video
Revises: 020_user_avatar
Create Date: 2026-11-01

作品表新增 local_video_path 字段，存储 yt-dlp 下载的视频本地落盘路径，
前端作品详情页据此播放/提供本地文件。
"""

import sqlalchemy as sa

from alembic import op

revision = "021_local_video"
down_revision = "020_user_avatar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "published_content_performance" not in insp.get_table_names():
        return
    if "local_video_path" in {
        c["name"] for c in insp.get_columns("published_content_performance")
    }:
        return
    op.add_column(
        "published_content_performance",
        sa.Column("local_video_path", sa.String(length=1024), nullable=True),
    )


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "published_content_performance" not in insp.get_table_names():
        return
    if "local_video_path" not in {
        c["name"] for c in insp.get_columns("published_content_performance")
    }:
        return
    op.drop_column("published_content_performance", "local_video_path")
