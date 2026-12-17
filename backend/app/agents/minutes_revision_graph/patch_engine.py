from collections.abc import Mapping
from copy import deepcopy
from typing import Any, Literal

from app.agents.minutes_revision_graph.state import RevisionValidationIssue
from app.schemas.minutes import (
    MAX_CITATIONS_PER_ITEM,
    MinutesActionItem,
    MinutesCitation,
    MinutesKeyDecisionItem,
    MinutesOverview,
    MinutesRevisionPatchPayload,
    MinutesRevisionPreviewPayload,
    MinutesSectionItem,
    _clamp_action_meta,
    build_citation_from_segment,
    generate_action_item_id,
    generate_decision_id,
    generate_section_id,
    normalize_stored_citations,
)


def _normalize_optional_str(value: str | None) -> str | None:
    """将可选字符串规整为去首尾空白后的文本或 None"""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _resolve_citations_from_ids(
    citation_ids: list[int],
    valid_segment_map: Mapping[str, Mapping[str, Any]],
    existing_snapshots: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """按会议现存片段优先、历史引用快照兜底的顺序回填引用，并统计非法 ID 数量"""
    resolved: list[dict[str, Any]] = []
    seen: set[int] = set()
    invalid_count = 0

    for seg_id in citation_ids:
        key = str(seg_id)
        if key in valid_segment_map:
            if seg_id in seen:
                continue
            seen.add(seg_id)
            if len(resolved) < MAX_CITATIONS_PER_ITEM:
                resolved.append(
                    build_citation_from_segment(valid_segment_map[key]).model_dump()
                )
        elif key in existing_snapshots:
            if seg_id in seen:
                continue
            seen.add(seg_id)
            if len(resolved) < MAX_CITATIONS_PER_ITEM:
                resolved.append(dict(existing_snapshots[key]))
        else:
            invalid_count += 1

    return resolved, invalid_count


def _extract_citation_dicts(raw_citations: Any) -> list[dict[str, Any]]:
    """将草稿中已有引用规范化为标准字典列表"""
    return [item.model_dump() for item in normalize_stored_citations(raw_citations)]


def _extract_item_snapshot_map(item: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """提取单条既有条目自身拥有的引用快照映射（按 str(segment_id) 索引），防止跨条目借用已删资料快照"""
    return {
        str(cite["segment_id"]): cite
        for cite in _extract_citation_dicts(item.get("citations"))
    }


def apply_revision_patch(
    base_draft: Mapping[str, Any],
    patch: MinutesRevisionPatchPayload,
    valid_segment_map: Mapping[str, Mapping[str, Any]],
    existing_snapshots: Mapping[str, Mapping[str, Any]],
    *,
    assign_new_ids: bool = True,
) -> tuple[dict[str, Any], int, list[str]]:
    """按稳定 ID 合并局部修订 Patch 至基础草稿，返回 (预览草稿字典, 清洗非法引用数, 非阻断提示)"""
    overview_raw = dict(base_draft.get("overview") or {})
    summary = str(overview_raw.get("summary") or "").strip()
    if patch.summary_update is not None:
        summary = patch.summary_update.strip()

    decisions_list = [deepcopy(item) for item in (overview_raw.get("key_decisions") or [])]
    sections_list = [deepcopy(item) for item in (base_draft.get("sections") or [])]
    actions_list = [deepcopy(item) for item in (base_draft.get("action_items") or [])]

    total_invalid_citations = 0
    warnings: list[str] = []

    # 1. 处理关键结论 增/改/删
    decision_by_id = {str(item["id"]): item for item in decisions_list if item.get("id")}
    deleted_decision_ids: set[str] = set()
    added_decisions: list[dict[str, Any]] = []
    for idx, op in enumerate(patch.key_decisions_ops):
        if op.op == "delete" and op.target_id:
            deleted_decision_ids.add(op.target_id.strip())
        elif op.op == "update" and op.target_id and op.target_id.strip() in decision_by_id:
            target = decision_by_id[op.target_id.strip()]
            if op.text is not None:
                target["text"] = op.text.strip()
            if op.citation_segment_ids is not None:
                cites, invalid_cnt = _resolve_citations_from_ids(
                    op.citation_segment_ids, valid_segment_map, _extract_item_snapshot_map(target)
                )
                total_invalid_citations += invalid_cnt
                target["citations"] = cites
            else:
                target["citations"] = _extract_citation_dicts(target.get("citations"))
        elif op.op == "add":
            # 新增条目严禁借用已删资料历史快照，仅允许引用现存资料片段
            cites, invalid_cnt = _resolve_citations_from_ids(
                op.citation_segment_ids or [], valid_segment_map, {}
            )
            total_invalid_citations += invalid_cnt
            added_decisions.append(
                {
                    "id": generate_decision_id() if assign_new_ids else f"dec_preview_{idx + 1}",
                    "text": (op.text or "").strip(),
                    "citations": cites,
                }
            )

    next_decisions = [
        item for item in decisions_list if str(item.get("id")) not in deleted_decision_ids
    ] + added_decisions

    # 2. 处理分块纪要 增/改/删
    section_by_id = {str(item["id"]): item for item in sections_list if item.get("id")}
    deleted_section_ids: set[str] = set()
    added_sections: list[dict[str, Any]] = []
    for idx, op in enumerate(patch.sections_ops):
        if op.op == "delete" and op.target_id:
            deleted_section_ids.add(op.target_id.strip())
        elif op.op == "update" and op.target_id and op.target_id.strip() in section_by_id:
            target = section_by_id[op.target_id.strip()]
            if op.title is not None:
                target["title"] = op.title.strip()
            if op.overview is not None:
                target["overview"] = op.overview.strip()
            if op.detail is not None:
                target["detail"] = op.detail.strip()
            if op.citation_segment_ids is not None:
                cites, invalid_cnt = _resolve_citations_from_ids(
                    op.citation_segment_ids, valid_segment_map, _extract_item_snapshot_map(target)
                )
                total_invalid_citations += invalid_cnt
                target["citations"] = cites
            else:
                target["citations"] = _extract_citation_dicts(target.get("citations"))
        elif op.op == "add":
            # 新增分块严禁借用已删资料历史快照，仅允许引用现存资料片段
            cites, invalid_cnt = _resolve_citations_from_ids(
                op.citation_segment_ids or [], valid_segment_map, {}
            )
            total_invalid_citations += invalid_cnt
            added_sections.append(
                {
                    "id": generate_section_id() if assign_new_ids else f"sec_preview_{idx + 1}",
                    "title": (op.title or "").strip(),
                    "overview": (op.overview or "").strip(),
                    "detail": (op.detail or "").strip(),
                    "citations": cites,
                }
            )

    next_sections = [
        item for item in sections_list if str(item.get("id")) not in deleted_section_ids
    ] + added_sections

    # 3. 处理待办事项 增/改/删
    action_by_id = {str(item["id"]): item for item in actions_list if item.get("id")}
    deleted_action_ids: set[str] = set()
    added_actions: list[dict[str, Any]] = []
    for idx, op in enumerate(patch.action_items_ops):
        if op.op == "delete" and op.target_id:
            deleted_action_ids.add(op.target_id.strip())
        elif op.op == "update" and op.target_id and op.target_id.strip() in action_by_id:
            target = action_by_id[op.target_id.strip()]
            if op.title is not None:
                target["title"] = op.title.strip()
            target["assignee"] = _clamp_action_meta(op.assignee)
            target["due_date"] = _clamp_action_meta(op.due_date)
            if op.citation_segment_ids is not None:
                cites, invalid_cnt = _resolve_citations_from_ids(
                    op.citation_segment_ids, valid_segment_map, _extract_item_snapshot_map(target)
                )
                total_invalid_citations += invalid_cnt
                target["citations"] = cites
            else:
                target["citations"] = _extract_citation_dicts(target.get("citations"))
        elif op.op == "add":
            # 新增待办严禁借用已删资料历史快照，仅允许引用现存资料片段
            cites, invalid_cnt = _resolve_citations_from_ids(
                op.citation_segment_ids or [], valid_segment_map, {}
            )
            total_invalid_citations += invalid_cnt
            added_actions.append(
                {
                    "id": generate_action_item_id() if assign_new_ids else f"act_preview_{idx + 1}",
                    "title": (op.title or "").strip(),
                    "assignee": _clamp_action_meta(op.assignee),
                    "due_date": _clamp_action_meta(op.due_date),
                    "citations": cites,
                }
            )

    next_actions = [
        item for item in actions_list if str(item.get("id")) not in deleted_action_ids
    ] + added_actions

    preview_model = MinutesRevisionPreviewPayload(
        overview=MinutesOverview(
            summary=summary,
            key_decisions=[
                MinutesKeyDecisionItem(
                    id=str(item["id"]),
                    text=str(item["text"]),
                    citations=[MinutesCitation.model_validate(c) for c in item.get("citations", [])],
                )
                for item in next_decisions
            ],
        ),
        sections=[
            MinutesSectionItem(
                id=str(item["id"]),
                title=str(item["title"]),
                overview=str(item.get("overview") or ""),
                detail=str(item["detail"]),
                citations=[MinutesCitation.model_validate(c) for c in item.get("citations", [])],
            )
            for item in next_sections
        ],
        action_items=[
            MinutesActionItem(
                id=str(item["id"]),
                title=str(item["title"]),
                assignee=_normalize_optional_str(item.get("assignee")),
                due_date=_normalize_optional_str(item.get("due_date")),
                citations=[MinutesCitation.model_validate(c) for c in item.get("citations", [])],
            )
            for item in next_actions
        ],
    )

    if total_invalid_citations > 0:
        warnings.append(
            f"本次局部修订已自动清理 {total_invalid_citations} 条无效原文引用，请结合左侧 Diff 与原文复核"
        )

    return preview_model.model_dump(), total_invalid_citations, warnings


def _canonicalize_draft_for_diff(draft: Mapping[str, Any]) -> dict[str, Any]:
    """将草稿标准化为可稳定判等的字典结构，用于检测局部 Patch 是否产生实质变化"""
    overview = draft.get("overview") or {}
    return {
        "summary": str(overview.get("summary") or "").strip(),
        "key_decisions": [
            {
                "id": str(item.get("id") or ""),
                "text": str(item.get("text") or "").strip(),
                "citation_ids": [
                    int(c["segment_id"]) for c in (item.get("citations") or []) if isinstance(c, Mapping)
                ],
            }
            for item in (overview.get("key_decisions") or [])
        ],
        "sections": [
            {
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or "").strip(),
                "overview": str(item.get("overview") or "").strip(),
                "detail": str(item.get("detail") or "").strip(),
                "citation_ids": [
                    int(c["segment_id"]) for c in (item.get("citations") or []) if isinstance(c, Mapping)
                ],
            }
            for item in (draft.get("sections") or [])
        ],
        "action_items": [
            {
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or "").strip(),
                "assignee": _normalize_optional_str(item.get("assignee")),
                "due_date": _normalize_optional_str(item.get("due_date")),
                "citation_ids": [
                    int(c["segment_id"]) for c in (item.get("citations") or []) if isinstance(c, Mapping)
                ],
            }
            for item in (draft.get("action_items") or [])
        ],
    }


