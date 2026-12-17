from typing import Any, Literal, TypedDict

from app.agents.minutes_graph.state import MaterialSegmentContext, MeetingMeta


class RevisionValidationIssue(TypedDict):
    """局部修订确定性校验产出的单条问题记录"""

    code: str
    severity: Literal["error", "warning"]
    category: Literal["structure", "citation"]
    target_type: Literal["overview", "key_decision", "section", "action_item"]
    target_id: str | None
    message: str
    suggestion: str


class RevisionCandidateSnapshot(TypedDict):
    """单轮局部修订候选 Patch 及其择优评分快照（纯可序列化基础类型）"""

    attempt: int
    patch: dict[str, Any]
    score: int
    has_structural_error: bool
    citation_error_count: int
    issues: list[RevisionValidationIssue]


class MinutesRevisionGraphState(TypedDict, total=False):
    """纪要单轮自然语言局部修订 HITL LangGraph 状态（全部字段均支持 Checkpointer 序列化）"""

    meeting_meta: MeetingMeta
    segments: list[MaterialSegmentContext]
    base_draft: dict[str, Any]
    existing_snapshots: dict[str, dict[str, Any]]
    instruction: str
    max_retries: int
    retry_count: int
    materials_prompt: str
    valid_segment_map: dict[str, MaterialSegmentContext]
    current_patch: dict[str, Any]
    feedback_issues: list[RevisionValidationIssue]
    validation_passed: bool
    best_candidate: RevisionCandidateSnapshot | None
    selected_patch: dict[str, Any]
    preview_draft: dict[str, Any]
    change_summary: str
    validation_warnings: list[str]
    review_decision: Literal["accept", "reject"]
    final_draft: dict[str, Any] | None
    applied: bool
