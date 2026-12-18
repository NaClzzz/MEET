"""MEET Agent 极简离线 Eval 与基线/优化对比脚本。

使用示例（在 backend/ 目录下运行）：
1. 跑全量基线实测：
   uv run python evals/run_eval.py --mode all --tag baseline
2. 仅跑 RAG 或仅跑 Graph：
   uv run python evals/run_eval.py --mode rag --tag baseline_rag
   uv run python evals/run_eval.py --mode graph --tag baseline_graph --graph-runs 3
3. 优化完成后复测并自动对比：
   uv run python evals/run_eval.py --mode all --tag optimized --compare baseline
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 确保无论在仓库根目录还是 backend 目录执行均可导入 app.*
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.minutes_graph import graph as minutes_graph_module
from app.agents.minutes_graph.graph import (
    MINUTES_REWRITE_SYSTEM_PROMPT,
    build_materials_only_prompt,
    build_rewrite_user_prompt,
    evaluate_deterministic_rules,
    invoke_minutes_graph,
)
from app.agents.minutes_graph.state import (
    GraphIssueRecord,
    MaterialSegmentContext,
    MeetingMeta,
)
from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.core.security import hash_password
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
from app.models.meeting_minutes import MeetingMinutes
from app.models.user import User
from app.providers.embedding import get_embedding_provider
from app.providers.llm import (
    LLMCallUsage,
    LLMProvider,
    capture_llm_usage,
    get_llm_provider,
)
from app.rag.chunker import build_meeting_knowledge_chunks
from app.schemas.chat import ChatHistoryMessage, ChatStreamRequest
from app.schemas.minutes import (
    GeneratedActionItem,
    GeneratedKeyDecision,
    GeneratedMinutesOverview,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    MinutesActionItem,
    MinutesCitation,
    MinutesKeyDecisionItem,
    MinutesOverview,
    MinutesSectionItem,
)
from app.services.chat_service import prepare_chat_context, stream_rag_chat_events

# 默认评测集与结果目录路径
DEFAULT_CASES_PATH = Path(__file__).resolve().parent / "cases.json"
DEFAULT_RESULTS_DIR = Path(__file__).resolve().parent / "results"

# RAG 题型中文展示标签（6 类 × 4 题 = 24 题）
CATEGORY_LABELS: dict[str, str] = {
    "basic_semantic": "普通语义问答",
    "exact_lexical": "精确词法 / 编号 / 配置键",
    "window_expansion": "跨切片邻域上下文",
    "multi_turn": "多轮指代追问",
    "structured_and_cross_meeting": "待办统计 & 跨会决策",
    "gate_and_refusal": "无答案拒答 / 闲聊门控",
}


def load_eval_dataset(cases_path: Path = DEFAULT_CASES_PATH) -> dict[str, Any]:
    """读取并解析固定评测集 JSON 文件"""
    return json.loads(cases_path.read_text(encoding="utf-8"))


def _normalize_text(text: str) -> str:
    """将待匹配文本转为小写并折叠空白，消除大小写与排版噪音"""
    return " ".join(text.lower().split())


def match_synonym_groups(
    text: str,
    must_contain: list[list[str]],
) -> tuple[bool, float, list[list[str]]]:
    """校验文本是否命中全部同义词事实分组，返回 (是否全命中, 分组命中率, 未命中分组)"""
    if not must_contain:
        return True, 1.0, []
    normalized = _normalize_text(text)
    missing_groups: list[list[str]] = []
    for group in must_contain:
        if not any(_normalize_text(alias) in normalized for alias in group if alias.strip()):
            missing_groups.append(group)
    hit_count = len(must_contain) - len(missing_groups)
    hit_rate = hit_count / len(must_contain)
    return len(missing_groups) == 0, round(hit_rate, 4), missing_groups


def find_forbidden_terms(text: str, must_not_contain: list[str]) -> list[str]:
    """检测文本中是否误触发了禁止出现的幻觉或错误词"""
    if not must_not_contain:
        return []
    normalized = _normalize_text(text)
    return [term for term in must_not_contain if term.strip() and _normalize_text(term) in normalized]


def score_rag_case(
    case: dict[str, Any],
    *,
    retrieved_context: str,
    answer: str,
    retrieved_chunk_count: int,
) -> dict[str, Any]:
    """按事实同义词组与禁词规则对单道 RAG 考题执行确定性自动评分"""
    expected_behavior = str(case.get("expected_behavior") or "answer")
    must_contain: list[list[str]] = case.get("must_contain") or []
    must_not_contain: list[str] = case.get("must_not_contain") or []

    # 仅对需要查知识的正常回答题统计检索上下文事实命中率
    if expected_behavior == "answer":
        ctx_hit, ctx_group_rate, ctx_missing = match_synonym_groups(
            retrieved_context,
            must_contain,
        )
    else:
        ctx_hit, ctx_group_rate, ctx_missing = None, None, []

    ans_all_hit, ans_group_rate, ans_missing = match_synonym_groups(answer, must_contain)
    forbidden_hits = find_forbidden_terms(answer, must_not_contain)
    answer_pass = bool(answer.strip()) and ans_all_hit and not forbidden_hits

    return {
        "context_hit": ctx_hit,
        "context_group_hit_rate": ctx_group_rate,
        "context_missing_groups": ctx_missing,
        "answer_pass": answer_pass,
        "answer_group_hit_rate": ans_group_rate,
        "answer_missing_groups": ans_missing,
        "forbidden_hits": forbidden_hits,
        "zero_retrieval": retrieved_chunk_count == 0,
    }


def _normalize_citations(ids: list[int]) -> list[int]:
    """规整引用片段 ID 列表用于漂移比对（排序去重）"""
    return sorted(dict.fromkeys(int(x) for x in ids))


def _canonical_decision(item: GeneratedKeyDecision) -> tuple[str, list[int]]:
    """提取关键结论用于零漂移比对的规范化元组"""
    return _normalize_text(item.text), _normalize_citations(item.citation_segment_ids)


def _canonical_section(item: GeneratedMinutesSection) -> tuple[str, str, str, list[int]]:
    """提取分块纪要用于零漂移比对的规范化元组"""
    return (
        _normalize_text(item.title),
        _normalize_text(item.overview),
        _normalize_text(item.detail),
        _normalize_citations(item.citation_segment_ids),
    )


def _canonical_action(item: GeneratedActionItem) -> tuple[str, str, str, list[int]]:
    """提取待办条目用于零漂移比对的规范化元组"""
    return (
        _normalize_text(item.title),
        _normalize_text(item.assignee or ""),
        _normalize_text(item.due_date or ""),
        _normalize_citations(item.citation_segment_ids),
    )


def compute_untouched_drift(
    before: GeneratedMinutesPayload,
    after: GeneratedMinutesPayload,
    untouched_targets: dict[str, list[int]],
) -> dict[str, Any]:
    """比对修复前后未报错条目是否被意外改写，返回漂移数、总数与漂移率"""
    drifted_items: list[str] = []
    total_checked = 0

    for idx in untouched_targets.get("key_decisions", []):
        total_checked += 1
        if idx >= len(before.overview.key_decisions) or idx >= len(after.overview.key_decisions):
            drifted_items.append(f"key_decisions[{idx}](missing)")
            continue
        if _canonical_decision(before.overview.key_decisions[idx]) != _canonical_decision(
            after.overview.key_decisions[idx]
        ):
            drifted_items.append(f"key_decisions[{idx}]")

    for idx in untouched_targets.get("sections", []):
        total_checked += 1
        if idx >= len(before.sections) or idx >= len(after.sections):
            drifted_items.append(f"sections[{idx}](missing)")
            continue
        if _canonical_section(before.sections[idx]) != _canonical_section(after.sections[idx]):
            drifted_items.append(f"sections[{idx}]")

    for idx in untouched_targets.get("action_items", []):
        total_checked += 1
        if idx >= len(before.action_items) or idx >= len(after.action_items):
            drifted_items.append(f"action_items[{idx}](missing)")
            continue
        if _canonical_action(before.action_items[idx]) != _canonical_action(after.action_items[idx]):
            drifted_items.append(f"action_items[{idx}]")

    drift_rate = (len(drifted_items) / total_checked) if total_checked > 0 else 0.0
    return {
        "untouched_total": total_checked,
        "drifted_count": len(drifted_items),
        "drift_rate": round(drift_rate, 4),
        "drifted_items": drifted_items,
    }


def _median_or_zero(values: list[float | int]) -> float:
    """计算数值列表的中位数，空列表返回 0.0"""
    if not values:
        return 0.0
    return round(float(statistics.median(values)), 2)


def _mean_or_zero(values: list[float | int]) -> float:
    """计算数值列表的均值，空列表返回 0.0"""
    if not values:
        return 0.0
    return round(float(statistics.mean(values)), 2)


def _parse_iso_dt(value: str | None) -> datetime | None:
    """将 ISO 8601 时间字符串解析为带时区 datetime"""
    if not value:
        return None
    return datetime.fromisoformat(value)


def _build_meeting_meta(meeting_cfg: dict[str, Any]) -> MeetingMeta:
    """从评测集会议定义构建 minutes_graph 所需 MeetingMeta 结构"""
    return MeetingMeta(
        title=meeting_cfg["title"],
        start_time=meeting_cfg.get("start_time"),
        end_time=meeting_cfg.get("end_time"),
        host=meeting_cfg.get("host") or "",
        participants=meeting_cfg.get("participants") or "",
        agenda=meeting_cfg.get("agenda") or "",
    )


def build_offline_segments_for_meeting(
    meeting_cfg: dict[str, Any],
    *,
    base_segment_id: int = 1000,
) -> tuple[list[MaterialSegmentContext], dict[str, int]]:
    """为 Graph 离线/无数据库模式构造确定性片段列表及 segment_key -> segment_id 映射"""
    segments: list[MaterialSegmentContext] = []
    key_to_id: dict[str, int] = {}
    next_id = base_segment_id

    for mat_idx, mat in enumerate(meeting_cfg["materials"], start=1):
        for seg in mat["segments"]:
            seg_id = next_id
            next_id += 1
            key_to_id[seg["key"]] = seg_id
            segments.append(
                MaterialSegmentContext(
                    segment_id=seg_id,
                    material_id=mat_idx,
                    filename=mat["filename"],
                    source_type=seg["source_type"],
                    seq=int(seg["seq"]),
                    speaker=seg.get("speaker"),
                    start_ms=seg.get("start_ms"),
                    end_ms=seg.get("end_ms"),
                    heading=seg.get("heading"),
                    text=seg["text"],
                )
            )
    return segments, key_to_id


def _build_generated_payload_from_case(
    draft_cfg: dict[str, Any],
    key_to_id: dict[str, int],
) -> GeneratedMinutesPayload:
    """将 cases.json 中按 segment_key 编写的草稿转为真实 segment_id 的 GeneratedMinutesPayload"""

    def _resolve_ids(item: dict[str, Any]) -> list[int]:
        if "raw_invalid_segment_ids" in item:
            return [int(x) for x in item["raw_invalid_segment_ids"]]
        return [key_to_id[k] for k in item.get("segment_keys", [])]

    overview_cfg = draft_cfg["overview"]
    return GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary=overview_cfg["summary"],
            key_decisions=[
                GeneratedKeyDecision(
                    text=d["text"],
                    citation_segment_ids=_resolve_ids(d),
                )
                for d in overview_cfg.get("key_decisions", [])
            ],
        ),
        sections=[
            GeneratedMinutesSection(
                title=s["title"],
                overview=s["overview"],
                detail=s["detail"],
                citation_segment_ids=_resolve_ids(s),
            )
            for s in draft_cfg.get("sections", [])
        ],
        action_items=[
            GeneratedActionItem(
                title=a["title"],
                assignee=a.get("assignee"),
                due_date=a.get("due_date"),
                citation_segment_ids=_resolve_ids(a),
            )
            for a in draft_cfg.get("action_items", [])
        ],
    )


async def ensure_eval_seed_data(
    db: AsyncSession,
    dataset: dict[str, Any],
    *,
    reset: bool = False,
) -> tuple[int, dict[str, int]]:
    """初始化或复用专属评测账号及其已归档会议/待办/向量切片，返回 (eval_user_id, meeting_key->id)"""
    user_cfg = dataset["eval_user"]
    user = await db.scalar(select(User).where(User.username == user_cfg["username"]))
    if user is None:
        user = User(
            username=user_cfg["username"],
            display_name=user_cfg["display_name"],
            role=user_cfg.get("role", "评测"),
            password_hash=hash_password("eval-runner-local-only"),
            is_active=True,
        )
        db.add(user)
        await db.flush()

    expected_titles = [m["title"] for m in dataset["meetings"]]
    existing_meetings = (
        await db.scalars(
            select(Meeting).where(Meeting.created_by == user.id).order_by(Meeting.id.asc())
        )
    ).all()

    if not reset and len(existing_meetings) == len(expected_titles):
        title_to_meeting = {m.title: m for m in existing_meetings}
        if all(title in title_to_meeting for title in expected_titles):
            chunk_count = await db.scalar(
                select(func.count(KnowledgeChunk.id))
                .join(Meeting, KnowledgeChunk.meeting_id == Meeting.id)
                .where(Meeting.created_by == user.id)
            )
            if chunk_count and int(chunk_count) > 0:
                await db.commit()
                meeting_map = {
                    m["key"]: title_to_meeting[m["title"]].id for m in dataset["meetings"]
                }
                print(
                    f"[Seed] 复用已有评测账号数据 (user_id={user.id}, meetings={len(meeting_map)}, chunks={chunk_count})"
                )
                return user.id, meeting_map

    # 重建评测账号下的全部会议、资料、待办与向量切片
    print(f"[Seed] 正在重置并导入评测数据 (username={user.username})...")
    await db.execute(delete(Meeting).where(Meeting.created_by == user.id))
    await db.flush()

    embedding_provider = get_embedding_provider()
    meeting_map: dict[str, int] = {}
    pending_chunk_drafts: list[Any] = []
    now = datetime.now(timezone.utc)

    for m_cfg in dataset["meetings"]:
        meeting = Meeting(
            created_by=user.id,
            title=m_cfg["title"],
            start_time=_parse_iso_dt(m_cfg.get("start_time")),
            end_time=_parse_iso_dt(m_cfg.get("end_time")),
            host=m_cfg.get("host") or "",
            participants=m_cfg.get("participants") or "",
            agenda=m_cfg.get("agenda") or "",
        )
        db.add(meeting)
        await db.flush()
        meeting_map[m_cfg["key"]] = meeting.id

        material_ids: list[int] = []
        seg_contexts: list[MaterialSegmentContext] = []
        seg_key_to_ctx: dict[str, MaterialSegmentContext] = {}

        for mat_cfg in m_cfg["materials"]:
            mat = Material(
                meeting_id=meeting.id,
                uploaded_by=user.id,
                original_filename=mat_cfg["filename"],
                material_type=mat_cfg["material_type"],
                mime_type=mat_cfg["mime_type"],
                file_size=sum(len(s["text"].encode("utf-8")) for s in mat_cfg["segments"]),
                storage_key=f"eval/{user.id}/{m_cfg['key']}/{mat_cfg['key']}/{mat_cfg['filename']}",
            )
            db.add(mat)
            await db.flush()
            material_ids.append(mat.id)

            for seg_cfg in mat_cfg["segments"]:
                seg_row = MaterialSegment(
                    meeting_id=meeting.id,
                    material_id=mat.id,
                    seq=int(seg_cfg["seq"]),
                    source_type=seg_cfg["source_type"],
                    speaker=seg_cfg.get("speaker"),
                    start_ms=seg_cfg.get("start_ms"),
                    end_ms=seg_cfg.get("end_ms"),
                    heading=seg_cfg.get("heading"),
                    text=seg_cfg["text"],
                )
                db.add(seg_row)
                await db.flush()

                ctx = MaterialSegmentContext(
                    segment_id=seg_row.id,
                    material_id=mat.id,
                    filename=mat.original_filename,
                    source_type=seg_row.source_type,
                    seq=seg_row.seq,
                    speaker=seg_row.speaker,
                    start_ms=seg_row.start_ms,
                    end_ms=seg_row.end_ms,
                    heading=seg_row.heading,
                    text=seg_row.text,
                )
                seg_contexts.append(ctx)
                seg_key_to_ctx[seg_cfg["key"]] = ctx

        def _make_citations(keys: list[str]) -> list[MinutesCitation]:
            items: list[MinutesCitation] = []
            for key in keys:
                ctx = seg_key_to_ctx[key]
                items.append(
                    MinutesCitation(
                        segment_id=ctx["segment_id"],
                        material_id=ctx["material_id"],
                        source_type="transcript" if ctx["source_type"] == "transcript" else "markdown",
                        filename=ctx["filename"],
                        speaker=ctx["speaker"],
                        start_ms=ctx["start_ms"],
                        end_ms=ctx["end_ms"],
                        heading=ctx["heading"],
                        quote=ctx["text"][:160],
                    )
                )
            return items

        am_cfg = m_cfg["archived_minutes"]
        overview_model = MinutesOverview(
            summary=am_cfg["summary"],
            key_decisions=[
                MinutesKeyDecisionItem(
                    id=d["id"],
                    text=d["text"],
                    citations=_make_citations(d["segment_keys"]),
                )
                for d in am_cfg["key_decisions"]
            ],
        )
        section_models = [
            MinutesSectionItem(
                id=s["id"],
                title=s["title"],
                overview=s["overview"],
                detail=s["detail"],
                citations=_make_citations(s["segment_keys"]),
            )
            for s in am_cfg["sections"]
        ]
        action_models = [
            MinutesActionItem(
                id=a["id"],
                title=a["title"],
                assignee=a.get("assignee"),
                due_date=a.get("due_date"),
                citations=_make_citations(a["segment_keys"]),
            )
            for a in am_cfg["action_items"]
        ]

        minutes_row = MeetingMinutes(
            meeting_id=meeting.id,
            status="archived",
            source_material_ids=material_ids,
            summary=overview_model.summary,
            key_decisions=[d.model_dump(mode="json") for d in overview_model.key_decisions],
            sections=[s.model_dump(mode="json") for s in section_models],
            action_items_draft=[a.model_dump(mode="json") for a in action_models],
            archived_at=now,
        )
        db.add(minutes_row)
        await db.flush()

        for act_cfg in am_cfg["action_items"]:
            db.add(
                ActionItem(
                    meeting_id=meeting.id,
                    minutes_id=minutes_row.id,
                    client_item_id=act_cfg["id"],
                    title=act_cfg["title"],
                    assignee=act_cfg.get("assignee"),
                    due_date=act_cfg.get("due_date"),
                    status=act_cfg.get("status", "pending"),
                )
            )

        # 复用真实归档切片函数，确保与生产检索底库 100% 同构
        drafts = build_meeting_knowledge_chunks(
            meeting_id=meeting.id,
            meeting_title=meeting.title,
            overview=overview_model,
            sections=section_models,
            segments=seg_contexts,
        )
        pending_chunk_drafts.extend(drafts)

    # 先提交基础关系表，避免等待外部 Embedding API 时长事务占用连接
    await db.commit()

    print(f"[Seed] 正在向量化 {len(pending_chunk_drafts)} 条知识切片...")
    batch_size = max(1, settings.embedding_batch_size)
    all_vectors: list[list[float]] = []
    for start in range(0, len(pending_chunk_drafts), batch_size):
        batch = pending_chunk_drafts[start : start + batch_size]
        vectors = await embedding_provider.embed_texts([d.content for d in batch])
        all_vectors.extend(vectors)

    for draft, vector in zip(pending_chunk_drafts, all_vectors, strict=True):
        db.add(
            KnowledgeChunk(
                meeting_id=draft.meeting_id,
                material_id=draft.material_id,
                source_type=draft.source_type,
                chunk_index=draft.chunk_index,
                speaker=draft.speaker,
                start_ms=draft.start_ms,
                end_ms=draft.end_ms,
                heading=draft.heading,
                content=draft.content,
                embedding=vector,
            )
        )
    await db.commit()
    print(
        f"[Seed] 评测数据导入完成 (user_id={user.id}, meetings={len(meeting_map)}, chunks={len(pending_chunk_drafts)})"
    )
    return user.id, meeting_map


def _parse_sse_frame(frame: str) -> tuple[str, dict[str, Any]]:
    """解析单条 SSE 文本帧为 (event_name, json_payload)"""
    event_name = "message"
    data_lines: list[str] = []
    for line in frame.strip().splitlines():
        if line.startswith("event:"):
            event_name = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").strip())
    payload = json.loads("\n".join(data_lines)) if data_lines else {}
    return event_name, payload


async def run_rag_eval(
    dataset: dict[str, Any],
    *,
    reset_seed: bool = False,
) -> dict[str, Any]:
    """执行 20 道分层 RAG 考题评测并返回汇总指标与逐题明细"""
    llm_provider = get_llm_provider()
    embedding_provider = get_embedding_provider()

    async with async_session_factory() as db:
        eval_user_id, meeting_map = await ensure_eval_seed_data(db, dataset, reset=reset_seed)

    case_results: list[dict[str, Any]] = []
    rag_cases: list[dict[str, Any]] = dataset["rag_cases"]
    print(f"\n[RAG Eval] 开始执行 {len(rag_cases)} 道考题...")

    for idx, case in enumerate(rag_cases, start=1):
        meeting_ids = [meeting_map[k] for k in case.get("meeting_keys", [])] or None
        history = [
            ChatHistoryMessage(role=item["role"], content=item["content"])
            for item in case.get("history", [])
        ]
        request_payload = ChatStreamRequest(
            query=case["query"],
            meeting_ids=meeting_ids,
            history=history,
        )

        usage_records: list[LLMCallUsage] = []
        t_start = time.monotonic()
        answer_parts: list[str] = []
        retrieved_context_parts: list[str] = []
        retrieved_chunk_count = 0
        error_msg: str | None = None

        with capture_llm_usage(usage_records.append):
            try:
                async with async_session_factory() as db:
                    chunks, sources = await prepare_chat_context(
                        db=db,
                        user_id=eval_user_id,
                        payload=request_payload,
                        embedding_provider=embedding_provider,
                    )
                retrieved_chunk_count = len(chunks)
                retrieved_context_parts = [
                    f"{c.heading or ''} {c.content}".strip() for c in chunks
                ]

                async for frame in stream_rag_chat_events(
                    query=request_payload.query,
                    history=request_payload.history,
                    chunks=chunks,
                    sources=sources,
                    llm_provider=llm_provider,
                    enable_thinking=settings.chat_llm_enable_thinking,
                ):
                    event_name, event_payload = _parse_sse_frame(frame)
                    if event_name == "delta":
                        answer_parts.append(str(event_payload.get("content") or ""))
                    elif event_name == "error":
                        error_msg = str(event_payload.get("message") or "SSE error")
            except Exception as exc:
                error_msg = str(exc)

        total_latency_ms = int((time.monotonic() - t_start) * 1000)
        answer_text = "".join(answer_parts).strip()
        retrieved_context = "\n\n".join(retrieved_context_parts)

        scored = score_rag_case(
            case,
            retrieved_context=retrieved_context,
            answer=answer_text,
            retrieved_chunk_count=retrieved_chunk_count,
        )
        ttft_values = [u.ttft_ms for u in usage_records if u.ttft_ms is not None]
        prompt_tokens = sum(u.prompt_tokens for u in usage_records)
        completion_tokens = sum(u.completion_tokens for u in usage_records)
        cached_tokens = sum(u.cached_tokens for u in usage_records)

        status_icon = "PASS" if scored["answer_pass"] else "FAIL"
        print(
            f"  [{idx:02d}/{len(rag_cases)}] {case['id']} ({case['category']}) -> {status_icon} "
            f"| ctx_hit={scored['context_hit']} | latency={total_latency_ms}ms | ttft={ttft_values[0] if ttft_values else None}ms"
        )

        case_results.append(
            {
                "id": case["id"],
                "category": case["category"],
                "subcategory": case.get("subcategory", ""),
                "expected_behavior": case.get("expected_behavior", "answer"),
                "query": case["query"],
                "history": case.get("history", []),
                "retrieved_chunk_count": retrieved_chunk_count,
                "answer": answer_text,
                "error": error_msg,
                "total_latency_ms": total_latency_ms,
                "ttft_ms": ttft_values[0] if ttft_values else None,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                "cached_tokens": cached_tokens,
                "llm_calls": [asdict(u) for u in usage_records],
                **scored,
            }
        )

    # 聚合整体与分题型指标
    answer_cases = [r for r in case_results if r["expected_behavior"] == "answer"]
    chitchat_cases = [r for r in case_results if r["expected_behavior"] == "chitchat"]
    refusal_cases = [r for r in case_results if r["expected_behavior"] == "refuse"]

    by_category: dict[str, dict[str, Any]] = {}
    for cat in CATEGORY_LABELS:
        cat_rows = [r for r in case_results if r["category"] == cat]
        if not cat_rows:
            continue
        passed = sum(1 for r in cat_rows if r["answer_pass"])
        cat_ans_rows = [r for r in cat_rows if r["context_hit"] is not None]
        ctx_hits = sum(1 for r in cat_ans_rows if r["context_hit"])
        by_category[cat] = {
            "label": CATEGORY_LABELS[cat],
            "total": len(cat_rows),
            "answer_passed": passed,
            "answer_accuracy": round(passed / len(cat_rows), 4),
            "context_hit_rate": round(ctx_hits / len(cat_ans_rows), 4) if cat_ans_rows else None,
        }

    total_passed = sum(1 for r in case_results if r["answer_pass"])
    ctx_hit_total = sum(1 for r in answer_cases if r["context_hit"])
    summary = {
        "total_cases": len(case_results),
        "answer_passed": total_passed,
        "answer_accuracy": round(total_passed / len(case_results), 4) if case_results else 0.0,
        "knowledge_cases_count": len(answer_cases),
        "context_hit_count": ctx_hit_total,
        "context_hit_rate": round(ctx_hit_total / len(answer_cases), 4) if answer_cases else 0.0,
        "refusal_accuracy": (
            round(sum(1 for r in refusal_cases if r["answer_pass"]) / len(refusal_cases), 4)
            if refusal_cases
            else 0.0
        ),
        "chitchat_zero_retrieval_rate": (
            round(sum(1 for r in chitchat_cases if r["zero_retrieval"]) / len(chitchat_cases), 4)
            if chitchat_cases
            else 0.0
        ),
        "median_ttft_ms": _median_or_zero(
            [r["ttft_ms"] for r in case_results if r["ttft_ms"] is not None]
        ),
        "median_latency_ms": _median_or_zero([r["total_latency_ms"] for r in case_results]),
        "avg_total_tokens": _mean_or_zero([r["total_tokens"] for r in case_results]),
        "by_category": by_category,
    }
    return {"summary": summary, "cases": case_results}


async def _execute_single_retry_round(
    llm_provider: LLMProvider,
    *,
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
    previous_payload: GeneratedMinutesPayload,
    feedback_issues: list[GraphIssueRecord],
) -> tuple[GeneratedMinutesPayload, str]:
    """执行单轮 Critic 重试：优先调用优化后暴露的局部 Patch 入口，基线回退旧版整篇重写"""
    # 若优化阶段在 minutes_graph.graph 暴露了单轮重试入口（复用 patch_engine），自动切换
    optimized_runner = getattr(minutes_graph_module, "run_single_retry_step", None)
    if callable(optimized_runner):
        repaired = await optimized_runner(
            llm_provider=llm_provider,
            meeting_meta=meeting_meta,
            segments=segments,
            previous_payload=previous_payload,
            feedback_issues=feedback_issues,
        )
        return repaired, "patch_engine"

    materials_prompt = build_materials_only_prompt(segments)
    user_prompt = build_rewrite_user_prompt(
        meeting_meta=meeting_meta,
        materials_prompt=materials_prompt,
        previous_payload=previous_payload,
        feedback_issues=feedback_issues,
    )
    repaired = await llm_provider.generate_structured_minutes(
        system_prompt=MINUTES_REWRITE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
    )
    return repaired, "full_rewrite"


async def run_graph_eval(
    dataset: dict[str, Any],
    *,
    graph_runs: int = 2,
    retry_runs: int = 2,
) -> dict[str, Any]:
    """执行 Graph A 组（3 场自然端到端）+ B 组（3 组固定强制重试）评测"""
    llm_provider = get_llm_provider()
    meetings_by_key = {m["key"]: m for m in dataset["meetings"]}

    # ---------- A 组：核心自然会议端到端（跳过仅作 RAG 扩展底库的背景会议）----------
    graph_meetings = [m for m in dataset["meetings"] if m.get("include_in_graph_eval", True)]
    e2e_results: list[dict[str, Any]] = []
    print(
        f"\n[Graph Eval - A 组] {len(graph_meetings)} 场自然会议端到端生成（每场 {graph_runs} 次取中位数）..."
    )

    for idx, m_cfg in enumerate(graph_meetings, start=1):
        meeting_meta = _build_meeting_meta(m_cfg)
        segments, _ = build_offline_segments_for_meeting(m_cfg, base_segment_id=idx * 1000 + 1)
        run_records: list[dict[str, Any]] = []

        for run_no in range(1, max(1, graph_runs) + 1):
            usage_records: list[LLMCallUsage] = []
            t0 = time.monotonic()
            with capture_llm_usage(usage_records.append):
                output = await invoke_minutes_graph(
                    llm_provider=llm_provider,
                    meeting_meta=meeting_meta,
                    segments=segments,
                )
            total_ms = int((time.monotonic() - t0) * 1000)

            prompt_tokens = sum(u.prompt_tokens for u in usage_records)
            completion_tokens = sum(u.completion_tokens for u in usage_records)
            cached_tokens = sum(u.cached_tokens for u in usage_records)
            cache_hit_rate = round(cached_tokens / prompt_tokens, 4) if prompt_tokens > 0 else 0.0

            print(
                f"  [{m_cfg['key']} run {run_no}/{graph_runs}] latency={total_ms}ms "
                f"| in={prompt_tokens} (cached={cached_tokens}, {cache_hit_rate * 100:.1f}%) "
                f"| out={completion_tokens} | retries={output.quality_report.retry_count} "
                f"| det={output.quality_report.deterministic_passed}"
            )
            run_records.append(
                {
                    "run": run_no,
                    "total_latency_ms": total_ms,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                    "cached_tokens": cached_tokens,
                    "cache_hit_rate": cache_hit_rate,
                    "llm_call_count": len(usage_records),
                    "retry_count": output.quality_report.retry_count,
                    "deterministic_passed": output.quality_report.deterministic_passed,
                    "semantic_passed": output.quality_report.semantic_passed,
                    "outcome": output.quality_report.outcome,
                    "stage_timings_ms": output.quality_report.stage_timings_ms.model_dump(),
                    "llm_calls": [asdict(u) for u in usage_records],
                }
            )

        cold_run = run_records[0]
        e2e_results.append(
            {
                "meeting_key": m_cfg["key"],
                "size_tier": m_cfg.get("size_tier", ""),
                "title": m_cfg["title"],
                "segment_count": len(segments),
                "input_chars": sum(len(s["text"]) for s in segments),
                "cold_run1_latency_ms": cold_run["total_latency_ms"],
                "cold_run1_cache_hit_rate": cold_run["cache_hit_rate"],
                "median_latency_ms": _median_or_zero([r["total_latency_ms"] for r in run_records]),
                "median_prompt_tokens": _median_or_zero([r["prompt_tokens"] for r in run_records]),
                "median_completion_tokens": _median_or_zero(
                    [r["completion_tokens"] for r in run_records]
                ),
                "median_cached_tokens": _median_or_zero([r["cached_tokens"] for r in run_records]),
                "median_cache_hit_rate": round(
                    statistics.median([r["cache_hit_rate"] for r in run_records]),
                    4,
                ),
                "deterministic_pass_rate": round(
                    sum(1 for r in run_records if r["deterministic_passed"]) / len(run_records),
                    4,
                ),
                "runs": run_records,
            }
        )

    # ---------- B 组：3 组固定强制重试回放 ----------
    retry_results: list[dict[str, Any]] = []
    retry_cases: list[dict[str, Any]] = dataset["graph_retry_cases"]
    print(f"\n[Graph Eval - B 组] {len(retry_cases)} 组强制重试回放（每组 {retry_runs} 次取中位数）...")

    for idx, r_case in enumerate(retry_cases, start=1):
        m_cfg = meetings_by_key[r_case["meeting_key"]]
        meeting_meta = _build_meeting_meta(m_cfg)
        segments, key_to_id = build_offline_segments_for_meeting(
            m_cfg,
            base_segment_id=idx * 1000 + 1,
        )
        valid_ids = {s["segment_id"] for s in segments}
        draft_payload = _build_generated_payload_from_case(r_case["draft_payload"], key_to_id)
        feedback_issues: list[GraphIssueRecord] = [
            GraphIssueRecord(**item) for item in r_case["feedback_issues"]
        ]

        run_records = []
        strategy_used = "full_rewrite"
        for run_no in range(1, max(1, retry_runs) + 1):
            usage_records = []
            t0 = time.monotonic()
            with capture_llm_usage(usage_records.append):
                repaired_payload, strategy_used = await _execute_single_retry_round(
                    llm_provider,
                    meeting_meta=meeting_meta,
                    segments=segments,
                    previous_payload=draft_payload,
                    feedback_issues=feedback_issues,
                )
            retry_ms = int((time.monotonic() - t0) * 1000)

            det_passed, _, det_issues = evaluate_deterministic_rules(repaired_payload, valid_ids)
            drift = compute_untouched_drift(
                draft_payload,
                repaired_payload,
                r_case["untouched_targets"],
            )
            prompt_tokens = sum(u.prompt_tokens for u in usage_records)
            completion_tokens = sum(u.completion_tokens for u in usage_records)
            cached_tokens = sum(u.cached_tokens for u in usage_records)

            print(
                f"  [{r_case['id']} run {run_no}/{retry_runs}] mode={strategy_used} "
                f"| latency={retry_ms}ms | out={completion_tokens} "
                f"| drift={drift['drifted_count']}/{drift['untouched_total']} ({drift['drift_rate'] * 100:.1f}%) "
                f"| det_after={det_passed}"
            )
            run_records.append(
                {
                    "run": run_no,
                    "strategy": strategy_used,
                    "latency_ms": retry_ms,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cached_tokens": cached_tokens,
                    "deterministic_passed_after": det_passed,
                    "deterministic_issue_count_after": len(det_issues),
                    **drift,
                    "llm_calls": [asdict(u) for u in usage_records],
                }
            )

        retry_results.append(
            {
                "id": r_case["id"],
                "meeting_key": r_case["meeting_key"],
                "description": r_case["description"],
                "strategy": strategy_used,
                "median_latency_ms": _median_or_zero([r["latency_ms"] for r in run_records]),
                "median_completion_tokens": _median_or_zero(
                    [r["completion_tokens"] for r in run_records]
                ),
                "median_prompt_tokens": _median_or_zero([r["prompt_tokens"] for r in run_records]),
                "median_cached_tokens": _median_or_zero([r["cached_tokens"] for r in run_records]),
                "avg_drift_rate": round(
                    statistics.mean([r["drift_rate"] for r in run_records]),
                    4,
                ),
                "deterministic_pass_rate": round(
                    sum(1 for r in run_records if r["deterministic_passed_after"])
                    / len(run_records),
                    4,
                ),
                "runs": run_records,
            }
        )

    e2e_summary = {
        "meetings_count": len(e2e_results),
        "runs_per_meeting": graph_runs,
        "avg_cold_run1_latency_ms": _mean_or_zero(
            [r["cold_run1_latency_ms"] for r in e2e_results]
        ),
        "avg_cold_run1_cache_hit_rate": round(
            statistics.mean([r["cold_run1_cache_hit_rate"] for r in e2e_results]),
            4,
        )
        if e2e_results
        else 0.0,
        "avg_median_latency_ms": _mean_or_zero([r["median_latency_ms"] for r in e2e_results]),
        "avg_median_prompt_tokens": _mean_or_zero(
            [r["median_prompt_tokens"] for r in e2e_results]
        ),
        "avg_median_completion_tokens": _mean_or_zero(
            [r["median_completion_tokens"] for r in e2e_results]
        ),
        "avg_cache_hit_rate": round(
            statistics.mean([r["median_cache_hit_rate"] for r in e2e_results]),
            4,
        )
        if e2e_results
        else 0.0,
        "deterministic_pass_rate": round(
            statistics.mean([r["deterministic_pass_rate"] for r in e2e_results]),
            4,
        )
        if e2e_results
        else 0.0,
    }
    retry_summary = {
        "cases_count": len(retry_results),
        "runs_per_case": retry_runs,
        "strategy": retry_results[0]["strategy"] if retry_results else "unknown",
        "avg_median_latency_ms": _mean_or_zero([r["median_latency_ms"] for r in retry_results]),
        "avg_median_completion_tokens": _mean_or_zero(
            [r["median_completion_tokens"] for r in retry_results]
        ),
        "avg_drift_rate": round(
            statistics.mean([r["avg_drift_rate"] for r in retry_results]),
            4,
        )
        if retry_results
        else 0.0,
        "deterministic_pass_rate": round(
            statistics.mean([r["deterministic_pass_rate"] for r in retry_results]),
            4,
        )
        if retry_results
        else 0.0,
    }
    return {
        "e2e_summary": e2e_summary,
        "e2e_meetings": e2e_results,
        "retry_summary": retry_summary,
        "retry_cases": retry_results,
    }


def render_review_markdown(report: dict[str, Any]) -> str:
    """将单次 Eval 结果渲染为便于 3 分钟人工复核的 Markdown 报告"""
    lines: list[str] = [
        f"# MEET Agent Eval 复核报告（tag: `{report['tag']}`）",
        "",
        f"- 运行时间：`{report['created_at']}`",
        f"- LLM 模型：`{report['model']}` | Embedding 模型：`{report['embedding_model']}`",
        f"- 模式：`{report['mode']}`",
        "",
    ]

    rag = report.get("rag")
    if rag:
        s = rag["summary"]
        lines.extend(
            [
                f"## 1. RAG 评测汇总（{s['total_cases']} 题）",
                "",
                "| 指标 | 数值 |",
                "| :--- | :--- |",
                f"| 端到端问答准确率 | {s['answer_passed']}/{s['total_cases']} ({s['answer_accuracy'] * 100:.1f}%) |",
                f"| 检索事实命中率（知识题） | {s['context_hit_count']}/{s['knowledge_cases_count']} ({s['context_hit_rate'] * 100:.1f}%) |",
                f"| 无答案拒答准确率 | {s['refusal_accuracy'] * 100:.1f}% |",
                f"| 闲聊零检索门控率 | {s['chitchat_zero_retrieval_rate'] * 100:.1f}% |",
                f"| TTFT 中位数 | {s['median_ttft_ms']:.0f} ms |",
                f"| 总耗时中位数 | {s['median_latency_ms']:.0f} ms |",
                f"| 平均单问 Token | {s['avg_total_tokens']:.0f} |",
                "",
                "### 分题型准确率",
                "",
                "| 题型 | 通过数 | 问答准确率 | 检索事实命中率 |",
                "| :--- | :---: | :---: | :---: |",
            ]
        )
        for cat_info in s["by_category"].values():
            ctx_str = (
                f"{cat_info['context_hit_rate'] * 100:.1f}%"
                if cat_info["context_hit_rate"] is not None
                else "-"
            )
            lines.append(
                f"| {cat_info['label']} | {cat_info['answer_passed']}/{cat_info['total']} "
                f"| {cat_info['answer_accuracy'] * 100:.1f}% | {ctx_str} |"
            )

        lines.extend(
            [
                "",
                "### 逐题人工复核明细",
                "",
                "| 题号 | 题型 | 规则判分 | 检索命中 | 检索块数 | 提问 | 回答节选 | 未命中事实组 |",
                "| :--- | :--- | :---: | :---: | :---: | :--- | :--- | :--- |",
            ]
        )
        for item in rag["cases"]:
            verdict = "PASS" if item["answer_pass"] else "FAIL"
            ctx_flag = "-" if item["context_hit"] is None else ("YES" if item["context_hit"] else "NO")
            snippet = item["answer"].replace("\n", " ").replace("|", "\\|")[:140]
            missing = (
                ", ".join("/".join(g) for g in item["answer_missing_groups"])
                if item["answer_missing_groups"]
                else "-"
            )
            query_clean = item["query"].replace("|", "\\|")
            lines.append(
                f"| {item['id']} | {CATEGORY_LABELS.get(item['category'], item['category'])} "
                f"| {verdict} | {ctx_flag} | {item['retrieved_chunk_count']} "
                f"| {query_clean} | {snippet} | {missing} |"
            )
        lines.append("")

    graph = report.get("graph")
    if graph:
        es = graph["e2e_summary"]
        rs = graph["retry_summary"]
        lines.extend(
            [
                "## 2. Graph 评测汇总",
                "",
                "### A 组：3 场自然会议端到端（取中位数）",
                "",
                "| 会议 | 规模 | 字数 | 冷启动耗时 (ms) | 冷启动缓存命中率 | 中位总耗时 (ms) | 中位输入 Token | 中位输出 Token | 中位缓存命中率 | 硬校验通过率 |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for m in graph["e2e_meetings"]:
            cold_ms = m.get("cold_run1_latency_ms", m["median_latency_ms"])
            cold_cache = m.get("cold_run1_cache_hit_rate", m["median_cache_hit_rate"])
            lines.append(
                f"| {m['title']} | {m['size_tier']} | {m['input_chars']} "
                f"| {cold_ms:.0f} | {cold_cache * 100:.1f}% "
                f"| {m['median_latency_ms']:.0f} | {m['median_prompt_tokens']:.0f} "
                f"| {m['median_completion_tokens']:.0f} | {m['median_cache_hit_rate'] * 100:.1f}% "
                f"| {m['deterministic_pass_rate'] * 100:.1f}% |"
            )
        avg_cold_ms = es.get("avg_cold_run1_latency_ms", es["avg_median_latency_ms"])
        avg_cold_cache = es.get("avg_cold_run1_cache_hit_rate", es["avg_cache_hit_rate"])
        lines.append(
            f"| **整体均值** | - | - | **{avg_cold_ms:.0f}** | **{avg_cold_cache * 100:.1f}%** "
            f"| **{es['avg_median_latency_ms']:.0f}** "
            f"| **{es['avg_median_prompt_tokens']:.0f}** | **{es['avg_median_completion_tokens']:.0f}** "
            f"| **{es['avg_cache_hit_rate'] * 100:.1f}%** | **{es['deterministic_pass_rate'] * 100:.1f}%** |"
        )

        lines.extend(
            [
                "",
                f"### B 组：3 组强制重试回放（策略：`{rs['strategy']}`）",
                "",
                "| 用例 | 中位修复耗时 (ms) | 中位输出 Token | 未报错章节漂移率 | 修复后硬校验通过率 |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for rc in graph["retry_cases"]:
            lines.append(
                f"| {rc['id']} | {rc['median_latency_ms']:.0f} | {rc['median_completion_tokens']:.0f} "
                f"| {rc['avg_drift_rate'] * 100:.1f}% | {rc['deterministic_pass_rate'] * 100:.1f}% |"
            )
        lines.append(
            f"| **整体均值** | **{rs['avg_median_latency_ms']:.0f}** "
            f"| **{rs['avg_median_completion_tokens']:.0f}** "
            f"| **{rs['avg_drift_rate'] * 100:.1f}%** | **{rs['deterministic_pass_rate'] * 100:.1f}%** |"
        )
        lines.append("")

    return "\n".join(lines)


def _fmt_pct_delta(base_val: float, opt_val: float) -> str:
    """格式化百分比指标的百分点变化（如 +25.0pp）"""
    diff = (opt_val - base_val) * 100
    sign = "+" if diff >= 0 else ""
    return f"{sign}{diff:.1f}pp"


def _fmt_rel_delta(base_val: float, opt_val: float) -> str:
    """格式化耗时/Token 类指标的相对变化百分比（如 -68.4%）"""
    if base_val <= 0:
        return "N/A"
    pct = ((opt_val - base_val) / base_val) * 100
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.1f}%"


def render_comparison_markdown(
    baseline: dict[str, Any],
    optimized: dict[str, Any],
) -> str:
    """生成 Baseline vs Optimized 的 Markdown 对比报告"""
    lines: list[str] = [
        f"# Eval 前后对比报告：`{baseline['tag']}` vs `{optimized['tag']}`",
        "",
    ]

    if baseline.get("rag") and optimized.get("rag"):
        bs = baseline["rag"]["summary"]
        os_ = optimized["rag"]["summary"]
        lines.extend(
            [
                f"## RAG 对比（{os_['total_cases']} 题）",
                "",
                f"| 指标 | `{baseline['tag']}` | `{optimized['tag']}` | 变化 |",
                "| :--- | :---: | :---: | :---: |",
                f"| 端到端问答准确率 | {bs['answer_accuracy'] * 100:.1f}% | {os_['answer_accuracy'] * 100:.1f}% | {_fmt_pct_delta(bs['answer_accuracy'], os_['answer_accuracy'])} |",
                f"| 检索事实命中率（知识题） | {bs['context_hit_rate'] * 100:.1f}% | {os_['context_hit_rate'] * 100:.1f}% | {_fmt_pct_delta(bs['context_hit_rate'], os_['context_hit_rate'])} |",
                f"| 无答案拒答准确率 | {bs['refusal_accuracy'] * 100:.1f}% | {os_['refusal_accuracy'] * 100:.1f}% | {_fmt_pct_delta(bs['refusal_accuracy'], os_['refusal_accuracy'])} |",
                f"| 闲聊零检索门控率 | {bs['chitchat_zero_retrieval_rate'] * 100:.1f}% | {os_['chitchat_zero_retrieval_rate'] * 100:.1f}% | {_fmt_pct_delta(bs['chitchat_zero_retrieval_rate'], os_['chitchat_zero_retrieval_rate'])} |",
                f"| TTFT 中位数 (ms) | {bs['median_ttft_ms']:.0f} | {os_['median_ttft_ms']:.0f} | {_fmt_rel_delta(bs['median_ttft_ms'], os_['median_ttft_ms'])} |",
                f"| 总耗时中位数 (ms) | {bs['median_latency_ms']:.0f} | {os_['median_latency_ms']:.0f} | {_fmt_rel_delta(bs['median_latency_ms'], os_['median_latency_ms'])} |",
                f"| 平均单问 Token | {bs['avg_total_tokens']:.0f} | {os_['avg_total_tokens']:.0f} | {_fmt_rel_delta(bs['avg_total_tokens'], os_['avg_total_tokens'])} |",
                "",
                "### RAG 分题型准确率对比",
                "",
                f"| 题型 | `{baseline['tag']}` | `{optimized['tag']}` | 变化 |",
                "| :--- | :---: | :---: | :---: |",
            ]
        )
        for cat, label in CATEGORY_LABELS.items():
            b_cat = bs["by_category"].get(cat)
            o_cat = os_["by_category"].get(cat)
            if not b_cat or not o_cat:
                continue
            lines.append(
                f"| {label} | {b_cat['answer_accuracy'] * 100:.1f}% | {o_cat['answer_accuracy'] * 100:.1f}% "
                f"| {_fmt_pct_delta(b_cat['answer_accuracy'], o_cat['answer_accuracy'])} |"
            )
        lines.append("")

    if baseline.get("graph") and optimized.get("graph"):
        be = baseline["graph"]["e2e_summary"]
        oe = optimized["graph"]["e2e_summary"]
        br = baseline["graph"]["retry_summary"]
        or_ = optimized["graph"]["retry_summary"]
        b_cold_cache = be.get("avg_cold_run1_cache_hit_rate", be["avg_cache_hit_rate"])
        o_cold_cache = oe.get("avg_cold_run1_cache_hit_rate", oe["avg_cache_hit_rate"])
        b_cold_ms = be.get("avg_cold_run1_latency_ms", be["avg_median_latency_ms"])
        o_cold_ms = oe.get("avg_cold_run1_latency_ms", oe["avg_median_latency_ms"])
        lines.extend(
            [
                "## Graph 对比",
                "",
                f"| 指标 | `{baseline['tag']}` | `{optimized['tag']}` | 变化 |",
                "| :--- | :---: | :---: | :---: |",
                f"| A 组：冷启动 run 1 均耗时 (ms) | {b_cold_ms:.0f} | {o_cold_ms:.0f} | {_fmt_rel_delta(b_cold_ms, o_cold_ms)} |",
                f"| A 组：冷启动 run 1 跨节点缓存命中率 | {b_cold_cache * 100:.1f}% | {o_cold_cache * 100:.1f}% | {_fmt_pct_delta(b_cold_cache, o_cold_cache)} |",
                f"| A 组：端到端均中位耗时 (ms) | {be['avg_median_latency_ms']:.0f} | {oe['avg_median_latency_ms']:.0f} | {_fmt_rel_delta(be['avg_median_latency_ms'], oe['avg_median_latency_ms'])} |",
                f"| A 组：中位 Prefix Cache 命中率 | {be['avg_cache_hit_rate'] * 100:.1f}% | {oe['avg_cache_hit_rate'] * 100:.1f}% | {_fmt_pct_delta(be['avg_cache_hit_rate'], oe['avg_cache_hit_rate'])} |",
                f"| A 组：均中位输入 Token | {be['avg_median_prompt_tokens']:.0f} | {oe['avg_median_prompt_tokens']:.0f} | {_fmt_rel_delta(be['avg_median_prompt_tokens'], oe['avg_median_prompt_tokens'])} |",
                f"| A 组：均中位输出 Token | {be['avg_median_completion_tokens']:.0f} | {oe['avg_median_completion_tokens']:.0f} | {_fmt_rel_delta(be['avg_median_completion_tokens'], oe['avg_median_completion_tokens'])} |",
                f"| B 组：单轮重试输出 Token | {br['avg_median_completion_tokens']:.0f} | {or_['avg_median_completion_tokens']:.0f} | {_fmt_rel_delta(br['avg_median_completion_tokens'], or_['avg_median_completion_tokens'])} |",
                f"| B 组：单轮重试耗时 (ms) | {br['avg_median_latency_ms']:.0f} | {or_['avg_median_latency_ms']:.0f} | {_fmt_rel_delta(br['avg_median_latency_ms'], or_['avg_median_latency_ms'])} |",
                f"| B 组：未报错章节漂移率 | {br['avg_drift_rate'] * 100:.1f}% | {or_['avg_drift_rate'] * 100:.1f}% | {_fmt_pct_delta(br['avg_drift_rate'], or_['avg_drift_rate'])} |",
                "",
            ]
        )

    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description="MEET Agent 极简 Eval 评测与对比脚本")
    parser.add_argument(
        "--mode",
        choices=("rag", "graph", "all"),
        default="all",
        help="评测范围：rag / graph / all（默认 all）",
    )
    parser.add_argument(
        "--tag",
        required=True,
        help="本次评测结果标签，例如 baseline 或 optimized",
    )
    parser.add_argument(
        "--compare",
        default=None,
        help="可选：指定历史标签（如 baseline），自动输出前后对比表",
    )
    parser.add_argument(
        "--reset-seed",
        action="store_true",
        help="强制清空并重新向量化导入评测账号数据",
    )
    parser.add_argument(
        "--graph-runs",
        type=int,
        default=2,
        help="Graph A 组每场自然会议重复运行次数（取中位数，默认 2）",
    )
    parser.add_argument(
        "--retry-runs",
        type=int,
        default=2,
        help="Graph B 组每组强制重试重复运行次数（取中位数，默认 2）",
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=DEFAULT_CASES_PATH,
        help="评测集 JSON 路径（默认 backend/evals/cases.json）",
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="结果输出目录（默认 backend/evals/results）",
    )
    return parser.parse_args(argv)


async def async_main(args: argparse.Namespace) -> None:
    """Eval 主异步执行入口：跑评测、落盘 JSON 与人工复核报告、按需生成对比表"""
    dataset = load_eval_dataset(args.cases)
    report: dict[str, Any] = {
        "tag": args.tag,
        "mode": args.mode,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model": settings.llm_model,
        "embedding_model": settings.embedding_model,
        "rag": None,
        "graph": None,
    }

    try:
        if args.mode in ("rag", "all"):
            report["rag"] = await run_rag_eval(dataset, reset_seed=args.reset_seed)
        if args.mode in ("graph", "all"):
            report["graph"] = await run_graph_eval(
                dataset,
                graph_runs=args.graph_runs,
                retry_runs=args.retry_runs,
            )
    finally:
        await engine.dispose()

    args.results_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.results_dir / f"{args.tag}.json"
    review_path = args.results_dir / f"{args.tag}_review.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    review_md = render_review_markdown(report)
    review_path.write_text(review_md, encoding="utf-8")

    print(f"\n[Done] 明细 JSON 已保存：{json_path}")
    print(f"[Done] 人工复核报告已保存：{review_path}")

    if args.compare:
        base_path = args.results_dir / f"{args.compare}.json"
        if not base_path.exists():
            print(f"[Warn] 未找到对比基线文件：{base_path}，跳过对比表生成。")
            return
        baseline_report = json.loads(base_path.read_text(encoding="utf-8"))
        compare_md = render_comparison_markdown(baseline_report, report)
        compare_path = args.results_dir / f"compare_{args.compare}_vs_{args.tag}.md"
        compare_path.write_text(compare_md, encoding="utf-8")
        print(f"[Done] 前后对比报告已保存：{compare_path}\n")
        print(compare_md)


def main() -> None:
    """命令行同步入口（兼容 Windows UTF-8 输出）"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
