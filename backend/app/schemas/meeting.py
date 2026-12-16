from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def normalize_datetime_for_compare(value: datetime) -> datetime:
    """将日期时间统一归一化为 UTC aware 时间，避免带时区与不带时区比较触发 TypeError"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize_title(value: str) -> str:
    """校验并去除会议主题首尾空白"""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("会议主题不能为空")
    if len(cleaned) > 200:
        raise ValueError("会议主题长度不能超过 200 个字符")
    return cleaned


class MeetingCreate(BaseModel):
    """创建会议请求体"""

    title: str = Field(..., min_length=1, max_length=200)
    start_time: datetime | None = None
    end_time: datetime | None = None
    host: str = Field(default="", max_length=100)
    participants: str = Field(default="", max_length=2000)
    agenda: str = Field(default="", max_length=10000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        """校验创建时的会议主题非空"""
        return _normalize_title(value)

    @field_validator("host", "participants", "agenda")
    @classmethod
    def strip_text_fields(cls, value: str) -> str:
        """去除可选文本字段首尾空白"""
        return value.strip()

    @model_validator(mode="after")
    def validate_time_range(self) -> "MeetingCreate":
        """校验结束时间不早于开始时间"""
        if self.start_time is not None and self.end_time is not None:
            if normalize_datetime_for_compare(self.end_time) < normalize_datetime_for_compare(
                self.start_time
            ):
                raise ValueError("结束时间不能早于开始时间")
        return self


class MeetingUpdate(BaseModel):
    """局部更新会议请求体（禁止向数据库非空文本列显式传 null）"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    start_time: datetime | None = None
    end_time: datetime | None = None
    host: str | None = Field(default=None, max_length=100)
    participants: str | None = Field(default=None, max_length=2000)
    agenda: str | None = Field(default=None, max_length=10000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        """校验更新时的会议主题非空"""
        if value is None:
            return None
        return _normalize_title(value)

    @field_validator("host", "participants", "agenda")
    @classmethod
    def strip_optional_text_fields(cls, value: str | None) -> str | None:
        """去除更新文本字段首尾空白"""
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def validate_non_null_fields_and_time_range(self) -> "MeetingUpdate":
        """禁止向非空列显式传入 null，并在同时传入起止时间时校验顺序"""
        for field_name, label in (
            ("title", "会议主题"),
            ("host", "主持人"),
            ("participants", "参会人"),
            ("agenda", "议程"),
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{label}不能为 null")

        if self.start_time is not None and self.end_time is not None:
            if normalize_datetime_for_compare(self.end_time) < normalize_datetime_for_compare(
                self.start_time
            ):
                raise ValueError("结束时间不能早于开始时间")
        return self


class MeetingItem(BaseModel):
    """会议列表条目响应体"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_by: int
    title: str
    start_time: datetime | None
    end_time: datetime | None
    host: str
    participants: str
    agenda: str
    material_count: int = 0
    created_at: datetime
    updated_at: datetime


class MeetingDetail(MeetingItem):
    """单场会议详情响应体"""
