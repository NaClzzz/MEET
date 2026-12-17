import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.agents.minutes_graph.graph import build_materials_only_prompt
from app.agents.minutes_graph.state import MaterialSegmentContext, MeetingMeta
from app.agents.minutes_revision_graph.patch_engine import (
    apply_revision_patch,
    evaluate_revision_patch,
)
from app.agents.minutes_revision_graph.state import (
    MinutesRevisionGraphState,
    RevisionCandidateSnapshot,
    RevisionValidationIssue,
)
from app.providers.llm import LLMProvider
from app.schemas.minutes import (
    MinutesRevisionPatchPayload,
    MinutesRevisionPreviewPayload,
    MinutesRevisionStage,
)

logger = logging.getLogger(__name__)

# 局部修订确定性校验默认最大定向重试次数
DEFAULT_REVISION_MAX_RETRIES = 2

# 局部修订阶段变更异步回调类型
RevisionStageCallback = Callable[[MinutesRevisionStage], Awaitable[None]]

# 局部修订系统提示词（按稳定 ID 寻址最小局部变更，严禁编造 ID 与事实）
MINUTES_REVISION_SYSTEM_PROMPT = """你是一名精准、克制的会议纪要局部修订专家。请根据「会议元信息」「当前纪要草稿（每条均带稳定 ID）」「带 [S数字] 编号的会议原始资料」与「用户修订指令」，输出严格符合目标 JSON Schema 的局部修订 Patch。

核心约束：
1. 仅输出受用户指令影响的最小局部变更（增/改/删），未提及的摘要、关键结论、分块与待办不要出现在 Patch 中。
2. 严格按稳定 ID 寻址：
   - update / delete 操作必须填写当前草稿中真实存在的 target_id（dec_* / sec_* / act_*），严禁编造 ID，同一 target_id 不得重复出现；
   - add 操作必须将 target_id 设为 null。
3. 字段语义规则：
   - summary_update：仅当需要修改总览摘要时填写非空文本，否则填 null；
   - sections_ops.update：title / overview / detail 填 null 表示保持原值，填写非空字符串表示覆写（overview 填 "" 表示清空概述）；
   - action_items_ops.add / update：必须完整提供该条待办的 title（非空）、assignee（可 null）与 due_date（可 null）；严禁凭空编造未在资料或指令中提及的负责人或时间；
   - delete 操作只需填 op="delete" 与 target_id，其余字段全部填 null。
4. 原文引用规则：
   - citation_segment_ids 仅允许填写原始资料中真实存在的 [S数字] 整数 ID（每条 1~3 个），严禁编造；
   - add 操作在原始资料存在片段时必须提供 1~3 个真实 [S数字] 整数 ID；
   - update 操作若无需更换引用，请将 citation_segment_ids 设为 null（系统会自动完整保留原条目引用快照）。
5. change_summary：用 1 句简洁中文概括本次具体改了哪些内容（不超过 80 字）。
6. 严禁输出任何 Markdown 代码块围栏或额外字段。"""

# 局部修订定向重试追加提示词
MINUTES_REVISION_RETRY_SYSTEM_PROMPT = (
    MINUTES_REVISION_SYSTEM_PROMPT
    + "\n\n定向修正要求：\n"
    "上一轮输出的局部 Patch 未通过确定性校验。请对照结构化错误清单仅修复报错项，保持用户原始修订意图不变。"
)


@dataclass(slots=True)
class MinutesRevisionPauseOutput:
    """局部修订 HITL 图首次执行至 interrupt() 挂起后的交付结构"""

    change_summary: str
    patch: MinutesRevisionPatchPayload
    preview: MinutesRevisionPreviewPayload
    validation_warnings: list[str]
    retry_count: int


@dataclass(slots=True)
class MinutesRevisionResumeOutput:
    """局部修订 HITL 图经 Command(resume=...) 恢复结束后的交付结构"""

    applied: bool
    final_draft: MinutesRevisionPreviewPayload | None


def _format_draft_for_prompt(base_draft: Mapping[str, Any]) -> str:
    """将当前草稿精简序列化为带稳定 ID 与引用片段 ID 的紧凑 JSON，供模型精准寻址"""
    overview = base_draft.get("overview") or {}
    compact = {
        "overview": {
            "summary": str(overview.get("summary") or ""),
            "key_decisions": [
                {
                    "id": item.get("id"),
                    "text": item.get("text"),
                    "citation_segment_ids": [
                        c.get("segment_id") for c in (item.get("citations") or [])
                    ],
                }
                for item in (overview.get("key_decisions") or [])
            ],
        },
        "sections": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "overview": item.get("overview"),
                "detail": item.get("detail"),
                "citation_segment_ids": [
                    c.get("segment_id") for c in (item.get("citations") or [])
                ],
            }
            for item in (base_draft.get("sections") or [])
        ],
        "action_items": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "assignee": item.get("assignee"),
                "due_date": item.get("due_date"),
                "citation_segment_ids": [
                    c.get("segment_id") for c in (item.get("citations") or [])
                ],
            }
            for item in (base_draft.get("action_items") or [])
        ],
    }
    return json.dumps(compact, ensure_ascii=False, indent=2)


