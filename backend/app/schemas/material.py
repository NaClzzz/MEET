from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

# 资料类型枚举
MaterialType = Literal["audio", "video", "markdown"]

# 资料关联的转写任务状态枚举
MaterialTranscriptionStatus = Literal["none", "queued", "running", "completed", "failed"]


class MaterialItem(BaseModel):
    """会议资料列表与详情响应体"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    meeting_id: int
    original_filename: str
    material_type: MaterialType
    mime_type: str
    file_size: int
    uploaded_by: int
    uploader_name: str
    transcription_status: MaterialTranscriptionStatus = "none"
    transcription_task_id: int | None = None
    segment_count: int = 0
    created_at: datetime


class MaterialAccessTokenResponse(BaseModel):
    """短效资料访问票据响应体"""

    token: str
    expires_in: int
    content_url: str
