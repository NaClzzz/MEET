from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 待办事项状态字面量类型
ActionItemStatus = Literal["pending", "completed"]


class ActionItemOverviewEntry(BaseModel):
    """单条跨会议待办事项响应模型"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    meeting_id: int
    minutes_id: int
    client_item_id: str | None = None
    title: str
    assignee: str | None = None
    due_date: str | None = None
    status: ActionItemStatus
    created_at: datetime
    updated_at: datetime


class ActionItemMeetingGroup(BaseModel):
    """按会议分组的待办总览响应模型"""

    meeting_id: int
    meeting_title: str
    meeting_start_time: datetime | None = None
    meeting_end_time: datetime | None = None
    meeting_host: str = ""
    items: list[ActionItemOverviewEntry]


class ActionItemCreate(BaseModel):
    """在指定已归档会议下新增待办事项的请求模型"""

    meeting_id: int = Field(gt=0)
    title: str
    assignee: str | None = Field(default=None, max_length=64)
    due_date: str | None = Field(default=None, max_length=64)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        """校验待办标题非空并去除首尾空白"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("待办事项内容不能为空")
        return cleaned

    @field_validator("assignee", "due_date", mode="before")
    @classmethod
    def normalize_optional_str(cls, value: object) -> str | None:
        """将空白可选文本统一归一化为 None"""
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


class ActionItemStatusUpdate(BaseModel):
    """更新单条待办完成状态的请求模型"""

    status: ActionItemStatus
