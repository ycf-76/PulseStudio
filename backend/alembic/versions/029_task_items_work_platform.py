"""task_items add work_id and platform columns

Revision ID: 029_task_items_work_platform
Revises: 028_topic_pool_owner
Create Date: 2027-01-01

背景：运营排期闭环（docs/superpowers/specs/2027-01-01-ops-schedule-loop-design.md）
- task_items.work_id：非空 = work 模式，排已有作品（artifact:ca_xxx 或作品记录 id）；空 = generate 模式
- task_items.platform：单条平台覆盖；空时取 plan_config.platform，再空默认 xiaohongshu
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "029_task_items_work_platform"
down_revision = "028_topic_pool_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("task_items", sa.Column("work_id", sa.String(length=64), nullable=True))
    op.add_column("task_items", sa.Column("platform", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("task_items", "platform")
    op.drop_column("task_items", "work_id")
