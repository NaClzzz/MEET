from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

# 会议纪要状态枚举字面量类型
MinutesStatus = Literal["generating", "draft", "archived", "failed"]

# 纪要生成实时阶段与终态枚举字面量类型
MinutesGenerationStage = Literal[
    "PREPARING_INPUT",
    "GENERATING_DRAFT",
    "DETERMINISTIC_CHECKING",
    "SEMANTIC_REVIEWING",
    "REWRITING_DRAFT",
    "FINALIZING",
    "COMPLETED",
    "COMPLETED_WITH_WARNINGS",
    "FAILED",
]

# 纪要局部修订会话状态枚举字面量类型
MinutesRevisionStatus = Literal[
    "running",
    "awaiting_confirmation",
    "applied",
    "rejected",
    "failed",
    "superseded",
]

# 纪要局部修订实时阶段与终态枚举字面量类型
MinutesRevisionStage = Literal[
    "PREPARING_REVISION",
    "GENERATING_PATCH",
    "DETERMINISTIC_CHECKING",
    "BUILDING_PREVIEW",
    "AWAITING_CONFIRMATION",
    "APPLIED",
    "REJECTED",
    "FAILED",
]

# 纪要局部修订单项操作类型字面量
MinutesPatchOpType = Literal["add", "update", "delete"]

# 用户自然语言修订指令最大字符数上限
MAX_REVISION_INSTRUCTION_LENGTH = 2000

# 纪要双层自检终态结果枚举字面量类型
MinutesQualityOutcome = Literal[
    "COMPLETED_PASSED",
    "COMPLETED_AFTER_RETRY",
    "COMPLETED_WITH_WARNINGS",
]

# Critic 校验层级与严重级别枚举字面量类型
CriticLayer = Literal["deterministic", "semantic"]
CriticSeverity = Literal["error", "warning"]
CriticTargetType = Literal["overview", "key_decision", "section", "action_item"]
SemanticIssueCode = Literal["material_omission", "unsupported_claim", "citation_mismatch"]

# 单条纪要项允许绑定的最大引用片段数
MAX_CITATIONS_PER_ITEM = 3

# 引用快照文本最大截断字符数
CITATION_QUOTE_MAX_CHARS = 80

# OpenAI Structured Outputs 严格 JSON Schema（模型仅输出 citation_segment_ids，后端真值回填元数据）
MINUTES_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overview": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "key_decisions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "citation_segment_ids": {
                                "type": "array",
                                "items": {"type": "integer"},
                            },
                        },
                        "required": ["text", "citation_segment_ids"],
                        "additionalProperties": False,
                    },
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
                    "citation_segment_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["title", "overview", "detail", "citation_segment_ids"],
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
                    "citation_segment_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["title", "assignee", "due_date", "citation_segment_ids"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["overview", "sections", "action_items"],
    "additionalProperties": False,
}

# LLM 语义审阅 Structured Outputs 严格 JSON Schema（仅依据会议资料审查遗漏、幻觉与引用对齐）
SEMANTIC_CRITIC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["error", "warning"]},
                    "code": {
                        "type": "string",
                        "enum": [
                            "material_omission",
                            "unsupported_claim",
                            "citation_mismatch",
                        ],
                    },
                    "target_type": {
                        "type": "string",
                        "enum": ["overview", "key_decision", "section", "action_item"],
                    },
                    "target_index": {"type": ["integer", "null"]},
                    "message": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
                "required": [
                    "severity",
                    "code",
                    "target_type",
                    "target_index",
                    "message",
                    "suggestion",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["passed", "issues"],
    "additionalProperties": False,
}

