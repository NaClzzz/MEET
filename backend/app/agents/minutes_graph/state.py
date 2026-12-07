from typing import Literal, TypedDict

from app.schemas.minutes import (
    GeneratedMinutesPayload,
    MinutesActionItem,
    MinutesOverview,
    MinutesSectionItem,
)


class MeetingMeta(TypedDict):
    """传入纪要生成图的会议基础元信息"""

    title: str
    start_time: str | None
    end_time: str | None
    host: str
    participants: str
    agenda: str


class MaterialSegmentContext(TypedDict):
    """传入纪要生成图的单条原子资料片段上下文"""

    material_id: int
    filename: str
    source_type: Literal["transcript", "markdown"]
    seq: int
    speaker: str | None
    start_ms: int | None
    end_ms: int | None
    heading: str | None
    text: str


class MinutesGraphState(TypedDict, total=False):
    """纪要生成 LangGraph 状态定义（为阶段 2 扩展 Critic 与 HITL 节点预留）"""

    meeting_meta: MeetingMeta
    segments: list[MaterialSegmentContext]
    user_prompt: str
    generated_minutes: GeneratedMinutesPayload
    overview: MinutesOverview
    sections: list[MinutesSectionItem]
    action_items: list[MinutesActionItem]