def evaluate_revision_patch(
    base_draft: Mapping[str, Any],
    patch: MinutesRevisionPatchPayload,
    valid_segment_map: Mapping[str, Mapping[str, Any]],
    existing_snapshots: Mapping[str, Mapping[str, Any]],
) -> tuple[bool, bool, list[RevisionValidationIssue], int]:
    """执行零 LLM 成本局部 Patch 确定性硬校验，返回 (是否完全通过, 是否含结构底线错, 错误清单, 惩罚分)"""
    issues: list[RevisionValidationIssue] = []

    def _add_issue(
        *,
        code: str,
        category: Literal["structure", "citation"],
        target_type: Literal["overview", "key_decision", "section", "action_item"],
        target_id: str | None,
        message: str,
        suggestion: str,
    ) -> None:
        issues.append(
            RevisionValidationIssue(
                code=code,
                severity="error",
                category=category,
                target_type=target_type,
                target_id=target_id,
                message=message,
                suggestion=suggestion,
            )
        )

    has_any_op = (
        patch.summary_update is not None
        or bool(patch.key_decisions_ops)
        or bool(patch.sections_ops)
        or bool(patch.action_items_ops)
    )
    if not has_any_op:
        _add_issue(
            code="empty_patch",
            category="structure",
            target_type="overview",
            target_id=None,
            message="局部修订 Patch 未包含任何修改操作",
            suggestion="请严格根据用户指令输出至少 1 项摘要修改或关键结论/分块/待办的增删改操作。",
        )

    if patch.summary_update is not None and not patch.summary_update.strip():
        _add_issue(
            code="empty_summary",
            category="structure",
            target_type="overview",
            target_id=None,
            message="summary_update 不能为空字符串",
            suggestion="若无需修改摘要请填 null；若需修改请提供非空主题摘要。",
        )

    _ = existing_snapshots
    valid_live_ids = {int(k) for k in valid_segment_map.keys()}

    def _validate_citations(
        *,
        op_type: Literal["add", "update"],
        citation_ids: list[int] | None,
        target_type: Literal["key_decision", "section", "action_item"],
        target_id: str | None,
        label: str,
        own_snapshot_ids: set[int] | None = None,
    ) -> None:
        if op_type == "update" and citation_ids is None:
            return
        ids = citation_ids or []
        allowed = valid_live_ids if op_type == "add" else (valid_live_ids | (own_snapshot_ids or set()))
        invalid_ids = [sid for sid in ids if sid not in allowed]
        valid_ids = [sid for sid in ids if sid in allowed]
        if invalid_ids:
            _add_issue(
                code="invalid_segment_id",
                category="citation",
                target_type=target_type,
                target_id=target_id,
                message=f"{label} 引用了不存在或不属于本次资料的片段 ID: {invalid_ids}",
                suggestion="请仅从原始资料真实存在的 [S数字] 中选择 1~3 个整数 ID；若为 update 且无需更换引用请填 null。",
            )
        if valid_live_ids and not valid_ids:
            _add_issue(
                code="missing_citation",
                category="citation",
                target_type=target_type,
                target_id=target_id,
                message=f"{label} 未绑定任何有效的原文片段 ID",
                suggestion="add 操作必须提供 1~3 个真实 [S数字] 片段 ID；update 操作若保留原引用请将 citation_segment_ids 设为 null。",
            )

    overview_raw = base_draft.get("overview") or {}
    existing_decisions_by_id: dict[str, Mapping[str, Any]] = {
        str(item["id"]): item for item in (overview_raw.get("key_decisions") or []) if item.get("id")
    }
    existing_sections_by_id: dict[str, Mapping[str, Any]] = {
        str(item["id"]): item for item in (base_draft.get("sections") or []) if item.get("id")
    }
    existing_actions_by_id: dict[str, Mapping[str, Any]] = {
        str(item["id"]): item for item in (base_draft.get("action_items") or []) if item.get("id")
    }
    existing_decision_ids = set(existing_decisions_by_id.keys())
    existing_section_ids = set(existing_sections_by_id.keys())
    existing_action_ids = set(existing_actions_by_id.keys())

    # 校验关键结论操作
    seen_dec_targets: set[str] = set()
    for idx, op in enumerate(patch.key_decisions_ops):
        tid = _normalize_optional_str(op.target_id)
        if op.op == "add":
            if tid is not None:
                _add_issue(
                    code="unexpected_target_id",
                    category="structure",
                    target_type="key_decision",
                    target_id=tid,
                    message=f"key_decisions_ops[{idx}] 为 add 操作时 target_id 必须为 null",
                    suggestion="新增关键结论时请将 target_id 设为 null，稳定 ID 由后端分配。",
                )
            if not (op.text or "").strip():
                _add_issue(
                    code="empty_decision_text",
                    category="structure",
                    target_type="key_decision",
                    target_id=None,
                    message=f"key_decisions_ops[{idx}] 新增关键结论缺少非空 text",
                    suggestion="请为新增关键结论提供清晰非空的 text。",
                )
            _validate_citations(
                op_type="add",
                citation_ids=op.citation_segment_ids,
                target_type="key_decision",
                target_id=None,
                label=f"新增关键结论 #{idx + 1}",
            )
            continue

        if not tid or tid not in existing_decision_ids:
            _add_issue(
                code="invalid_target_id",
                category="structure",
                target_type="key_decision",
                target_id=tid,
                message=f"key_decisions_ops[{idx}] 指定的 target_id={tid!r} 不存在于当前草稿",
                suggestion="请仅使用当前草稿中真实存在的 dec_* 标识。",
            )
            continue
        if tid in seen_dec_targets:
            _add_issue(
                code="duplicate_target_id",
                category="structure",
                target_type="key_decision",
                target_id=tid,
                message=f"关键结论 {tid} 存在重复或冲突的操作",
                suggestion="同一条关键结论在单次 Patch 中至多只能出现一次操作。",
            )
            continue
        seen_dec_targets.add(tid)

        if op.op == "update":
            if not (op.text or "").strip():
                _add_issue(
                    code="empty_decision_text",
                    category="structure",
                    target_type="key_decision",
                    target_id=tid,
                    message=f"更新关键结论 {tid} 时 text 不能为空",
                    suggestion="请提供更新后的非空结论文本，若需删除请改用 delete 操作。",
                )
            _validate_citations(
                op_type="update",
                citation_ids=op.citation_segment_ids,
                target_type="key_decision",
                target_id=tid,
                label=f"更新关键结论 {tid}",
                own_snapshot_ids={
                    int(k) for k in _extract_item_snapshot_map(existing_decisions_by_id[tid]).keys()
                },
            )

    # 校验分块纪要操作
    seen_sec_targets: set[str] = set()
    for idx, op in enumerate(patch.sections_ops):
        tid = _normalize_optional_str(op.target_id)
        if op.op == "add":
            if tid is not None:
                _add_issue(
                    code="unexpected_target_id",
                    category="structure",
                    target_type="section",
                    target_id=tid,
                    message=f"sections_ops[{idx}] 为 add 操作时 target_id 必须为 null",
                    suggestion="新增分块时请将 target_id 设为 null。",
                )
            if not (op.title or "").strip() or not (op.detail or "").strip():
                _add_issue(
                    code="invalid_section_fields",
                    category="structure",
                    target_type="section",
                    target_id=None,
                    message=f"sections_ops[{idx}] 新增分块缺少必填的 title 或 detail",
                    suggestion="新增分块必须提供非空的 title 与 detail。",
                )
            _validate_citations(
                op_type="add",
                citation_ids=op.citation_segment_ids,
                target_type="section",
                target_id=None,
                label=f"新增分块 #{idx + 1}",
            )
            continue

        if not tid or tid not in existing_section_ids:
            _add_issue(
                code="invalid_target_id",
                category="structure",
                target_type="section",
                target_id=tid,
                message=f"sections_ops[{idx}] 指定的 target_id={tid!r} 不存在于当前草稿",
                suggestion="请仅使用当前草稿中真实存在的 sec_* 标识。",
            )
            continue
        if tid in seen_sec_targets:
            _add_issue(
                code="duplicate_target_id",
                category="structure",
                target_type="section",
                target_id=tid,
                message=f"分块 {tid} 存在重复或冲突的操作",
                suggestion="同一个分块在单次 Patch 中至多只能出现一次操作。",
            )
            continue
        seen_sec_targets.add(tid)

        if op.op == "update":
            if op.title is not None and not op.title.strip():
                _add_issue(
                    code="invalid_section_fields",
                    category="structure",
                    target_type="section",
                    target_id=tid,
                    message=f"更新分块 {tid} 时 title 不能为空白字符串",
                    suggestion="若不修改标题请填 null，若修改请提供非空标题。",
                )
            if op.detail is not None and not op.detail.strip():
                _add_issue(
                    code="invalid_section_fields",
                    category="structure",
                    target_type="section",
                    target_id=tid,
                    message=f"更新分块 {tid} 时 detail 不能为空白字符串",
                    suggestion="若不修改详情请填 null，若修改请提供非空 Markdown 详情。",
                )
            if (
                op.title is None
                and op.overview is None
                and op.detail is None
                and op.citation_segment_ids is None
            ):
                _add_issue(
                    code="empty_patch",
                    category="structure",
                    target_type="section",
                    target_id=tid,
                    message=f"更新分块 {tid} 未指定任何变更字段",
                    suggestion="请至少指定 title、overview、detail 或 citation_segment_ids 之一进行更新，或移除该无意义操作。",
                )
            _validate_citations(
                op_type="update",
                citation_ids=op.citation_segment_ids,
                target_type="section",
                target_id=tid,
                label=f"更新分块 {tid}",
                own_snapshot_ids={
                    int(k) for k in _extract_item_snapshot_map(existing_sections_by_id[tid]).keys()
                },
            )

    # 校验待办事项操作
    seen_act_targets: set[str] = set()
    for idx, op in enumerate(patch.action_items_ops):
        tid = _normalize_optional_str(op.target_id)
        if op.op == "add":
            if tid is not None:
                _add_issue(
                    code="unexpected_target_id",
                    category="structure",
                    target_type="action_item",
                    target_id=tid,
                    message=f"action_items_ops[{idx}] 为 add 操作时 target_id 必须为 null",
                    suggestion="新增待办时请将 target_id 设为 null。",
                )
            if not (op.title or "").strip():
                _add_issue(
                    code="empty_action_title",
                    category="structure",
                    target_type="action_item",
                    target_id=None,
                    message=f"action_items_ops[{idx}] 新增待办缺少非空 title",
                    suggestion="请为新增待办提供清晰非空的任务描述。",
                )
            _validate_citations(
                op_type="add",
                citation_ids=op.citation_segment_ids,
                target_type="action_item",
                target_id=None,
                label=f"新增待办 #{idx + 1}",
            )
            continue

        if not tid or tid not in existing_action_ids:
            _add_issue(
                code="invalid_target_id",
                category="structure",
                target_type="action_item",
                target_id=tid,
                message=f"action_items_ops[{idx}] 指定的 target_id={tid!r} 不存在于当前草稿",
                suggestion="请仅使用当前草稿中真实存在的 act_* 标识。",
            )
            continue
        if tid in seen_act_targets:
            _add_issue(
                code="duplicate_target_id",
                category="structure",
                target_type="action_item",
                target_id=tid,
                message=f"待办 {tid} 存在重复或冲突的操作",
                suggestion="同一条待办在单次 Patch 中至多只能出现一次操作。",
            )
            continue
        seen_act_targets.add(tid)

        if op.op == "update":
            if not (op.title or "").strip():
                _add_issue(
                    code="empty_action_title",
                    category="structure",
                    target_type="action_item",
                    target_id=tid,
                    message=f"更新待办 {tid} 时 title 不能为空",
                    suggestion="update 待办需完整提供非空 title 及最新 assignee/due_date（可为 null）。",
                )
            _validate_citations(
                op_type="update",
                citation_ids=op.citation_segment_ids,
                target_type="action_item",
                target_id=tid,
                label=f"更新待办 {tid}",
                own_snapshot_ids={
                    int(k) for k in _extract_item_snapshot_map(existing_actions_by_id[tid]).keys()
                },
            )

    # 若无前期结构错误，演练合并以校验底线结构与实质变更
    has_struct_err = any(item["category"] == "structure" for item in issues)
    if not has_struct_err:
        simulated_preview, _, _ = apply_revision_patch(
            base_draft,
            patch,
            valid_segment_map,
            existing_snapshots,
            assign_new_ids=False,
        )
        next_overview = simulated_preview["overview"]
        if not next_overview["summary"].strip() or (
            not next_overview["key_decisions"]
            and not simulated_preview["sections"]
            and not simulated_preview["action_items"]
        ):
            _add_issue(
                code="fatal_floor_violated",
                category="structure",
                target_type="overview",
                target_id=None,
                message="应用该 Patch 后纪要为空（缺少摘要或全部结论/分块/待办被清空）",
                suggestion="请保留非空主题摘要，并确保关键结论、分块或待办至少保留一项实质内容。",
            )
        elif _canonicalize_draft_for_diff(base_draft) == _canonicalize_draft_for_diff(
            simulated_preview
        ):
            _add_issue(
                code="empty_patch",
                category="structure",
                target_type="overview",
                target_id=None,
                message="合并后的预览与当前草稿完全一致，未产生实质改动",
                suggestion="请确保至少有一项字段或条目相对当前草稿发生了实际变化。",
            )

    has_structural_error = any(item["category"] == "structure" for item in issues)
    struct_count = sum(1 for item in issues if item["category"] == "structure")
    cite_count = sum(1 for item in issues if item["category"] == "citation")
    score = (1000 + struct_count * 100 + cite_count * 10) if has_structural_error else cite_count * 10
    passed = not issues
    return passed, has_structural_error, issues, score
