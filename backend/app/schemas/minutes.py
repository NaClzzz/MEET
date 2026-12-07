from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

# 会议纪要状态枚举字面量类型
MinutesStatus = Literal["generating", "draft", "archived", "failed"]

# OpenAI Structured Outputs 严格 JSON Schema（不含稳定 id，由后端落库前补齐）
MINUTES_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overview": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "key_decisions": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": ["summary", "key_decisions"],
            "additionalProperties": False,
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "overview": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["title", "overview", "detail"],
                "additionalProperties": False,
            },
        },
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "assignee": {"type": ["string", "null"]},
                    "due_date": {"type": ["string", "null"]},
                },
                "required": ["title", "assignee", "due_date"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["overview", "sections", "action_items"],
    "additionalProperties": False,
}


def generate_section_id() -> str:
    """生成分块纪要稳定短标识"""
    return f"sec_{uuid4().hex[:8]}"


def generate_action_item_id() -> str:
    """生成待办事项稳定短标识"""
    return f"act_{uuid4().hex[:8]}"


class MinutesOverview(BaseModel):
    """纪要总览结构（主题摘要与核心结论）"""

    summary: str = ""
    key_decisions: list[str] = Field(default_factory=list)


class GeneratedMinutesSection(BaseModel):
    """LLM 输出的单条分块纪要结构（不含 id）"""

    title: str
    overview: str = ""
    detail: str


class GeneratedActionItem(BaseModel):
    """LLM 输出的单条待办事项结构（不含 id）"""

    title: str
    assignee: str | None = None
    due_date: str | None = None


class GeneratedMinutesPayload(BaseModel):
    """LLM Structured Outputs 完整返回模型"""

    overview: MinutesOverview
    sections: list[GeneratedMinutesSection] = Field(default_factory=list)
    action_items: list[GeneratedActionItem] = Field(default_factory=list)


class MinutesSectionItem(BaseModel):
    """带稳定标识的分块纪要条目"""

    id: str
    title: str
    overview: str = ""
    detail: str


class MinutesActionItem(BaseModel):
    """带稳定标识的待办事项条目"""

    id: str
    title: str
    assignee: str | None = None
    due_date: str | None = None


class MinutesOverviewUpdate(BaseModel):
    """编辑提交的纪要总览校验模型（summary 必填，自动剔除空白结论行）"""

    summary: str
    key_decisions: list[str] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, value: str) -> str:
        """校验主题摘要去除空白后非空"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("主题摘要不能为空")
        return cleaned

    @field_validator("key_decisions")
    @classmethod
    def normalize_key_decisions(cls, value: list[str]) -> list[str]:
        """自动去除每条结论首尾空白并剔除空白行"""
        return [item.strip() for item in value if item and item.strip()]


class MinutesSectionUpdateItem(BaseModel):
    """编辑提交的单条分块纪要校验模型（title 与 detail 必填，缺失 id 自动补齐）"""

    id: str = Field(default_factory=generate_section_id)
    title: str
    overview: str = ""
    detail: str

    @field_validator("id", mode="before")
    @classmethod
    def normalize_id(cls, value: str | None) -> str:
        """保留已有稳定标识，缺失或空白时自动生成"""
        if isinstance(value, str) and value.strip():
            return value.strip()
        return generate_section_id()

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        """校验分块标题非空"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("分块标题不能为空")
        return cleaned

    @field_validator("overview")
    @classmethod
    def normalize_overview(cls, value: str) -> str:
        """清理分块概述首尾空白（允许留空）"""
        return value.strip()

    @field_validator("detail")
    @classmethod
    def validate_detail(cls, value: str) -> str:
        """校验分块详情非空"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("分块详情不能为空")
        return cleaned


class MinutesActionItemUpdate(BaseModel):
    """编辑提交的单条待办校验模型（title 必填，缺失 id 自动补齐）"""

    id: str = Field(default_factory=generate_action_item_id)
    title: str
    assignee: str | None = None
    due_date: str | None = None

    @field_validator("id", mode="before")
    @classmethod
    def normalize_id(cls, value: str | None) -> str:
        """保留已有稳定标识，缺失或空白时自动生成"""
        if isinstance(value, str) and value.strip():
            return value.strip()
        return generate_action_item_id()

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        """校验待办任务描述非空"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("待办事项描述不能为空")
        return cleaned

    @field_validator("assignee", "due_date", mode="before")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        """将空白可选文本归一化为 None"""
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


class MinutesGenerateRequest(BaseModel):
    """发起初次或覆盖重新生成纪要的请求体"""

    material_ids: list[int] | None = None


class MinutesUpdateRequest(BaseModel):
    """草稿态编辑保存纪要的请求体"""

    overview: MinutesOverviewUpdate
    sections: list[MinutesSectionUpdateItem] = Field(default_factory=list)
    action_items: list[MinutesActionItemUpdate] = Field(default_factory=list)


class MeetingMinutesResponse(BaseModel):
    """会议纪要详情响应 DTO"""

    id: int
    meeting_id: int
    status: MinutesStatus
    source_material_ids: list[int]
    overview: MinutesOverview
    sections: list[MinutesSectionItem]
    action_items: list[MinutesActionItem]
    error_message: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def attach_stable_ids(
    generated: GeneratedMinutesPayload,
) -> tuple[MinutesOverview, list[MinutesSectionItem], list[MinutesActionItem]]:
    """清洗 LLM 结构化输出并为分块与待办补齐稳定短标识"""
    overview = MinutesOverview(
        summary=generated.overview.summary.strip(),
        key_decisions=[d.strip() for d in generated.overview.key_decisions if d and d.strip()],
    )
    sections = [
        MinutesSectionItem(
            id=generate_section_id(),
            title=sec.title.strip(),
            overview=sec.overview.strip(),
            detail=sec.detail.strip(),
        )
        for sec in generated.sections
        if sec.title.strip() and sec.detail.strip()
    ]
    action_items = [
        MinutesActionItem(
            id=generate_action_item_id(),
            title=item.title.strip(),
            assignee=(item.assignee.strip() or None) if item.assignee else None,
            due_date=(item.due_date.strip() or None) if item.due_date else None,
        )
        for item in generated.action_items
        if item.title.strip()
    ]
    return overview, sections, action_items
