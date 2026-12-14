import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from langgraph.graph import END, START, StateGraph

from app.agents.minutes_graph.state import (
    CandidateSnapshot,
    GraphIssueRecord,
    MaterialSegmentContext,
    MeetingMeta,
    MinutesGraphState,
    StageTimingsDict,
)
from app.providers.llm import LLMProvider
from app.schemas.minutes import (
    CriticIssue,
    GeneratedMinutesPayload,
    MinutesActionItem,
    MinutesGenerationStage,
    MinutesOverview,
    MinutesQualityOutcome,
    MinutesQualityReport,
    MinutesSectionItem,
    MinutesStageTimings,
    attach_stable_ids,
)

logger = logging.getLogger(__name__)

# 默认双层 Critic 共享定向重写上限
DEFAULT_MAX_RETRIES = 2

# 阶段变更异步回调类型定义
StageChangeCallback = Callable[[MinutesGenerationStage], Awaitable[None]]

# 纪要生成系统提示词（约束结构层次、真实片段引用与严谨性）
MINUTES_SYSTEM_PROMPT = """你是一名专业的企业会议纪要整理专家。请根据提供的会议元信息与带 [S数字] 编号的原始资料（音视频逐字稿或 Markdown 笔记），输出严谨、结构清晰的中文会议纪要 JSON。

严格要求：
1. 必须严格遵循目标 JSON Schema，不得输出任何额外字段或 Markdown 围栏。
2. overview.summary：用 2~4 句话高度概括会议背景、主题与总体成果。
3. overview.key_decisions：提炼已拍板的决定或明确共识（对象数组，含 text 与 citation_segment_ids；若无明确决策可返回空数组）。
4. sections：按议题拆分会议内容，体现「先总览速读、后分块详述」的层次：
   - title：简明议题标题；
   - overview：1~2 句结论性速览，供上半部快速扫读；
   - detail：详细展开讨论脉络、方案权衡、关键依据与边界（可使用清晰的 Markdown 分段或列表，正文中不要夹杂 [S数字] 标记）；
   - citation_segment_ids：挑选 1~3 个最具代表性的原始片段数字 ID。
5. action_items：仅提取会议中明确提到的具体可执行待办事项；若未明确负责人或截止时间，对应字段填 null，严禁编造；若提供了会议开始时间且资料中提到“本周五/下周一”等相对日期，尽量换算为 YYYY-MM-DD，否则保留原时间表述；每条必须绑定 1~3 个支撑片段数字 ID。
6. 原文溯源硬约束：citation_segment_ids 中只能填写原始资料里真实出现过的 [S数字] 中的整数 ID（每条 1~3 个），严禁编造、猜测或顺推不存在的 ID。
7. 严禁虚构原始资料中未提及的事实、人名、数据或结论。"""

# 定向重写追加系统提示词（约束最小改动原则）
MINUTES_REWRITE_SYSTEM_PROMPT = (
    MINUTES_SYSTEM_PROMPT
    + "\n\n定向修正要求：\n"
    "你将收到上一轮生成的草稿 JSON 以及必须修复的结构化错误清单。\n"
    "请严格遵循最小改动原则：逐项修正错误清单中指出的问题，未报错的章节、关键结论、待办及其合法引用尽量原样保留，不要无故删减或重写。"
)

# LLM 语义审阅系统提示词（严格仅依据会议原始资料审查，不校验会议议程）
SEMANTIC_CRITIC_SYSTEM_PROMPT = """你是一名严谨的会议纪要质量审阅专家。请严格对照「会议原始资料（带 [S数字] 标记）」审阅「候选会议纪要 JSON」，输出符合目标 JSON Schema 的审阅结论。

审阅原则（必须严格遵守）：
1. 仅以提供的会议原始资料为唯一事实依据，绝对不要依据会议议程或外部猜测判定遗漏。
2. 仅检查以下三类问题：
   - material_omission：原始资料中实际重点讨论的重要议题、明确拍板的决定或明确指派的待办被纪要遗漏；
   - unsupported_claim：摘要、关键结论、分块详情或待办（特别是 assignee 负责人与 due_date 截止日期）出现原始资料未提及的编造内容；
   - citation_mismatch：条目绑定的合法 segment_id 对应的原文片段并不能支撑该条目的核心内容（张冠李戴）。
3. 严重级别划分：
   - error：明确遗漏重要结论/待办、存在事实或负责人/截止日期幻觉、或引用明显张冠李戴；
   - warning：轻微表述可优化但不影响事实准确性的提示。
4. 若存在任何 severity="error" 的问题，passed 必须为 false；若无任何 error（允许有 warning 或空列表），passed 必须为 true。
5. 每条 issue 的 target_type、target_index（数组 0-based 下标，overview 填 null）、message 与 suggestion 必须具体可执行。"""


