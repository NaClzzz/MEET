from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

# 转写任务状态枚举
TranscriptionTaskStatus = Literal["queued", "running", "completed", "failed"]

# 原子片段来源类型枚举
SegmentSourceType = Literal["transcript", "markdown"]


class TranscriptionTaskItem(BaseModel):
    """音视频转写任务详情响应体"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    meeting_id: int
    material_id: int
    original_filename: str
    material_type: Literal["audio", "video"]
    status: TranscriptionTaskStatus
    progress: int
    retry_count: int
    duration_ms: int | None
    external_task_id: str | None
    error_message: str | None
    created_by: int
    creator_name: str
    segment_count: int
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MaterialSegmentItem(BaseModel):
    """统一资料原子片段响应体"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    meeting_id: int
    material_id: int
    seq: int
    source_type: SegmentSourceType
    speaker: str | None
    start_ms: int | None
    end_ms: int | None
    heading: str | None
    text: str
    created_at: datetime
    updated_at: datetime


class SegmentPatchItem(BaseModel):
    """单条逐字稿人工校对更新项"""

    id: int
    speaker: str | None = None
    text: str

    @field_validator("text")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        """校验校对后的文本不能为空"""
        stripped = value.strip()
        if not stripped:
            raise ValueError("片段文本不能为空")
        return stripped

    @field_validator("speaker")
    @classmethod
    def normalize_speaker(cls, value: str | None) -> str | None:
        """规范化说话人名称，纯空白转为 None"""
        if value is None:
            return None
        stripped = value.strip()
        return stripped[:64] if stripped else None


class SegmentsPatchRequest(BaseModel):
    """批量保存逐字稿人工校对请求体"""

    segments: list[SegmentPatchItem]
