from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.material_segment import MaterialSegment
    from app.models.meeting import Meeting
    from app.models.transcription_task import TranscriptionTask
    from app.models.user import User


class Material(Base):
    """会议资料表模型（关联会议与底层存储键）"""

    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        ForeignKey("meetings.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    uploaded_by: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    material_type: Mapped[str] = mapped_column(String(16), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    meeting: Mapped["Meeting"] = relationship(back_populates="materials")
    uploader: Mapped["User"] = relationship()
    transcription_task: Mapped["TranscriptionTask | None"] = relationship(
        back_populates="material",
        uselist=False,
        cascade="all, delete-orphan",
    )
    segments: Mapped[list["MaterialSegment"]] = relationship(
        back_populates="material",
        cascade="all, delete-orphan",
    )