@dataclass(slots=True)
class MinutesGraphOutput:
    """纪要双层自检图的最终交付结果"""

    overview: MinutesOverview
    sections: list[MinutesSectionItem]
    action_items: list[MinutesActionItem]
    quality_report: MinutesQualityReport
    final_stage: MinutesGenerationStage


def _format_timestamp_ms(ms: int | None) -> str:
    """将毫秒时间戳格式化为 MM:SS 展示文本"""
    if ms is None or ms < 0:
        return "00:00"
    total_seconds = ms // 1000
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def build_materials_only_prompt(segments: list[MaterialSegmentContext]) -> str:
    """将原子资料片段按资料分组并附带真实 [S{segment_id}] 编号拼接为纯资料上下文"""
    lines: list[str] = ["=== 会议原始资料（每条片段前的 [S数字] 为真实 segment_id）==="]

    grouped: dict[tuple[int, str, str], list[MaterialSegmentContext]] = defaultdict(list)
    for seg in segments:
        grouped[(seg["material_id"], seg["filename"], seg["source_type"])].append(seg)

    for (_, filename, source_type), items in grouped.items():
        sorted_items = sorted(items, key=lambda x: x["seq"])
        label = "音视频逐字稿" if source_type == "transcript" else "Markdown 资料"
        lines.append(f"\n### [{label}] {filename}")
        for seg in sorted_items:
            seg_id = seg["segment_id"]
            if source_type == "transcript":
                ts = _format_timestamp_ms(seg["start_ms"])
                speaker = seg["speaker"] or "未知说话人"
                lines.append(f"[S{seg_id} | {ts} | {speaker}] {seg['text']}")
            else:
                heading = (seg["heading"] or "").strip()
                if heading:
                    lines.append(f"[S{seg_id} | {heading}] {seg['text']}")
                else:
                    lines.append(f"[S{seg_id}] {seg['text']}")

    return "\n".join(lines).strip()


def build_minutes_user_prompt(
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
) -> str:
    """将会议元信息与带 [S{segment_id}] 标记的原始资料拼接为初稿生成输入上下文"""
    meta_lines = [
        f"会议主题：{meeting_meta['title']}",
        f"开始时间：{meeting_meta['start_time'] or '未填写'}",
        f"结束时间：{meeting_meta['end_time'] or '未填写'}",
        f"主持人：{meeting_meta['host'] or '未填写'}",
        f"参会人：{meeting_meta['participants'] or '未填写'}",
        f"会议议程：{meeting_meta['agenda'] or '未填写'}",
        "",
        build_materials_only_prompt(segments),
    ]
    return "\n".join(meta_lines).strip()


def _format_target_label(target_type: str, target_index: int | None) -> str:
    """格式化错误清单中的条目坐标文本"""
    if target_index is None:
        return target_type
    return f"{target_type}[{target_index}]"


def build_rewrite_user_prompt(
    meeting_meta: MeetingMeta,
    materials_prompt: str,
    previous_payload: GeneratedMinutesPayload,
    feedback_issues: list[GraphIssueRecord],
) -> str:
    """组装定向重写提示词：会议元信息与原始资料 + 上一轮草稿 JSON + 本轮错误清单"""
    issue_lines: list[str] = []
    for idx, issue in enumerate(feedback_issues, start=1):
        layer_label = "确定性硬校验失败" if issue["layer"] == "deterministic" else "语义审阅失败"
        coord = _format_target_label(issue["target_type"], issue["target_index"])
        entry = f"{idx}. [{layer_label}] {coord} ({issue['code']}): {issue['message']}"
        if issue["suggestion"]:
            entry += f"\n   修正要求：{issue['suggestion']}"
        issue_lines.append(entry)

    parts = [
        f"会议主题：{meeting_meta['title']}",
        f"开始时间：{meeting_meta['start_time'] or '未填写'}",
        f"结束时间：{meeting_meta['end_time'] or '未填写'}",
        f"主持人：{meeting_meta['host'] or '未填写'}",
        f"参会人：{meeting_meta['participants'] or '未填写'}",
        "",
        materials_prompt,
        "",
        "=== 上一轮候选草稿 JSON ===",
        previous_payload.model_dump_json(ensure_ascii=False, indent=2),
        "",
        "=== 必须修复的错误清单（仅针对以下条目定向修正，其余未报错内容尽量保持不变）===",
        "\n".join(issue_lines),
    ]
    return "\n".join(parts).strip()


