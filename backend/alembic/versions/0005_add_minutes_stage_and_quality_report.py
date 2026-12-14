"""add generation_stage and quality_report to meeting_minutes

Revision ID: 0005_minutes_stage_quality
Revises: 0004_minutes_action_chunks
Create Date: 2026-12-14 20:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_minutes_stage_quality"
down_revision: str | Sequence[str] | None = "0004_minutes_action_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """为 meeting_minutes 表新增生成阶段与质量自检报告可空列"""
    op.add_column(
        "meeting_minutes",
        sa.Column("generation_stage", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "meeting_minutes",
        sa.Column("quality_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """回滚删除 meeting_minutes 表的质量自检报告与生成阶段列"""
    op.drop_column("meeting_minutes", "quality_report")
    op.drop_column("meeting_minutes", "generation_stage")
