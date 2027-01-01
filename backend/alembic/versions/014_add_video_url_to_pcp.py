"""Add video_url column to published_content_performance

Revision ID: 014
Revises: 013
Create Date: 2026-10-02
"""
import sqlalchemy as sa

from alembic import op

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "published_content_performance" not in insp.get_table_names():
        return
    if "video_url" in {c["name"] for c in insp.get_columns("published_content_performance")}:
        return
    op.add_column(
        "published_content_performance",
        sa.Column("video_url", sa.String(1024), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "published_content_performance" not in insp.get_table_names():
        return
    if "video_url" not in {c["name"] for c in insp.get_columns("published_content_performance")}:
        return
    op.drop_column("published_content_performance", "video_url")