def build_revision_user_prompt(
    *,
    meeting_meta: MeetingMeta,
    base_draft: Mapping[str, Any],
    materials_prompt: str,
    instruction: str,
) -> str:
    """组装首轮局部修订用户输入上下文"""
    parts = [
        "=== 会议基础元信息 ===",
        f"会议主题：{meeting_meta['title']}",
        f"开始时间：{meeting_meta['start_time'] or '未填写'}",
        f"结束时间：{meeting_meta['end_time'] or '未填写'}",
        f"主持人：{meeting_meta['host'] or '未填写'}",
        f"参会人：{meeting_meta['participants'] or '未填写'}",
        "",
        "=== 当前纪要草稿（请严格使用其中的稳定 ID 寻址）===",
        _format_draft_for_prompt(base_draft),
        "",
        materials_prompt,
        "",
        "=== 用户修订指令 ===",
        instruction.strip(),
    ]
    return "\n".join(parts).strip()


def build_revision_retry_user_prompt(
    *,
    meeting_meta: MeetingMeta,
    base_draft: Mapping[str, Any],
    materials_prompt: str,
    instruction: str,
    previous_patch: Mapping[str, Any],
    feedback_issues: list[RevisionValidationIssue],
) -> str:
    """组装局部修订定向重试输入：原始上下文 + 上一轮 Patch + 确定性校验错误清单"""
    base_text = build_revision_user_prompt(
        meeting_meta=meeting_meta,
        base_draft=base_draft,
        materials_prompt=materials_prompt,
        instruction=instruction,
    )
    issue_lines: list[str] = []
    for idx, item in enumerate(feedback_issues, start=1):
        coord = f"{item['target_type']}[{item['target_id']}]" if item["target_id"] else item["target_type"]
        line = f"{idx}. [{item['code']}] {coord}: {item['message']}"
        if item["suggestion"]:
            line += f"\n   修正要求：{item['suggestion']}"
        issue_lines.append(line)

    parts = [
        base_text,
        "",
        "=== 上一轮候选 Patch JSON ===",
        json.dumps(previous_patch, ensure_ascii=False, indent=2),
        "",
        "=== 确定性校验错误清单（请逐项修复）===",
        "\n".join(issue_lines),
    ]
    return "\n".join(parts).strip()


def _maybe_update_best_revision_candidate(
    current_best: RevisionCandidateSnapshot | None,
    candidate: RevisionCandidateSnapshot,
) -> RevisionCandidateSnapshot | None:
    """仅保留满足结构/ID 底线的最优候选（惩罚分更低或同分较新者胜出）"""
    if candidate["has_structural_error"]:
        return current_best
    if current_best is None or candidate["score"] <= current_best["score"]:
        return candidate
    return current_best


