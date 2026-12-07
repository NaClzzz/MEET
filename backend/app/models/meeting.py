from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.action_item import ActionItem
    from app.models.knowledge_chunk import KnowledgeChunk
    from app.models.material import Material
    from app.models.material_segment import MaterialSegment
    from app.models.meeting_minutes import MeetingMinutes
    from app.models.transcription_task import TranscriptionTask


class Meeting(Base):
    """会议表模型（按 created_by 归属隔离）"""

    __tablename__ = "meetings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    host: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    participants: Mapped[str] = mapped_column(Text, nullable=False, default="")
    agenda: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    materials: Mapped[list["Material"]] = relationship(
        back_populates="meeting",
        cascade="all, delete-orphan",
    )
    transcription_tasks: Mapped[list["TranscriptionTask"]] = relationship(
        back_populates="meeting",
        cascade="all, delete-orphan",
    )
    segments: Mapped[list["MaterialSegment"]] = relationship(
        back_populates="meeting",
        cascade="all, delete-orphan",
    )
    minutes: Mapped["MeetingMinutes | None"] = relationship(
        back_populates="meeting",
        uselist=False,
        cascade="all, delete-orphan",
    )
    action_items: Mapped[list["ActionItem"]] = relationship(
        back_populates="meeting",
        cascade="all, delete-orphan",
    )
    knowledge_chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="meeting",
        cascade="all, delete-orphan",
    )
