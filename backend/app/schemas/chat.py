from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 知识切片来源类型（与 knowledge_chunks.source_type 对应）
ChatSourceType = Literal["minutes", "transcript", "markdown"]

# 多轮对话历史消息角色
ChatHistoryRole = Literal["user", "assistant"]


class ChatMeetingScopeItem(BaseModel):
    """可供 AI 助手选择知识范围的已归档会议条目"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    start_time: datetime | None = None
    end_time: datetime | None = None
    host: str = ""
    chunk_count: int
    archived_at: datetime | None = None


class ChatHistoryMessage(BaseModel):
    """前端传入的单条多轮对话历史消息"""

    role: ChatHistoryRole
    content: str = Field(..., min_length=1, max_length=12000)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        """校验历史消息正文非空并去除首尾空白"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("历史消息内容不能为空")
        return cleaned


class ChatStreamRequest(BaseModel):
    """流式 RAG 问答请求体"""

    query: str = Field(..., min_length=1, max_length=4000)
    meeting_ids: list[int] | None = None
    history: list[ChatHistoryMessage] = Field(default_factory=list, max_length=40)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        """校验用户提问非空并去除首尾空白"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("提问内容不能为空")
        if len(cleaned) > 4000:
            raise ValueError("提问内容长度不能超过 4000 个字符")
        return cleaned

    @field_validator("meeting_ids")
    @classmethod
    def validate_meeting_ids(cls, value: list[int] | None) -> list[int] | None:
        """去重保序并校验会议 ID 均为正整数；空数组归一化为 None（全局范围）"""
        if value is None:
            return None
        deduped: list[int] = []
        seen: set[int] = set()
        for meeting_id in value:
            if meeting_id <= 0:
                raise ValueError("会议 ID 必须为正整数")
            if meeting_id not in seen:
                seen.add(meeting_id)
                deduped.append(meeting_id)
        return deduped or None


class ChatSourceItem(BaseModel):
    """SSE sources 事件返回的轻量参考来源切片元数据"""

    chunk_id: int
    meeting_id: int
    meeting_title: str
    source_type: str
    heading: str | None = None
    speaker: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    snippet: str
    score: float