def build_semantic_critic_user_prompt(
    materials_prompt: str,
    candidate_payload: GeneratedMinutesPayload,
) -> str:
    """组装语义审阅提示词（仅传会议原始资料与候选草稿，不包含会议议程）"""
    return (
        f"{materials_prompt}\n\n"
        "=== 候选会议纪要 JSON ===\n"
        f"{candidate_payload.model_dump_json(ensure_ascii=False, indent=2)}"
    )


def evaluate_deterministic_rules(
    payload: GeneratedMinutesPayload,
    valid_segment_ids: set[int],
) -> tuple[bool, bool, list[GraphIssueRecord]]:
    """执行零成本确定性硬校验，返回 (是否通过, 是否违反结构底线, 问题清单)"""
    issues: list[GraphIssueRecord] = []
    fatal_floor_violated = False

    summary = payload.overview.summary.strip()
    non_empty_decisions = [d for d in payload.overview.key_decisions if d.text.strip()]
    non_empty_sections = [s for s in payload.sections if s.title.strip() and s.detail.strip()]
    non_empty_actions = [a for a in payload.action_items if a.title.strip()]

    if not summary:
        fatal_floor_violated = True
        issues.append(
            GraphIssueRecord(
                layer="deterministic",
                severity="error",
                code="empty_summary",
                target_type="overview",
                target_index=None,
                message="主题摘要 overview.summary 不能为空",
                suggestion="请基于原始资料补充 2~4 句主题摘要。",
            )
        )

    if not non_empty_decisions and not non_empty_sections and not non_empty_actions:
        fatal_floor_violated = True
        issues.append(
            GraphIssueRecord(
                layer="deterministic",
                severity="error",
                code="empty_minutes_shell",
                target_type="overview",
                target_index=None,
                message="纪要缺少任何实质内容（关键结论、分块纪要与待办事项均为空）",
                suggestion="请至少根据原始资料整理出核心分块纪要、结论或待办事项。",
            )
        )

    def _check_citations(
        target_type: Literal["key_decision", "section", "action_item"],
        idx: int,
        citation_ids: list[int],
        label: str,
    ) -> None:
        invalid_ids = [sid for sid in citation_ids if sid not in valid_segment_ids]
        valid_ids = [sid for sid in citation_ids if sid in valid_segment_ids]
        if invalid_ids:
            issues.append(
                GraphIssueRecord(
                    layer="deterministic",
                    severity="error",
                    code="invalid_segment_id",
                    target_type=target_type,
                    target_index=idx,
                    message=f"{label} 引用了不存在或不属于本次资料的片段 ID: {invalid_ids}",
                    suggestion="请仅从原始资料中真实存在的 [S数字] 标记重新选择 1~3 个整数 ID；若原文无依据请删除该条目。",
                )
            )
        if valid_segment_ids and not valid_ids:
            issues.append(
                GraphIssueRecord(
                    layer="deterministic",
                    severity="error",
                    code="missing_citation",
                    target_type=target_type,
                    target_index=idx,
                    message=f"{label} 未绑定任何有效的原文片段 ID",
                    suggestion="请为该条目补充 1~3 个真实存在的支撑片段 ID；若原文无依据请删除该条目。",
                )
            )

    for idx, dec in enumerate(payload.overview.key_decisions):
        if not dec.text.strip():
            issues.append(
                GraphIssueRecord(
                    layer="deterministic",
                    severity="error",
                    code="empty_decision_text",
                    target_type="key_decision",
                    target_index=idx,
                    message=f"key_decisions[{idx}] 文本为空",
                    suggestion="请删除空白关键结论条目或补充完整内容。",
                )
            )
            continue
        _check_citations("key_decision", idx, dec.citation_segment_ids, f"关键结论 #{idx + 1}")

    for idx, sec in enumerate(payload.sections):
        if not sec.title.strip() or not sec.detail.strip():
            issues.append(
                GraphIssueRecord(
                    layer="deterministic",
                    severity="error",
                    code="invalid_section_fields",
                    target_type="section",
                    target_index=idx,
                    message=f"sections[{idx}] 缺少必填的 title 或 detail",
                    suggestion="请为该分块补全非空的议题标题与详细内容，或移除空分块。",
                )
            )
            continue
        _check_citations("section", idx, sec.citation_segment_ids, f"分块「{sec.title.strip()}」")

    for idx, item in enumerate(payload.action_items):
        if not item.title.strip():
            issues.append(
                GraphIssueRecord(
                    layer="deterministic",
                    severity="error",
                    code="empty_action_title",
                    target_type="action_item",
                    target_index=idx,
                    message=f"action_items[{idx}] 任务描述为空",
                    suggestion="请补全待办事项描述或删除该空条目。",
                )
            )
            continue
        _check_citations("action_item", idx, item.citation_segment_ids, f"待办「{item.title.strip()}」")

    deterministic_passed = not issues
    return deterministic_passed, fatal_floor_violated, issues