# 纪要自然语言局部修订 Structured Outputs 严格 JSON Schema（按稳定 ID 寻址增/改/删）
MINUTES_REVISION_PATCH_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "change_summary": {"type": "string"},
        "summary_update": {"type": ["string", "null"]},
        "key_decisions_ops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "update", "delete"]},
                    "target_id": {"type": ["string", "null"]},
                    "text": {"type": ["string", "null"]},
                    "citation_segment_ids": {
                        "type": ["array", "null"],
                        "items": {"type": "integer"},
                    },
                },
                "required": ["op", "target_id", "text", "citation_segment_ids"],
                "additionalProperties": False,
            },
        },
        "sections_ops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "update", "delete"]},
                    "target_id": {"type": ["string", "null"]},
                    "title": {"type": ["string", "null"]},
                    "overview": {"type": ["string", "null"]},
                    "detail": {"type": ["string", "null"]},
                    "citation_segment_ids": {
                        "type": ["array", "null"],
                        "items": {"type": "integer"},
                    },
                },
                "required": [
                    "op",
                    "target_id",
                    "title",
                    "overview",
                    "detail",
                    "citation_segment_ids",
                ],
                "additionalProperties": False,
            },
        },
        "action_items_ops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "update", "delete"]},
                    "target_id": {"type": ["string", "null"]},
                    "title": {"type": ["string", "null"]},
                    "assignee": {"type": ["string", "null"]},
                    "due_date": {"type": ["string", "null"]},
                    "citation_segment_ids": {
                        "type": ["array", "null"],
                        "items": {"type": "integer"},
                    },
                },
                "required": [
                    "op",
                    "target_id",
                    "title",
                    "assignee",
                    "due_date",
                    "citation_segment_ids",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "change_summary",
        "summary_update",
        "key_decisions_ops",
        "sections_ops",
        "action_items_ops",
    ],
    "additionalProperties": False,
}


def generate_decision_id() -> str:
    """生成关键结论稳定短标识"""
    return f"dec_{uuid4().hex[:8]}"


def generate_section_id() -> str:
    """生成分块纪要稳定短标识"""
    return f"sec_{uuid4().hex[:8]}"


def generate_action_item_id() -> str:
    """生成待办事项稳定短标识"""
    return f"act_{uuid4().hex[:8]}"


class MinutesCitation(BaseModel):
    """经后端数据库真值回填的纪要原文引用快照"""

    segment_id: int
    material_id: int
    filename: str
    source_type: Literal["transcript", "markdown"]
    speaker: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    heading: str | None = None
    quote: str = ""


class GeneratedKeyDecision(BaseModel):
    """LLM 输出的单条关键结论及其引用的原始片段 ID"""

    text: str
    citation_segment_ids: list[int] = Field(default_factory=list)


class GeneratedMinutesOverview(BaseModel):
    """LLM 输出的纪要总览结构（摘要与带引用的关键结论）"""

    summary: str = ""
    key_decisions: list[GeneratedKeyDecision] = Field(default_factory=list)


class GeneratedMinutesSection(BaseModel):
    """LLM 输出的单条分块纪要结构（不含稳定 id）"""

    title: str
    overview: str = ""
    detail: str
    citation_segment_ids: list[int] = Field(default_factory=list)


class GeneratedActionItem(BaseModel):
    """LLM 输出的单条待办事项结构（不含稳定 id）"""

    title: str
    assignee: str | None = None
    due_date: str | None = None
    citation_segment_ids: list[int] = Field(default_factory=list)


class GeneratedMinutesPayload(BaseModel):
    """LLM Structured Outputs 完整纪要返回模型"""

    overview: GeneratedMinutesOverview
    sections: list[GeneratedMinutesSection] = Field(default_factory=list)
    action_items: list[GeneratedActionItem] = Field(default_factory=list)


class SemanticReviewIssue(BaseModel):
    """LLM 语义审阅输出的单条问题项"""

    severity: CriticSeverity
    code: SemanticIssueCode
    target_type: CriticTargetType
    target_index: int | None = None
    message: str
    suggestion: str = ""


