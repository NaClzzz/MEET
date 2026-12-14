from typing import Literal, TypedDict

from app.schemas.minutes import (
    CriticLayer,
    CriticSeverity,
    CriticTargetType,
    GeneratedMinutesPayload,
    MinutesActionItem,
    MinutesGenerationStage,
    MinutesOverview,
    MinutesQualityReport,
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
    """传入纪要生成图的单条原子资料片段上下文（含数据库真实 segment_id）"""

    segment_id: int
    material_id: int
    filename: str
    source_type: Literal["transcript", "markdown"]
    seq: int
    speaker: str | None
    start_ms: int | None
    end_ms: int | None
    heading: str | None
    text: str


class GraphIssueRecord(TypedDict):
    """图内部流转的标准化自检问题记录（含条目序号坐标与修正建议）"""

    layer: CriticLayer
    severity: CriticSeverity
    code: str
    target_type: CriticTargetType
    target_index: int | None
    message: str
    suggestion: str


class CandidateSnapshot(TypedDict):
    """单次图执行内存中保留的单槽最优候选快照（防重写劣化）"""

    attempt: int
    payload: GeneratedMinutesPayload
    score: int
    deterministic_passed: bool
    semantic_passed: bool
    deterministic_issues: list[GraphIssueRecord]
    semantic_issues: list[GraphIssueRecord]


class StageTimingsDict(TypedDict):
    """图内部累计的各阶段毫秒耗时统计"""

    generate_ms: int
    deterministic_ms: int
    llm_critic_ms: int


class MinutesGraphState(TypedDict, total=False):
    """纪要生成与双层 Critic 自检 LangGraph 状态定义"""

    meeting_meta: MeetingMeta
    segments: list[MaterialSegmentContext]
    valid_segment_map: dict[int, MaterialSegmentContext]
    materials_prompt: str
    max_retries: int
    retry_count: int
    critic_rounds: int
    started_monotonic: float
    stage_timings_ms: StageTimingsDict
    current_payload: GeneratedMinutesPayload
    deterministic_passed: bool
    fatal_floor_violated: bool
    deterministic_issues: list[GraphIssueRecord]
    semantic_passed: bool
    semantic_issues: list[GraphIssueRecord]
    self_consistency_corrected: bool
    feedback_issues: list[GraphIssueRecord]
    best_candidate: CandidateSnapshot | None
    overview: MinutesOverview
    sections: list[MinutesSectionItem]
    action_items: list[MinutesActionItem]
    quality_report: MinutesQualityReport
    final_stage: MinutesGenerationStage
