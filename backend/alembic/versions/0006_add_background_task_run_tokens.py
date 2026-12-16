"""add generation_id and run_id tokens for background task ownership

Revision ID: 0006_bg_task_run_tokens
Revises: 0005_minutes_stage_quality
Create Date: 2026-12-15 22:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_bg_task_run_tokens"
down_revision: str | Sequence[str] | None = "0005_minutes_stage_quality"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """为 meeting_minutes 与 transcription_tasks 新增后台任务所有权令牌列"""
    op.add_column(
        "meeting_minutes",
        sa.Column("generation_id", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "transcription_tasks",
        sa.Column("run_id", sa.String(length=36), nullable=True),
    )


def downgrade() -> None:
    """回滚删除后台任务所有权令牌列"""
    op.drop_column("transcription_tasks", "run_id")
    op.drop_column("meeting_minutes", "generation_id")