class SemanticReviewPayload(BaseModel):
    """LLM 语义审阅 Structured Outputs 完整返回模型"""

    passed: bool
    issues: list[SemanticReviewIssue] = Field(default_factory=list)


class KeyDecisionPatchOp(BaseModel):
    """局部修订关键结论单条增/改/删操作模型"""

    op: MinutesPatchOpType
    target_id: str | None = None
    text: str | None = None
    citation_segment_ids: list[int] | None = None


class SectionPatchOp(BaseModel):
    """局部修订分块纪要单条增/改/删操作模型（update 时 null 字段保持原值）"""

    op: MinutesPatchOpType
    target_id: str | None = None
    title: str | None = None
    overview: str | None = None
    detail: str | None = None
    citation_segment_ids: list[int] | None = None


class ActionItemPatchOp(BaseModel):
    """局部修订待办事项单条增/改/删操作模型（add/update 完整提交 title/assignee/due_date）"""

    op: MinutesPatchOpType
    target_id: str | None = None
    title: str | None = None
    assignee: str | None = None
    due_date: str | None = None
    citation_segment_ids: list[int] | None = None


class MinutesRevisionPatchPayload(BaseModel):
    """LLM Structured Outputs 纪要局部修订领域 Patch 完整返回模型"""

    change_summary: str = ""
    summary_update: str | None = None
    key_decisions_ops: list[KeyDecisionPatchOp] = Field(default_factory=list)
    sections_ops: list[SectionPatchOp] = Field(default_factory=list)
    action_items_ops: list[ActionItemPatchOp] = Field(default_factory=list)


class CriticIssue(BaseModel):
    """持久化至质量报告的标准化自检问题条目"""

    layer: CriticLayer
    severity: CriticSeverity
    code: str
    target_type: CriticTargetType
    target_id: str | None = None
    message: str


class MinutesStageTimings(BaseModel):
    """纪要生成闭环各核心阶段耗时（毫秒）"""

    generate_ms: int = 0
    deterministic_ms: int = 0
    llm_critic_ms: int = 0
    total_ms: int = 0


class MinutesQualityReport(BaseModel):
    """纪要双层 Critic 自检与防劣化择优的结构化可观测报告"""

    outcome: MinutesQualityOutcome
    critic_rounds: int
    retry_count: int
    critic_passed: bool
    deterministic_passed: bool
    semantic_passed: bool
    exhausted: bool
    selected_attempt: int
    sanitized_invalid_citations: int = 0
    self_consistency_corrected: bool = False
    stale_after_edit: bool = False
    stage_timings_ms: MinutesStageTimings = Field(default_factory=MinutesStageTimings)
    issues: list[CriticIssue] = Field(default_factory=list)


class MinutesKeyDecisionItem(BaseModel):
    """带稳定标识与原文引用的关键结论条目"""

    id: str = Field(default_factory=generate_decision_id)
    text: str
    citations: list[MinutesCitation] = Field(default_factory=list)


class MinutesOverview(BaseModel):
    """纪要总览结构（主题摘要与结构化关键结论）"""

    summary: str = ""
    key_decisions: list[MinutesKeyDecisionItem] = Field(default_factory=list)


class MinutesSectionItem(BaseModel):
    """带稳定标识与原文引用的分块纪要条目"""

    id: str
    title: str
    overview: str = ""
    detail: str
    citations: list[MinutesCitation] = Field(default_factory=list)


class MinutesActionItem(BaseModel):
    """带稳定标识与原文引用的待办事项条目"""

    id: str
    title: str
    assignee: str | None = None
    due_date: str | None = None
    citations: list[MinutesCitation] = Field(default_factory=list)