def build_minutes_revision_graph(
    llm_provider: LLMProvider | None,
    checkpointer: BaseCheckpointSaver[Any],
    on_stage_change: RevisionStageCallback | None = None,
):
    """构建带确定性引用硬校验与 interrupt()/Command(resume=...) 的纪要局部修订 HITL LangGraph"""

    async def _notify_stage(stage: MinutesRevisionStage) -> None:
        if on_stage_change is None:
            return
        try:
            await on_stage_change(stage)
        except Exception:
            logger.warning("更新纪要局部修订阶段失败 (stage=%s)", stage, exc_info=True)

    async def prepare_revision_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """构建带字符串键的片段真值表与纯资料上下文，确保状态完全可序列化"""
        await _notify_stage("PREPARING_REVISION")
        segments = state.get("segments", [])
        valid_segment_map = {str(seg["segment_id"]): seg for seg in segments}
        materials_prompt = (
            build_materials_only_prompt(segments)
            if segments
            else "=== 会议原始资料 ===\n（当前无现存原始资料片段）"
        )
        return {
            "valid_segment_map": valid_segment_map,
            "materials_prompt": materials_prompt,
            "max_retries": state.get("max_retries", DEFAULT_REVISION_MAX_RETRIES),
            "retry_count": 0,
            "feedback_issues": [],
            "best_candidate": None,
            "validation_warnings": [],
        }

    async def generate_patch_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """首轮或定向重试调用 LLM 生成局部修订 Patch"""
        if llm_provider is None:
            raise RuntimeError("局部修订图缺少 LLMProvider 实例")
        await _notify_stage("GENERATING_PATCH")
        retry_count = state.get("retry_count", 0)
        if retry_count == 0:
            system_prompt = MINUTES_REVISION_SYSTEM_PROMPT
            user_prompt = build_revision_user_prompt(
                meeting_meta=state["meeting_meta"],
                base_draft=state["base_draft"],
                materials_prompt=state["materials_prompt"],
                instruction=state["instruction"],
            )
        else:
            system_prompt = MINUTES_REVISION_RETRY_SYSTEM_PROMPT
            user_prompt = build_revision_retry_user_prompt(
                meeting_meta=state["meeting_meta"],
                base_draft=state["base_draft"],
                materials_prompt=state["materials_prompt"],
                instruction=state["instruction"],
                previous_patch=state["current_patch"],
                feedback_issues=state.get("feedback_issues", []),
            )

        patch = await llm_provider.generate_minutes_revision_patch(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        return {"current_patch": patch.model_dump()}

    async def deterministic_check_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """零 LLM 成本确定性硬校验：核验目标 ID、非空变更、结构底线与引用真值"""
        await _notify_stage("DETERMINISTIC_CHECKING")
        patch = MinutesRevisionPatchPayload.model_validate(state["current_patch"])
        passed, has_struct_err, issues, score = evaluate_revision_patch(
            base_draft=state["base_draft"],
            patch=patch,
            valid_segment_map=state.get("valid_segment_map", {}),
            existing_snapshots=state.get("existing_snapshots", {}),
        )
        cite_err_count = sum(1 for item in issues if item["category"] == "citation")
        snapshot = RevisionCandidateSnapshot(
            attempt=state.get("retry_count", 0),
            patch=patch.model_dump(),
            score=score,
            has_structural_error=has_struct_err,
            citation_error_count=cite_err_count,
            issues=issues,
        )
        return {
            "validation_passed": passed,
            "feedback_issues": issues,
            "best_candidate": _maybe_update_best_revision_candidate(
                state.get("best_candidate"),
                snapshot,
            ),
        }

    async def increment_retry_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """递增定向重试计数"""
        return {"retry_count": state.get("retry_count", 0) + 1}

    async def build_preview_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """择优采纳合法 Patch、硬清洗残留非法引用并构建待确认预览快照"""
        await _notify_stage("BUILDING_PREVIEW")
        if state.get("validation_passed", False):
            selected_patch_dict = state["current_patch"]
            selected_issues: list[RevisionValidationIssue] = []
        else:
            best = state.get("best_candidate")
            if best is None:
                raise RuntimeError("局部修订未能生成符合结构要求的变更方案，请调整指令后重试")
            selected_patch_dict = best["patch"]
            selected_issues = list(best["issues"])

        patch = MinutesRevisionPatchPayload.model_validate(selected_patch_dict)
        preview_dict, _, warnings = apply_revision_patch(
            base_draft=state["base_draft"],
            patch=patch,
            valid_segment_map=state.get("valid_segment_map", {}),
            existing_snapshots=state.get("existing_snapshots", {}),
            assign_new_ids=True,
        )
        if any(item["code"] == "missing_citation" for item in selected_issues):
            warnings.append("部分新增或修改条目未匹配到有效原文引用，请结合原文复核")

        change_summary = (patch.change_summary or "").strip() or "已按指令生成局部修订提案"
        return {
            "selected_patch": patch.model_dump(),
            "preview_draft": preview_dict,
            "change_summary": change_summary,
            "validation_warnings": warnings,
        }

    async def human_review_node(
        state: MinutesRevisionGraphState,
    ) -> Command[Literal["apply_patch", "cancel_revision"]]:
        """纯 HITL 挂起节点：通过 interrupt() 挂起等待人工决策，无任何前置副作用"""
        resume_payload = interrupt(
            {
                "change_summary": state.get("change_summary", ""),
                "retry_count": state.get("retry_count", 0),
                "validation_warnings": state.get("validation_warnings", []),
            }
        )
        raw_decision = (
            resume_payload.get("decision")
            if isinstance(resume_payload, Mapping)
            else resume_payload
        )
        if raw_decision == "accept":
            return Command(goto="apply_patch", update={"review_decision": "accept"})
        if raw_decision == "reject":
            return Command(goto="cancel_revision", update={"review_decision": "reject"})
        raise ValueError(f"不支持的人工审阅决策: {raw_decision!r}")

    async def apply_patch_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """确认应用收口节点：交付待落库的最终草稿快照"""
        return {
            "applied": True,
            "final_draft": state["preview_draft"],
        }

    async def cancel_revision_node(
        state: MinutesRevisionGraphState,
    ) -> MinutesRevisionGraphState:
        """放弃修订收口节点：标记未应用且不交付新草稿"""
        _ = state
        return {
            "applied": False,
            "final_draft": None,
        }

    def route_after_check(
        state: MinutesRevisionGraphState,
    ) -> Literal["build_preview", "increment_retry"]:
        """确定性校验后的纯函数路由：通过或重试耗尽进入预览收口，否则继续定向重试"""
        if state.get("validation_passed", False):
            return "build_preview"
        if state.get("retry_count", 0) < state.get("max_retries", DEFAULT_REVISION_MAX_RETRIES):
            return "increment_retry"
        return "build_preview"

    builder = StateGraph(MinutesRevisionGraphState)
    builder.add_node("prepare_revision", prepare_revision_node)
    builder.add_node("generate_patch", generate_patch_node)
    builder.add_node("deterministic_check", deterministic_check_node)
    builder.add_node("increment_retry", increment_retry_node)
    builder.add_node("build_preview", build_preview_node)
    builder.add_node("human_review", human_review_node)
    builder.add_node("apply_patch", apply_patch_node)
    builder.add_node("cancel_revision", cancel_revision_node)

    builder.add_edge(START, "prepare_revision")
    builder.add_edge("prepare_revision", "generate_patch")
    builder.add_edge("generate_patch", "deterministic_check")
    builder.add_conditional_edges(
        "deterministic_check",
        route_after_check,
        {
            "build_preview": "build_preview",
            "increment_retry": "increment_retry",
        },
    )
    builder.add_edge("increment_retry", "generate_patch")
    builder.add_edge("build_preview", "human_review")
    builder.add_edge("apply_patch", END)
    builder.add_edge("cancel_revision", END)

    return builder.compile(checkpointer=checkpointer)


async def start_minutes_revision_graph(
    *,
    llm_provider: LLMProvider,
    checkpointer: BaseCheckpointSaver[Any],
    thread_id: str,
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
    base_draft: Mapping[str, Any],
    existing_snapshots: Mapping[int, Mapping[str, Any]],
    instruction: str,
    max_retries: int = DEFAULT_REVISION_MAX_RETRIES,
    on_stage_change: RevisionStageCallback | None = None,
) -> MinutesRevisionPauseOutput:
    """运行局部修订 HITL 图直至 human_review 的 interrupt() 挂起，并返回预览快照"""
    graph = build_minutes_revision_graph(
        llm_provider=llm_provider,
        checkpointer=checkpointer,
        on_stage_change=on_stage_change,
    )
    config = {"configurable": {"thread_id": thread_id}}
    result = await graph.ainvoke(
        {
            "meeting_meta": meeting_meta,
            "segments": segments,
            "base_draft": dict(base_draft),
            "existing_snapshots": {str(k): dict(v) for k, v in existing_snapshots.items()},
            "instruction": instruction,
            "max_retries": max_retries,
        },
        config=cast(Any, config),
    )

    if "__interrupt__" not in result or not result["__interrupt__"]:
        raise RuntimeError("局部修订工作流未能按预期挂起等待确认")

    return MinutesRevisionPauseOutput(
        change_summary=str(result.get("change_summary") or "已按指令生成局部修订提案"),
        patch=MinutesRevisionPatchPayload.model_validate(result["selected_patch"]),
        preview=MinutesRevisionPreviewPayload.model_validate(result["preview_draft"]),
        validation_warnings=list(result.get("validation_warnings") or []),
        retry_count=int(result.get("retry_count", 0)),
    )


async def has_pending_revision_interrupt(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    thread_id: str,
) -> bool:
    """检查指定 thread_id 在 Checkpointer 中是否存在待恢复的 HITL interrupt 状态"""
    graph = build_minutes_revision_graph(llm_provider=None, checkpointer=checkpointer)
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(cast(Any, config))
    if snapshot is None:
        return False
    if getattr(snapshot, "interrupts", None):
        return True
    tasks = getattr(snapshot, "tasks", None) or ()
    return any(getattr(task, "interrupts", None) for task in tasks)


async def resume_minutes_revision_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    thread_id: str,
    decision: Literal["accept", "reject"],
) -> MinutesRevisionResumeOutput:
    """通过 Command(resume=...) 恢复挂起的局部修订 HITL 图至终态"""
    graph = build_minutes_revision_graph(llm_provider=None, checkpointer=checkpointer)
    config = {"configurable": {"thread_id": thread_id}}
    result = await graph.ainvoke(
        Command(resume={"decision": decision}),
        config=cast(Any, config),
    )
    applied = bool(result.get("applied", False))
    final_draft_raw = result.get("final_draft")
    final_draft = (
        MinutesRevisionPreviewPayload.model_validate(final_draft_raw)
        if applied and final_draft_raw is not None
        else None
    )
    return MinutesRevisionResumeOutput(applied=applied, final_draft=final_draft)