def _compute_candidate_score(
    *,
    deterministic_passed: bool,
    deterministic_issues: list[GraphIssueRecord],
    semantic_issues: list[GraphIssueRecord],
) -> int:
    """计算候选草稿的惩罚分（越低越好；未过硬校验的基础罚分 +100 确保其永不优于已过硬校验版本）"""
    if not deterministic_passed:
        det_errors = sum(1 for item in deterministic_issues if item["severity"] == "error")
        return 100 + det_errors * 10
    sem_errors = sum(1 for item in semantic_issues if item["severity"] == "error")
    sem_warnings = sum(1 for item in semantic_issues if item["severity"] == "warning")
    return sem_errors * 3 + sem_warnings


def _maybe_update_best_candidate(
    current_best: CandidateSnapshot | None,
    candidate: CandidateSnapshot,
    *,
    fatal_floor_violated: bool,
) -> CandidateSnapshot | None:
    """仅当候选满足结构底线且惩罚分不劣于当前最优时原地更新单槽最优快照"""
    if fatal_floor_violated:
        return current_best
    if current_best is None or candidate["score"] <= current_best["score"]:
        return candidate
    return current_best


def _resolve_target_id(
    issue: GraphIssueRecord,
    overview: MinutesOverview,
    sections: list[MinutesSectionItem],
    action_items: list[MinutesActionItem],
) -> str | None:
    """将图内部的条目下标坐标映射为落库后的稳定条目 ID"""
    idx = issue["target_index"]
    if idx is None or idx < 0:
        return None
    target_type = issue["target_type"]
    if target_type == "key_decision" and idx < len(overview.key_decisions):
        return overview.key_decisions[idx].id
    if target_type == "section" and idx < len(sections):
        return sections[idx].id
    if target_type == "action_item" and idx < len(action_items):
        return action_items[idx].id
    return None


