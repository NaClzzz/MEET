"""add minutes_revisions table for HITL local revision

Revision ID: 0007_minutes_revisions
Revises: 0006_bg_task_run_tokens
Create Date: 2026-12-16 21:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_minutes_revisions"
down_revision: str | Sequence[str] | None = "0006_bg_task_run_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 minutes_revisions 表及单纪要活跃修订部分唯一索引"""
    op.create_table(
        "minutes_revisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("revision_id", sa.String(length=36), nullable=False),
        sa.Column("meeting_id", sa.Integer(), nullable=False),
        sa.Column("minutes_id", sa.Integer(), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column(
            "stage",
            sa.String(length=32),
            nullable=False,
            server_default="PREPARING_REVISION",
        ),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("base_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("patch_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("preview_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "validation_warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meeting_id"], ["meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["minutes_id"], ["meeting_minutes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_minutes_revisions_revision_id"),
        "minutes_revisions",
        ["revision_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_minutes_revisions_meeting_id"),
        "minutes_revisions",
        ["meeting_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_minutes_revisions_minutes_id"),
        "minutes_revisions",
        ["minutes_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_minutes_revisions_thread_id"),
        "minutes_revisions",
        ["thread_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_minutes_revisions_created_by"),
        "minutes_revisions",
        ["created_by"],
        unique=False,
    )
    op.create_index(
        "uq_minutes_revisions_active_per_minutes",
        "minutes_revisions",
        ["minutes_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('running', 'awaiting_confirmation')"),
    )


def downgrade() -> None:
    """回滚删除 minutes_revisions 表及其全部索引"""
    op.drop_index("uq_minutes_revisions_active_per_minutes", table_name="minutes_revisions")
    op.drop_index(op.f("ix_minutes_revisions_created_by"), table_name="minutes_revisions")
    op.drop_index(op.f("ix_minutes_revisions_thread_id"), table_name="minutes_revisions")
    op.drop_index(op.f("ix_minutes_revisions_minutes_id"), table_name="minutes_revisions")
    op.drop_index(op.f("ix_minutes_revisions_meeting_id"), table_name="minutes_revisions")
    op.drop_index(op.f("ix_minutes_revisions_revision_id"), table_name="minutes_revisions")
    op.drop_table("minutes_revisions")