class MinutesKeyDecisionUpdateItem(BaseModel):
    """草稿编辑提交的单条关键结论校验模型（保留既有引用，缺失 id 自动补齐）"""

    id: str = Field(default_factory=generate_decision_id)
    text: str
    citations: list[MinutesCitation] = Field(default_factory=list)

    @field_validator("id", mode="before")
    @classmethod
    def normalize_id(cls, value: str | None) -> str:
        """保留已有稳定标识，缺失或空白时自动生成"""
        if isinstance(value, str) and value.strip():
            return value.strip()
        return generate_decision_id()

    @field_validator("text")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        """清理关键结论首尾空白"""
        return value.strip()


class MinutesOverviewUpdate(BaseModel):
    """编辑提交的纪要总览校验模型（summary 必填，自动剔除空白结论行并兼容旧版字符串输入）"""

    summary: str
    key_decisions: list[MinutesKeyDecisionUpdateItem] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, value: str) -> str:
        """校验主题摘要去除空白后非空"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("主题摘要不能为空")
        return cleaned

    @field_validator("key_decisions", mode="before")
    @classmethod
    def normalize_key_decisions(cls, value: Any) -> list[dict[str, Any]]:
        """兼容字符串与结构化条目输入，自动剔除空白结论行"""
        if not value:
            return []
        normalized: list[dict[str, Any]] = []
        for item in value:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    normalized.append(
                        {"id": generate_decision_id(), "text": cleaned, "citations": []}
                    )
            elif isinstance(item, MinutesKeyDecisionUpdateItem):
                cleaned = item.text.strip()
                if cleaned:
                    normalized.append(item.model_dump())
            elif isinstance(item, Mapping):
                cleaned = str(item.get("text") or "").strip()
                if cleaned:
                    normalized.append(
                        {
                            "id": item.get("id") or generate_decision_id(),
                            "text": cleaned,
                            "citations": list(item.get("citations") or []),
                        }
                    )
        return normalized


class MinutesSectionUpdateItem(BaseModel):
    """编辑提交的单条分块纪要校验模型（title 与 detail 必填，缺失 id 自动补齐）"""

    id: str = Field(default_factory=generate_section_id)
    title: str
    overview: str = ""
    detail: str
    citations: list[MinutesCitation] = Field(default_factory=list)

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
    """编辑提交的单条待办校验模型（title 必填，缺失 id 自动补齐，字段长度对齐归档表）"""

    id: str = Field(default_factory=generate_action_item_id, max_length=64)
    title: str
    assignee: str | None = Field(default=None, max_length=64)
    due_date: str | None = Field(default=None, max_length=64)
    citations: list[MinutesCitation] = Field(default_factory=list)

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
    """草稿态编辑保存纪要的请求体（可选携带 base_updated_at 防止双标签页旧草稿静默覆盖）"""

    overview: MinutesOverviewUpdate
    sections: list[MinutesSectionUpdateItem] = Field(default_factory=list)
    action_items: list[MinutesActionItemUpdate] = Field(default_factory=list)
    base_updated_at: datetime | None = None


class MinutesRevisionCreateRequest(BaseModel):
    """发起自然语言局部修订的请求体"""

    instruction: str

    @field_validator("instruction")
    @classmethod
    def validate_instruction(cls, value: str) -> str:
        """校验修订指令非空且不超过最大长度上限"""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("修订指令不能为空")
        if len(cleaned) > MAX_REVISION_INSTRUCTION_LENGTH:
            raise ValueError(f"修订指令不能超过 {MAX_REVISION_INSTRUCTION_LENGTH} 个字符")
        return cleaned


class MinutesRevisionPreviewPayload(BaseModel):
    """局部修订合并并回填真值引用后的完整预览快照"""

    overview: MinutesOverview
    sections: list[MinutesSectionItem] = Field(default_factory=list)
    action_items: list[MinutesActionItem] = Field(default_factory=list)


class MinutesActiveRevisionResponse(BaseModel):
    """随纪要详情透出的当前活跃（或最近未清除失败）局部修订会话 DTO"""

    revision_id: str
    thread_id: str
    status: MinutesRevisionStatus
    stage: MinutesRevisionStage
    instruction: str
    change_summary: str | None = None
    patch: MinutesRevisionPatchPayload | None = None
    preview: MinutesRevisionPreviewPayload | None = None
    validation_warnings: list[str] = Field(default_factory=list)
    retry_count: int = 0
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None = None


class MeetingMinutesResponse(BaseModel):
    """会议纪要详情响应 DTO"""

    id: int
    meeting_id: int
    status: MinutesStatus
    generation_stage: MinutesGenerationStage | None = None
    source_material_ids: list[int]
    overview: MinutesOverview
    sections: list[MinutesSectionItem]
    action_items: list[MinutesActionItem]
    quality_report: MinutesQualityReport | None = None
    active_revision: MinutesActiveRevisionResponse | None = None
    error_message: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def build_citation_from_segment(
    segment: Mapping[str, Any],
    quote_max_chars: int = CITATION_QUOTE_MAX_CHARS,
) -> MinutesCitation:
    """根据数据库原子片段真值构造标准化原文引用快照"""
    raw_text = " ".join(str(segment["text"]).split())
    quote = (
        raw_text
        if len(raw_text) <= quote_max_chars
        else f"{raw_text[:quote_max_chars].rstrip()}…"
    )
    return MinutesCitation(
        segment_id=int(segment["segment_id"]),
        material_id=int(segment["material_id"]),
        filename=str(segment["filename"]),
        source_type=segment["source_type"],
        speaker=segment.get("speaker"),
        start_ms=segment.get("start_ms"),
        end_ms=segment.get("end_ms"),
        heading=segment.get("heading"),
        quote=quote,
    )


def normalize_stored_citations(raw_citations: Any) -> list[MinutesCitation]:
    """容错解析 JSONB 中持久化的引用列表（忽略损坏条目并按 segment_id 去重）"""
    if not isinstance(raw_citations, list):
        return []
    result: list[MinutesCitation] = []
    seen_ids: set[int] = set()
    for item in raw_citations:
        try:
            citation = (
                item
                if isinstance(item, MinutesCitation)
                else MinutesCitation.model_validate(item)
            )
        except Exception:
            continue
        if citation.segment_id in seen_ids:
            continue
        seen_ids.add(citation.segment_id)
        result.append(citation)
        if len(result) >= MAX_CITATIONS_PER_ITEM:
            break
    return result


def normalize_stored_key_decisions(raw_decisions: Any) -> list[MinutesKeyDecisionItem]:
    """向后兼容解析持久化关键结论（同时支持旧版 string[] 与新版结构化对象数组）"""
    if not isinstance(raw_decisions, list):
        return []
    items: list[MinutesKeyDecisionItem] = []
    for idx, entry in enumerate(raw_decisions):
        if isinstance(entry, str):
            text = entry.strip()
            if text:
                items.append(
                    MinutesKeyDecisionItem(
                        id=f"dec_legacy_{idx + 1}",
                        text=text,
                        citations=[],
                    )
                )
        elif isinstance(entry, Mapping):
            text = str(entry.get("text") or "").strip()
            if not text:
                continue
            raw_id = str(entry.get("id") or "").strip()
            items.append(
                MinutesKeyDecisionItem(
                    id=raw_id or f"dec_legacy_{idx + 1}",
                    text=text,
                    citations=normalize_stored_citations(entry.get("citations")),
                )
            )
    return items


def hydrate_citation_ids(
    citation_ids: list[int],
    valid_segment_map: Mapping[int, Mapping[str, Any]],
    max_items: int = MAX_CITATIONS_PER_ITEM,
) -> tuple[list[MinutesCitation], int]:
    """基于真值片段表过滤非法引用、去重截断并回填引用快照，同时返回剔除的非法 ID 数量"""
    hydrated: list[MinutesCitation] = []
    seen_ids: set[int] = set()
    invalid_count = 0

    for seg_id in citation_ids:
        if seg_id not in valid_segment_map:
            invalid_count += 1
            continue
        if seg_id in seen_ids:
            continue
        seen_ids.add(seg_id)
        if len(hydrated) < max_items:
            hydrated.append(build_citation_from_segment(valid_segment_map[seg_id]))

    return hydrated, invalid_count


# 归档待办元信息字段最大长度（与 action_items 表 VARCHAR(64) 对齐）
MAX_ACTION_META_LENGTH = 64


def _clamp_action_meta(value: str | None) -> str | None:
    """规整并截断 AI 自动生成的待办负责人或截止时间，确保不超过归档表 64 字符上限"""
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned[:MAX_ACTION_META_LENGTH]


def attach_stable_ids_with_index_map(
    generated: GeneratedMinutesPayload,
    valid_segment_map: Mapping[int, Mapping[str, Any]] | None = None,
) -> tuple[
    MinutesOverview,
    list[MinutesSectionItem],
    list[MinutesActionItem],
    int,
    dict[str, dict[int, str]],
]:
    """清洗 LLM 结构化输出、补齐稳定短标识并回填引用，同时返回各类型原始下标到稳定 ID 的映射"""
    segment_map = valid_segment_map or {}
    total_invalid = 0
    index_maps: dict[str, dict[int, str]] = {
        "key_decision": {},
        "section": {},
        "action_item": {},
    }

    decisions: list[MinutesKeyDecisionItem] = []
    for orig_idx, dec in enumerate(generated.overview.key_decisions):
        cleaned_text = dec.text.strip()
        if not cleaned_text:
            continue
        citations, invalid_cnt = hydrate_citation_ids(dec.citation_segment_ids, segment_map)
        total_invalid += invalid_cnt
        item_id = generate_decision_id()
        index_maps["key_decision"][orig_idx] = item_id
        decisions.append(
            MinutesKeyDecisionItem(
                id=item_id,
                text=cleaned_text,
                citations=citations,
            )
        )

    overview = MinutesOverview(
        summary=generated.overview.summary.strip(),
        key_decisions=decisions,
    )

    sections: list[MinutesSectionItem] = []
    for orig_idx, sec in enumerate(generated.sections):
        if not sec.title.strip() or not sec.detail.strip():
            continue
        citations, invalid_cnt = hydrate_citation_ids(sec.citation_segment_ids, segment_map)
        total_invalid += invalid_cnt
        item_id = generate_section_id()
        index_maps["section"][orig_idx] = item_id
        sections.append(
            MinutesSectionItem(
                id=item_id,
                title=sec.title.strip(),
                overview=sec.overview.strip(),
                detail=sec.detail.strip(),
                citations=citations,
            )
        )

    action_items: list[MinutesActionItem] = []
    for orig_idx, item in enumerate(generated.action_items):
        if not item.title.strip():
            continue
        citations, invalid_cnt = hydrate_citation_ids(item.citation_segment_ids, segment_map)
        total_invalid += invalid_cnt
        item_id = generate_action_item_id()
        index_maps["action_item"][orig_idx] = item_id
        action_items.append(
            MinutesActionItem(
                id=item_id,
                title=item.title.strip(),
                assignee=_clamp_action_meta(item.assignee),
                due_date=_clamp_action_meta(item.due_date),
                citations=citations,
            )
        )

    return overview, sections, action_items, total_invalid, index_maps


def attach_stable_ids(
    generated: GeneratedMinutesPayload,
    valid_segment_map: Mapping[int, Mapping[str, Any]] | None = None,
) -> tuple[MinutesOverview, list[MinutesSectionItem], list[MinutesActionItem], int]:
    """清洗 LLM 结构化输出、补齐稳定短标识并按真值片段表回填原文引用快照"""
    overview, sections, action_items, total_invalid, _ = attach_stable_ids_with_index_map(
        generated,
        valid_segment_map,
    )
    return overview, sections, action_items, total_invalid