def build_minutes_graph(
    llm_provider: LLMProvider,
    on_stage_change: StageChangeCallback | None = None,
):
    """构建带可验证原文溯源、双层 Critic 自检与防劣化择优的纪要生成 LangGraph"""

    async def _notify_stage(stage: MinutesGenerationStage) -> None:
        if on_stage_change is None:
            return
        try:
            await on_stage_change(stage)
        except Exception:
            logger.warning("更新纪要生成阶段失败 (stage=%s)", stage, exc_info=True)

    async def prepare_input_node(state: MinutesGraphState) -> MinutesGraphState:
        """构建真实片段真值表与带 [S{segment_id}] 编号的纯资料上下文"""
        await _notify_stage("PREPARING_INPUT")
        segments = state["segments"]
        valid_segment_map = {seg["segment_id"]: seg for seg in segments}
        materials_prompt = build_materials_only_prompt(segments)
        return {
            "valid_segment_map": valid_segment_map,
            "materials_prompt": materials_prompt,
            "max_retries": state.get("max_retries", DEFAULT_MAX_RETRIES),
            "retry_count": 0,
            "critic_rounds": 0,
            "started_monotonic": time.monotonic(),
            "stage_timings_ms": StageTimingsDict(
                generate_ms=0,
                deterministic_ms=0,
                llm_critic_ms=0,
            ),
            "self_consistency_corrected": False,
            "feedback_issues": [],
            "best_candidate": None,
        }

    async def generate_minutes_node(state: MinutesGraphState) -> MinutesGraphState:
        """首轮生成完整草稿，重试轮次基于上一轮草稿与结构化错误清单执行最小改动定向重写"""
        retry_count = state.get("retry_count", 0)
        await _notify_stage("GENERATING_DRAFT" if retry_count == 0 else "REWRITING_DRAFT")

        meeting_meta = state["meeting_meta"]
        materials_prompt = state["materials_prompt"]
        if retry_count == 0:
            system_prompt = MINUTES_SYSTEM_PROMPT
            user_prompt = build_minutes_user_prompt(meeting_meta, state["segments"])
        else:
            system_prompt = MINUTES_REWRITE_SYSTEM_PROMPT
            user_prompt = build_rewrite_user_prompt(
                meeting_meta=meeting_meta,
                materials_prompt=materials_prompt,
                previous_payload=state["current_payload"],
                feedback_issues=state.get("feedback_issues", []),
            )

        t0 = time.monotonic()
        generated = await llm_provider.generate_structured_minutes(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        timings = dict(state["stage_timings_ms"])
        timings["generate_ms"] = timings.get("generate_ms", 0) + elapsed_ms
        return {
            "current_payload": generated,
            "stage_timings_ms": StageTimingsDict(
                generate_ms=timings["generate_ms"],
                deterministic_ms=timings.get("deterministic_ms", 0),
                llm_critic_ms=timings.get("llm_critic_ms", 0),
            ),
        }

    async def deterministic_critic_node(state: MinutesGraphState) -> MinutesGraphState:
        """第一层确定性硬校验：0 LLM 成本校验底线结构、引用真伪归属、覆盖率与必填字段"""
        await _notify_stage("DETERMINISTIC_CHECKING")

        t0 = time.monotonic()
        valid_ids = set(state["valid_segment_map"].keys())
        det_passed, fatal_floor, det_issues = evaluate_deterministic_rules(
            state["current_payload"],
            valid_ids,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        timings = dict(state["stage_timings_ms"])
        timings["deterministic_ms"] = timings.get("deterministic_ms", 0) + elapsed_ms

        updates: MinutesGraphState = {
            "critic_rounds": state.get("critic_rounds", 0) + 1,
            "deterministic_passed": det_passed,
            "fatal_floor_violated": fatal_floor,
            "deterministic_issues": det_issues,
            "stage_timings_ms": StageTimingsDict(
                generate_ms=timings.get("generate_ms", 0),
                deterministic_ms=timings["deterministic_ms"],
                llm_critic_ms=timings.get("llm_critic_ms", 0),
            ),
        }

        if not det_passed:
            score = _compute_candidate_score(
                deterministic_passed=False,
                deterministic_issues=det_issues,
                semantic_issues=[],
            )
            snapshot = CandidateSnapshot(
                attempt=state.get("retry_count", 0),
                payload=state["current_payload"],
                score=score,
                deterministic_passed=False,
                semantic_passed=False,
                deterministic_issues=det_issues,
                semantic_issues=[],
            )
            updates["semantic_passed"] = False
            updates["semantic_issues"] = []
            updates["feedback_issues"] = det_issues
            updates["best_candidate"] = _maybe_update_best_candidate(
                state.get("best_candidate"),
                snapshot,
                fatal_floor_violated=fatal_floor,
            )

        return updates

    async def llm_critic_node(state: MinutesGraphState) -> MinutesGraphState:
        """第二层 LLM 语义审阅：仅依据会议资料检查遗漏、幻觉与引用对齐，并强制逻辑自洽修正"""
        await _notify_stage("SEMANTIC_REVIEWING")

        user_prompt = build_semantic_critic_user_prompt(
            materials_prompt=state["materials_prompt"],
            candidate_payload=state["current_payload"],
        )

        t0 = time.monotonic()
        review = await llm_provider.review_minutes_semantics(
            system_prompt=SEMANTIC_CRITIC_SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        semantic_issues: list[GraphIssueRecord] = [
            GraphIssueRecord(
                layer="semantic",
                severity=item.severity,
                code=item.code,
                target_type=item.target_type,
                target_index=item.target_index,
                message=item.message.strip(),
                suggestion=item.suggestion.strip(),
            )
            for item in review.issues
            if item.message.strip()
        ]

        has_errors = any(item["severity"] == "error" for item in semantic_issues)
        corrected = (review.passed and has_errors) or ((not review.passed) and (not has_errors))
        semantic_passed = not has_errors

        score = _compute_candidate_score(
            deterministic_passed=True,
            deterministic_issues=[],
            semantic_issues=semantic_issues,
        )
        snapshot = CandidateSnapshot(
            attempt=state.get("retry_count", 0),
            payload=state["current_payload"],
            score=score,
            deterministic_passed=True,
            semantic_passed=semantic_passed,
            deterministic_issues=[],
            semantic_issues=semantic_issues,
        )

        timings = dict(state["stage_timings_ms"])
        timings["llm_critic_ms"] = timings.get("llm_critic_ms", 0) + elapsed_ms

        return {
            "semantic_passed": semantic_passed,
            "semantic_issues": semantic_issues,
            "self_consistency_corrected": state.get("self_consistency_corrected", False)
            or corrected,
            "feedback_issues": [item for item in semantic_issues if item["severity"] == "error"],
            "best_candidate": _maybe_update_best_candidate(
                state.get("best_candidate"),
                snapshot,
                fatal_floor_violated=state.get("fatal_floor_violated", False),
            ),
            "stage_timings_ms": StageTimingsDict(
                generate_ms=timings.get("generate_ms", 0),
                deterministic_ms=timings.get("deterministic_ms", 0),
                llm_critic_ms=timings["llm_critic_ms"],
            ),
        }

    async def increment_retry_node(state: MinutesGraphState) -> MinutesGraphState:
        """纯状态递进节点：递增定向重写轮次计数"""
        return {"retry_count": state.get("retry_count", 0) + 1}

    async def finalize_node(state: MinutesGraphState) -> MinutesGraphState:
        """收口节点：择优采纳候选、校验底线、硬清洗非法引用并真值回填元数据与质量报告"""
        await _notify_stage("FINALIZING")

        retry_count = state.get("retry_count", 0)
        det_passed = state.get("deterministic_passed", False)
        sem_passed = state.get("semantic_passed", False)
        current_passed = det_passed and sem_passed

        if current_passed:
            exhausted = False
            selected_attempt = retry_count
            selected_payload = state["current_payload"]
            selected_det_passed = True
            selected_sem_passed = True
            selected_raw_issues = list(state.get("semantic_issues", []))
        else:
            exhausted = True
            best = state.get("best_candidate")
            if best is None:
                raise RuntimeError("纪要生成结果未满足基础结构要求，请重试")
            selected_attempt = best["attempt"]
            selected_payload = best["payload"]
            selected_det_passed = best["deterministic_passed"]
            selected_sem_passed = best["semantic_passed"]
            selected_raw_issues = list(best["deterministic_issues"]) + list(best["semantic_issues"])

        valid_segment_map = state["valid_segment_map"]
        overview, sections, action_items, sanitized_invalid = attach_stable_ids(
            selected_payload,
            valid_segment_map,
        )

        if not overview.summary or (
            not overview.key_decisions and not sections and not action_items
        ):
            raise RuntimeError("纪要生成结果未满足基础结构要求，请重试")

        report_issues: list[CriticIssue] = [
            CriticIssue(
                layer=item["layer"],
                severity=item["severity"],
                code=item["code"],
                target_type=item["target_type"],
                target_id=_resolve_target_id(item, overview, sections, action_items),
                message=item["message"],
            )
            for item in selected_raw_issues
        ]

        if sanitized_invalid > 0:
            report_issues.append(
                CriticIssue(
                    layer="deterministic",
                    severity="warning",
                    code="invalid_citation_stripped",
                    target_type="overview",
                    target_id=None,
                    message=f"已自动清理 {sanitized_invalid} 条无效原文引用，请结合原文复核",
                )
            )

        critic_passed = selected_det_passed and selected_sem_passed
        if critic_passed and not report_issues and sanitized_invalid == 0:
            outcome: MinutesQualityOutcome = (
                "COMPLETED_PASSED" if retry_count == 0 else "COMPLETED_AFTER_RETRY"
            )
            final_stage: MinutesGenerationStage = "COMPLETED"
        else:
            outcome = "COMPLETED_WITH_WARNINGS"
            final_stage = "COMPLETED_WITH_WARNINGS"

        timings = state["stage_timings_ms"]
        total_ms = int((time.monotonic() - state["started_monotonic"]) * 1000)

        quality_report = MinutesQualityReport(
            outcome=outcome,
            critic_rounds=state.get("critic_rounds", 1),
            retry_count=retry_count,
            critic_passed=critic_passed,
            deterministic_passed=selected_det_passed,
            semantic_passed=selected_sem_passed,
            exhausted=exhausted,
            selected_attempt=selected_attempt,
            sanitized_invalid_citations=sanitized_invalid,
            self_consistency_corrected=state.get("self_consistency_corrected", False),
            stage_timings_ms=MinutesStageTimings(
                generate_ms=timings.get("generate_ms", 0),
                deterministic_ms=timings.get("deterministic_ms", 0),
                llm_critic_ms=timings.get("llm_critic_ms", 0),
                total_ms=total_ms,
            ),
            issues=report_issues,
        )

        return {
            "overview": overview,
            "sections": sections,
            "action_items": action_items,
            "quality_report": quality_report,
            "final_stage": final_stage,
        }

    def route_after_deterministic(
        state: MinutesGraphState,
    ) -> Literal["llm_critic", "increment_retry", "finalize"]:
        """确定性校验后的纯函数路由：通过进语义审阅，失败按预算决定重写或兜底收口"""
        if state.get("deterministic_passed", False):
            return "llm_critic"
        if state.get("retry_count", 0) < state.get("max_retries", DEFAULT_MAX_RETRIES):
            return "increment_retry"
        return "finalize"

    def route_after_semantic(
        state: MinutesGraphState,
    ) -> Literal["increment_retry", "finalize"]:
        """语义审阅后的纯函数路由：无 error 直接收口，有 error 按预算决定重写或兜底收口"""
        if state.get("semantic_passed", False):
            return "finalize"
        if state.get("retry_count", 0) < state.get("max_retries", DEFAULT_MAX_RETRIES):
            return "increment_retry"
        return "finalize"

    builder = StateGraph(MinutesGraphState)
    builder.add_node("prepare_input", prepare_input_node)
    builder.add_node("generate_minutes", generate_minutes_node)
    builder.add_node("deterministic_critic", deterministic_critic_node)
    builder.add_node("llm_critic", llm_critic_node)
    builder.add_node("increment_retry", increment_retry_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "prepare_input")
    builder.add_edge("prepare_input", "generate_minutes")
    builder.add_edge("generate_minutes", "deterministic_critic")
    builder.add_conditional_edges(
        "deterministic_critic",
        route_after_deterministic,
        {
            "llm_critic": "llm_critic",
            "increment_retry": "increment_retry",
            "finalize": "finalize",
        },
    )
    builder.add_conditional_edges(
        "llm_critic",
        route_after_semantic,
        {
            "increment_retry": "increment_retry",
            "finalize": "finalize",
        },
    )
    builder.add_edge("increment_retry", "generate_minutes")
    builder.add_edge("finalize", END)
    return builder.compile()


async def invoke_minutes_graph(
    llm_provider: LLMProvider,
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    on_stage_change: StageChangeCallback | None = None,
) -> MinutesGraphOutput:
    """执行纪要双层自检图并返回带真值引用快照的纪要内容、质量报告与终态阶段"""
    graph = build_minutes_graph(llm_provider, on_stage_change=on_stage_change)
    result = await graph.ainvoke(
        {
            "meeting_meta": meeting_meta,
            "segments": segments,
            "max_retries": max_retries,
        }
    )
    return MinutesGraphOutput(
        overview=result["overview"],
        sections=result["sections"],
        action_items=result["action_items"],
        quality_report=result["quality_report"],
        final_stage=result["final_stage"],
    )
