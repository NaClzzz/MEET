import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Literal, cast
from uuid import uuid4

from fastapi import HTTPException, status
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.minutes_graph import (
    MaterialSegmentContext,
    MeetingMeta,
    invoke_minutes_graph,
)
from app.agents.minutes_revision_graph import (
    has_pending_revision_interrupt,
    resume_minutes_revision_graph,
    start_minutes_revision_graph,
)
from app.core.checkpointer import (
    delete_checkpointer_threads,
    minutes_checkpointer_manager,
)
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.errors import AppError, sanitize_upstream_error
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
from app.models.meeting_minutes import MeetingMinutes
from app.models.minutes_revision import MinutesRevision
from app.models.transcription_task import TranscriptionTask
from app.providers.embedding import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.rag.chunker import build_meeting_knowledge_chunks
from app.schemas.minutes import (
    MAX_CITATIONS_PER_ITEM,
    MeetingMinutesResponse,
    MinutesActionItem,
    MinutesActiveRevisionResponse,
    MinutesCitation,
    MinutesGenerationStage,
    MinutesOverview,
    MinutesQualityReport,
    MinutesRevisionPatchPayload,
    MinutesRevisionPreviewPayload,
    MinutesRevisionStage,
    MinutesRevisionStatus,
    MinutesSectionItem,
    MinutesStatus,
    MinutesUpdateRequest,
    build_citation_from_segment,
    generate_action_item_id,
    generate_section_id,
    normalize_stored_citations,
    normalize_stored_key_decisions,
)
from app.services.meeting_service import get_owned_meeting

logger = logging.getLogger(__name__)

# 允许直接展示给用户的受控纪要业务提示白名单
_SAFE_MINUTES_BUSINESS_MESSAGES = {
    "所选资料不包含有效文本片段，无法生成纪要",
    "生成结果未满足基本结构要求，请重试",
    "局部修订未能生成符合结构要求的变更方案，请调整指令后重试",
}

# 处于写互斥期的活跃局部修订状态集合
_ACTIVE_REVISION_STATUSES = ("running", "awaiting_confirmation")


def _format_minutes_error(exc: Exception) -> str:
    """将后台纪要生成异常脱敏为受控可读中文提示，禁止透传原始 SDK 或底层堆栈"""
    raw = str(exc).strip()
    if raw in _SAFE_MINUTES_BUSINESS_MESSAGES:
        return raw
    return sanitize_upstream_error(
        exc,
        fallback="纪要生成失败，请稍后重试",
        timeout_message="纪要生成调用模型超时，请稍后重试",
    )[:1000]


def _format_revision_error(exc: Exception) -> str:
    """将后台局部修订异常脱敏为受控可读中文提示，禁止透传原始 SDK 或底层堆栈"""
    raw = str(exc).strip()
    if raw in _SAFE_MINUTES_BUSINESS_MESSAGES:
        return raw
    return sanitize_upstream_error(
        exc,
        fallback="AI 局部修订失败，请调整指令后重试",
        timeout_message="AI 局部修订调用模型超时，请稍后重试",
    )[:1000]


def _to_active_revision_response(revision: MinutesRevision) -> MinutesActiveRevisionResponse:
    """将 MinutesRevision ORM 实体组装为前端透出的活跃修订 DTO"""
    patch_model: MinutesRevisionPatchPayload | None = None
    if revision.patch_payload is not None:
        try:
            patch_model = MinutesRevisionPatchPayload.model_validate(revision.patch_payload)
        except Exception:
            logger.warning(
                "解析历史修订 patch_payload 失败 (revision_id=%s)",
                revision.revision_id,
                exc_info=True,
            )

    preview_model: MinutesRevisionPreviewPayload | None = None
    if revision.preview_payload is not None:
        try:
            preview_model = MinutesRevisionPreviewPayload.model_validate(revision.preview_payload)
        except Exception:
            logger.warning(
                "解析历史修订 preview_payload 失败 (revision_id=%s)",
                revision.revision_id,
                exc_info=True,
            )

    return MinutesActiveRevisionResponse(
        revision_id=revision.revision_id,
        thread_id=revision.thread_id,
        status=cast(MinutesRevisionStatus, revision.status),
        stage=cast(MinutesRevisionStage, revision.stage),
        instruction=revision.instruction,
        change_summary=revision.change_summary,
        patch=patch_model,
        preview=preview_model,
        validation_warnings=[str(w) for w in (revision.validation_warnings or [])],
        retry_count=revision.retry_count,
        error_message=revision.error_message,
        created_at=revision.created_at,
        updated_at=revision.updated_at,
        resolved_at=revision.resolved_at,
    )


async def _load_visible_revision(
    db: AsyncSession,
    minutes: MeetingMinutes,
) -> MinutesActiveRevisionResponse | None:
    """加载需透出至纪要详情的当前活跃修订（running/awaiting_confirmation 或同基线最近失败记录）"""
    latest = await db.scalar(
        select(MinutesRevision)
        .where(MinutesRevision.minutes_id == minutes.id)
        .order_by(MinutesRevision.id.desc())
        .limit(1)
    )
    if latest is None:
        return None
    if latest.status in _ACTIVE_REVISION_STATUSES:
        return _to_active_revision_response(latest)
    if (
        latest.status == "failed"
        and minutes.status == "draft"
        and latest.base_updated_at == minutes.updated_at
    ):
        return _to_active_revision_response(latest)
    return None


async def _get_active_revision_for_update(
    db: AsyncSession,
    minutes_id: int,
) -> MinutesRevision | None:
    """在既有 Meeting -> MeetingMinutes 行锁内查询并锁定当前活跃修订记录"""
    return await db.scalar(
        select(MinutesRevision)
        .where(
            MinutesRevision.minutes_id == minutes_id,
            MinutesRevision.status.in_(_ACTIVE_REVISION_STATUSES),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _to_minutes_response(
    minutes: MeetingMinutes,
    active_revision: MinutesActiveRevisionResponse | None = None,
) -> MeetingMinutesResponse:
    """将 MeetingMinutes ORM 实体组装为前后端响应 DTO（兼容历史无引用及字符串结论格式）"""
    sections = [
        MinutesSectionItem(
            id=str(item.get("id") or generate_section_id()),
            title=str(item.get("title") or ""),
            overview=str(item.get("overview") or ""),
            detail=str(item.get("detail") or ""),
            citations=normalize_stored_citations(item.get("citations")),
        )
        for item in (minutes.sections or [])
        if isinstance(item, dict)
    ]
    action_items = [
        MinutesActionItem(
            id=str(item.get("id") or generate_action_item_id()),
            title=str(item.get("title") or ""),
            assignee=item.get("assignee"),
            due_date=item.get("due_date"),
            citations=normalize_stored_citations(item.get("citations")),
        )
        for item in (minutes.action_items_draft or [])
        if isinstance(item, dict)
    ]
    quality_report: MinutesQualityReport | None = None
    if minutes.quality_report is not None:
        try:
            quality_report = MinutesQualityReport.model_validate(minutes.quality_report)
        except Exception:
            logger.warning("解析历史 quality_report 失败 (minutes_id=%s)", minutes.id, exc_info=True)

    return MeetingMinutesResponse(
        id=minutes.id,
        meeting_id=minutes.meeting_id,
        status=cast(MinutesStatus, minutes.status),
        generation_stage=cast(MinutesGenerationStage | None, minutes.generation_stage),
        source_material_ids=[int(mid) for mid in (minutes.source_material_ids or [])],
        overview=MinutesOverview(
            summary=minutes.summary or "",
            key_decisions=normalize_stored_key_decisions(minutes.key_decisions),
        ),
        sections=sections,
        action_items=action_items,
        quality_report=quality_report,
        active_revision=active_revision,
        error_message=minutes.error_message,
        archived_at=minutes.archived_at,
        created_at=minutes.created_at,
        updated_at=minutes.updated_at,
    )


async def _list_ready_material_ids(db: AsyncSession, meeting_id: int) -> list[int]:
    """查询指定会议下所有已就绪（含片段的 Markdown 或已完成转写的音视频）资料 ID"""
    seg_count_subq = (
        select(
            MaterialSegment.material_id.label("material_id"),
            func.count(MaterialSegment.id).label("segment_count"),
        )
        .where(MaterialSegment.meeting_id == meeting_id)
        .group_by(MaterialSegment.material_id)
        .subquery()
    )

    stmt = (
        select(
            Material.id,
            Material.material_type,
            TranscriptionTask.status,
            func.coalesce(seg_count_subq.c.segment_count, 0),
        )
        .outerjoin(TranscriptionTask, TranscriptionTask.material_id == Material.id)
        .outerjoin(seg_count_subq, seg_count_subq.c.material_id == Material.id)
        .where(Material.meeting_id == meeting_id)
        .order_by(Material.created_at.asc(), Material.id.asc())
    )
    rows = (await db.execute(stmt)).all()

    ready_ids: list[int] = []
    for material_id, material_type, task_status, seg_count in rows:
        if int(seg_count) <= 0:
            continue
        if material_type == "markdown" or task_status == "completed":
            ready_ids.append(int(material_id))
    return ready_ids


async def _load_segments_for_materials(
    db: AsyncSession,
    meeting_id: int,
    material_ids: list[int],
) -> list[MaterialSegmentContext]:
    """加载指定会议下选定资料的全部原子片段，供纪要生成与归档切片使用"""
    if not material_ids:
        return []
    stmt = (
        select(MaterialSegment, Material.original_filename)
        .join(Material, MaterialSegment.material_id == Material.id)
        .where(
            MaterialSegment.meeting_id == meeting_id,
            MaterialSegment.material_id.in_(material_ids),
        )
        .order_by(MaterialSegment.material_id.asc(), MaterialSegment.seq.asc(), MaterialSegment.id.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        MaterialSegmentContext(
            segment_id=seg.id,
            material_id=seg.material_id,
            filename=filename,
            source_type=cast(Literal["transcript", "markdown"], seg.source_type),
            seq=seg.seq,
            speaker=seg.speaker,
            start_ms=seg.start_ms,
            end_ms=seg.end_ms,
            heading=seg.heading,
            text=seg.text,
        )
        for seg, filename in rows
    ]


def _build_segment_fingerprints(
    segments: list[MaterialSegmentContext],
) -> dict[int, tuple[tuple[int, str | None, str | None, str], ...]]:
    """按资料 ID 构造参与归档的片段内容指纹，用于归档阶段三复核逐字稿/文档是否发生并发变更"""
    grouped: dict[int, list[tuple[int, str | None, str | None, str]]] = {}
    for seg in segments:
        grouped.setdefault(seg["material_id"], []).append(
            (seg["segment_id"], seg["speaker"], seg["heading"], seg["text"])
        )
    return {mid: tuple(items) for mid, items in grouped.items()}


async def _load_meeting_segment_map(
    db: AsyncSession,
    meeting_id: int,
) -> dict[int, MaterialSegmentContext]:
    """加载指定会议下全部现存资料片段并按 segment_id 建索引，用于编辑提交时的引用防伪校验"""
    stmt = (
        select(MaterialSegment, Material.original_filename)
        .join(Material, MaterialSegment.material_id == Material.id)
        .where(MaterialSegment.meeting_id == meeting_id)
    )
    rows = (await db.execute(stmt)).all()
    return {
        seg.id: MaterialSegmentContext(
            segment_id=seg.id,
            material_id=seg.material_id,
            filename=filename,
            source_type=cast(Literal["transcript", "markdown"], seg.source_type),
            seq=seg.seq,
            speaker=seg.speaker,
            start_ms=seg.start_ms,
            end_ms=seg.end_ms,
            heading=seg.heading,
            text=seg.text,
        )
        for seg, filename in rows
    }


def _collect_existing_citation_snapshots(minutes: MeetingMinutes) -> dict[int, dict]:
    """收集当前已落库纪要中的历史引用快照，用于原资料被删除后编辑保存时仍能保留合法快照"""
    snapshots: dict[int, dict] = {}
    for decision in normalize_stored_key_decisions(minutes.key_decisions):
        for cite in decision.citations:
            snapshots.setdefault(cite.segment_id, cite.model_dump())
    for sec in minutes.sections or []:
        if isinstance(sec, dict):
            for cite in normalize_stored_citations(sec.get("citations")):
                snapshots.setdefault(cite.segment_id, cite.model_dump())
    for item in minutes.action_items_draft or []:
        if isinstance(item, dict):
            for cite in normalize_stored_citations(item.get("citations")):
                snapshots.setdefault(cite.segment_id, cite.model_dump())
    return snapshots


def _sanitize_submitted_citations(
    submitted: list[MinutesCitation],
    live_segments: dict[int, MaterialSegmentContext],
    existing_snapshots: dict[int, dict],
) -> list[dict]:
    """校验并净化编辑提交的引用列表：仅允许本会议现存片段或已落库快照，过滤伪造引用并按真值回填"""
    result: list[dict] = []
    seen: set[int] = set()
    for cite in submitted:
        if cite.segment_id in seen:
            continue
        if cite.segment_id in live_segments:
            seen.add(cite.segment_id)
            result.append(build_citation_from_segment(live_segments[cite.segment_id]).model_dump())
        elif cite.segment_id in existing_snapshots:
            seen.add(cite.segment_id)
            result.append(dict(existing_snapshots[cite.segment_id]))
        if len(result) >= MAX_CITATIONS_PER_ITEM:
            break
    return result


async def get_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> MeetingMinutesResponse | None:
    """获取本人会议下的纪要详情，尚未生成时返回 None"""
    await get_owned_meeting(db, meeting_id, user_id)
    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
    )
    if minutes is None:
        return None
    active_revision = await _load_visible_revision(db, minutes)
    return _to_minutes_response(minutes, active_revision=active_revision)


async def start_minutes_generation(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    material_ids: list[int] | None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> tuple[MeetingMinutesResponse, list[int], str]:
    """按 Meeting -> MeetingMinutes 行锁互斥受理初次或覆盖重生成，签发本轮 generation_id"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)

    existing = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is not None and existing.status == "generating":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在生成中，请勿重复提交",
        )
    active_revision = (
        await _get_active_revision_for_update(db, existing.id) if existing is not None else None
    )
    if active_revision is not None and active_revision.status == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在 AI 局部修订中，请稍后再重新生成",
        )

    ready_ids = await _list_ready_material_ids(db, meeting_id)
    ready_set = set(ready_ids)

    if material_ids is None:
        resolved_ids = ready_ids
        if not resolved_ids:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="当前会议暂无已就绪资料，请先上传 Markdown 或完成音视频转写",
            )
    else:
        deduped = list(dict.fromkeys(material_ids))
        if not deduped:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="请至少选择一份已就绪资料",
            )
        invalid_ids = [mid for mid in deduped if mid not in ready_set]
        if invalid_ids:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="所选资料不存在或尚未完成转写与解析",
            )
        resolved_ids = deduped

    generation_id = str(uuid4())
    now = datetime.now(timezone.utc)
    superseded_thread_ids: list[str] = []
    if existing is not None:
        if active_revision is not None and active_revision.status == "awaiting_confirmation":
            active_revision.status = "superseded"
            active_revision.resolved_at = now
            active_revision.updated_at = now
            superseded_thread_ids.append(active_revision.thread_id)
        if existing.status == "archived":
            await db.execute(delete(ActionItem).where(ActionItem.meeting_id == meeting_id))
            await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))
            existing.archived_at = None
        existing.status = "generating"
        existing.generation_id = generation_id
        existing.generation_stage = "PREPARING_INPUT"
        existing.quality_report = None
        existing.source_material_ids = resolved_ids
        existing.error_message = None
        existing.updated_at = now
        minutes = existing
    else:
        minutes = MeetingMinutes(
            meeting_id=meeting_id,
            status="generating",
            generation_id=generation_id,
            generation_stage="PREPARING_INPUT",
            quality_report=None,
            source_material_ids=resolved_ids,
            summary="",
            key_decisions=[],
            sections=[],
            action_items_draft=[],
            error_message=None,
            archived_at=None,
        )
        db.add(minutes)

    await db.flush()
    dto = _to_minutes_response(minutes)
    await db.commit()
    if superseded_thread_ids:
        await delete_checkpointer_threads(checkpointer, superseded_thread_ids)
    return dto, resolved_ids, generation_id


async def _update_minutes_stage(
    minutes_id: int,
    generation_id: str,
    stage: MinutesGenerationStage,
) -> None:
    """在独立短事务内按 (minutes_id, generation_id, generating) 条件更新生成阶段"""
    async with async_session_factory() as db:
        await db.execute(
            update(MeetingMinutes)
            .where(
                MeetingMinutes.id == minutes_id,
                MeetingMinutes.generation_id == generation_id,
                MeetingMinutes.status == "generating",
            )
            .values(generation_stage=stage)
        )
        await db.commit()


async def _mark_minutes_failed(
    minutes_id: int,
    generation_id: str,
    error_message: str,
) -> None:
    """在独立短事务内按 (minutes_id, generation_id, generating) 条件将本轮纪要置为失败态"""
    async with async_session_factory() as db:
        await db.execute(
            update(MeetingMinutes)
            .where(
                MeetingMinutes.id == minutes_id,
                MeetingMinutes.generation_id == generation_id,
                MeetingMinutes.status == "generating",
            )
            .values(
                status="failed",
                generation_stage="FAILED",
                error_message=error_message[:1000],
                updated_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()


async def run_minutes_generation(
    meeting_id: int,
    minutes_id: int,
    generation_id: str,
    material_ids: list[int],
    llm_provider: LLMProvider,
) -> None:
    """后台异步执行双层 Critic 自检 LangGraph，启动前与落库前均校验 generation_id 所有权"""
    try:
        async with async_session_factory() as db:
            meeting = await db.scalar(select(Meeting).where(Meeting.id == meeting_id))
            minutes = await db.scalar(
                select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
            )
            if (
                meeting is None
                or minutes is None
                or minutes.status != "generating"
                or minutes.generation_id != generation_id
            ):
                logger.info(
                    "跳过已失效的纪要生成任务 (meeting_id=%s, minutes_id=%s, generation_id=%s)",
                    meeting_id,
                    minutes_id,
                    generation_id,
                )
                return
            meeting_meta = MeetingMeta(
                title=meeting.title,
                start_time=meeting.start_time.isoformat() if meeting.start_time else None,
                end_time=meeting.end_time.isoformat() if meeting.end_time else None,
                host=meeting.host,
                participants=meeting.participants,
                agenda=meeting.agenda,
            )
            segments = await _load_segments_for_materials(db, meeting_id, material_ids)

        if not segments:
            raise RuntimeError("所选资料不包含有效文本片段，无法生成纪要")

        output = await invoke_minutes_graph(
            llm_provider=llm_provider,
            meeting_meta=meeting_meta,
            segments=segments,
            on_stage_change=lambda stage: _update_minutes_stage(minutes_id, generation_id, stage),
        )

        # 终态短写事务：按 Meeting -> MeetingMinutes 顺序加行锁并复核 generation_id 所有权
        async with async_session_factory() as db:
            locked_meeting = await db.scalar(
                select(Meeting).where(Meeting.id == meeting_id).with_for_update()
            )
            if locked_meeting is None:
                await db.rollback()
                return
            current = await db.scalar(
                select(MeetingMinutes)
                .where(MeetingMinutes.id == minutes_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                current is None
                or current.status != "generating"
                or current.generation_id != generation_id
            ):
                logger.warning(
                    "丢弃迟到的纪要生成结果 (meeting_id=%s, minutes_id=%s, generation_id=%s)",
                    meeting_id,
                    minutes_id,
                    generation_id,
                )
                await db.rollback()
                return

            current.summary = output.overview.summary
            current.key_decisions = [item.model_dump() for item in output.overview.key_decisions]
            current.sections = [sec.model_dump() for sec in output.sections]
            current.action_items_draft = [item.model_dump() for item in output.action_items]
            current.quality_report = output.quality_report.model_dump()
            current.generation_stage = output.final_stage
            current.status = "draft"
            current.error_message = None
            current.archived_at = None
            current.updated_at = datetime.now(timezone.utc)
            await db.commit()

        logger.info(
            "纪要生成完成 (meeting_id=%s, minutes_id=%s, generation_id=%s, outcome=%s, critic_rounds=%s, retry_count=%s, critic_passed=%s, exhausted=%s, selected_attempt=%s, total_ms=%s)",
            meeting_id,
            minutes_id,
            generation_id,
            output.quality_report.outcome,
            output.quality_report.critic_rounds,
            output.quality_report.retry_count,
            output.quality_report.critic_passed,
            output.quality_report.exhausted,
            output.quality_report.selected_attempt,
            output.quality_report.stage_timings_ms.total_ms,
        )
    except Exception as exc:
        logger.exception(
            "后台纪要生成失败 (meeting_id=%s, minutes_id=%s, generation_id=%s)",
            meeting_id,
            minutes_id,
            generation_id,
        )
        await _mark_minutes_failed(minutes_id, generation_id, _format_minutes_error(exc))


async def update_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    payload: MinutesUpdateRequest,
) -> MeetingMinutesResponse:
    """按 Meeting -> MeetingMinutes 行锁互斥保存草稿态人工编辑内容并净化引用快照"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许编辑，已归档纪要请先解除归档",
        )
    active_revision = await _get_active_revision_for_update(db, minutes.id)
    if active_revision is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前存在进行中或待确认的 AI 局部修订，请先应用或放弃后再编辑",
        )
    if payload.base_updated_at is not None:
        expected_ts = (
            payload.base_updated_at.astimezone(timezone.utc)
            if payload.base_updated_at.tzinfo is not None
            else payload.base_updated_at.replace(tzinfo=timezone.utc)
        )
        current_ts = (
            minutes.updated_at.astimezone(timezone.utc)
            if minutes.updated_at.tzinfo is not None
            else minutes.updated_at.replace(tzinfo=timezone.utc)
        )
        if expected_ts != current_ts:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="编辑期间纪要内容已被更新，请刷新核对后再保存",
            )

    live_segments = await _load_meeting_segment_map(db, meeting_id)
    existing_snapshots = _collect_existing_citation_snapshots(minutes)
    previous_dto = _to_minutes_response(minutes)
    previous_content = (
        previous_dto.overview.model_dump(),
        [sec.model_dump() for sec in previous_dto.sections],
        [item.model_dump() for item in previous_dto.action_items],
    )

    next_key_decisions = [
        {
            "id": dec.id,
            "text": dec.text,
            "citations": _sanitize_submitted_citations(
                dec.citations, live_segments, existing_snapshots
            ),
        }
        for dec in payload.overview.key_decisions
    ]
    next_sections = [
        {
            "id": sec.id,
            "title": sec.title,
            "overview": sec.overview,
            "detail": sec.detail,
            "citations": _sanitize_submitted_citations(
                sec.citations, live_segments, existing_snapshots
            ),
        }
        for sec in payload.sections
    ]
    next_action_items = [
        {
            "id": item.id,
            "title": item.title,
            "assignee": item.assignee,
            "due_date": item.due_date,
            "citations": _sanitize_submitted_citations(
                item.citations, live_segments, existing_snapshots
            ),
        }
        for item in payload.action_items
    ]

    next_content = (
        {"summary": payload.overview.summary, "key_decisions": next_key_decisions},
        next_sections,
        next_action_items,
    )

    minutes.summary = payload.overview.summary
    minutes.key_decisions = next_key_decisions
    minutes.sections = next_sections
    minutes.action_items_draft = next_action_items
    if next_content != previous_content and isinstance(minutes.quality_report, dict):
        minutes.quality_report = {**minutes.quality_report, "stale_after_edit": True}
    minutes.updated_at = datetime.now(timezone.utc)
    await db.flush()
    dto = _to_minutes_response(minutes)
    await db.commit()
    return dto


async def archive_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    embedding_provider: EmbeddingProvider,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> MeetingMinutesResponse:
    """三阶段同步一键归档：记录输入快照并释放读事务 -> 锁外分批向量化 -> 锁 Meeting->Minutes 复核快照落库"""
    meeting = await get_owned_meeting(db, meeting_id, user_id)
    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许归档",
        )
    stage1_active_revision = await db.scalar(
        select(MinutesRevision.id).where(
            MinutesRevision.minutes_id == minutes.id,
            MinutesRevision.status.in_(_ACTIVE_REVISION_STATUSES),
        )
    )
    if stage1_active_revision is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前存在进行中或待确认的 AI 局部修订，请先应用或放弃后再归档",
        )

    expected_meeting_title = meeting.title
    expected_minutes_id = minutes.id
    expected_updated_at = minutes.updated_at
    dto = _to_minutes_response(minutes)
    # 归档前校验待办字段长度与数据库 VARCHAR(64) 对齐，防止历史超长草稿触发 500
    for idx, item in enumerate(dto.action_items):
        if (
            len(item.id) > 64
            or (item.assignee is not None and len(item.assignee) > 64)
            or (item.due_date is not None and len(item.due_date) > 64)
        ):
            raise AppError(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="VALIDATION_ERROR",
                message="待办事项的负责人、截止时间或标识不能超过 64 个字符，请先编辑修订后再归档",
                fields=[{"field": f"action_items.{idx}", "message": "字段长度不能超过 64 个字符"}],
            )
    # 仅读取仍存在的 source_material_ids 对应片段，期间被删除的资料自动跳过
    segments = await _load_segments_for_materials(db, meeting_id, dto.source_material_ids)
    initial_fingerprints = _build_segment_fingerprints(segments)
    initial_material_ids = sorted(initial_fingerprints.keys())
    # 调用外部 Embedding 前主动结束读事务并归还连接，避免长事务占用连接池
    await db.rollback()

    chunk_drafts = build_meeting_knowledge_chunks(
        meeting_id=meeting_id,
        meeting_title=expected_meeting_title,
        overview=dto.overview,
        sections=dto.sections,
        segments=segments,
    )

    try:
        vectors = await asyncio.wait_for(
            embedding_provider.embed_texts([chunk.content for chunk in chunk_drafts]),
            timeout=settings.archive_embedding_timeout_seconds,
        )
    except TimeoutError as exc:
        logger.warning(
            "纪要归档向量化超时 (meeting_id=%s, timeout=%.1fs)",
            meeting_id,
            settings.archive_embedding_timeout_seconds,
        )
        raise AppError(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            code="GATEWAY_TIMEOUT",
            message="归档向量化超时，请稍后重试",
        ) from exc
    except Exception as exc:
        logger.exception("纪要归档向量化失败 (meeting_id=%s)", meeting_id)
        raise AppError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            code="BAD_GATEWAY",
            message=sanitize_upstream_error(
                exc,
                fallback="归档向量化失败，请稍后重试",
                timeout_message="归档向量化超时，请稍后重试",
            ),
        ) from exc

    if is_disconnected is not None and await is_disconnected():
        logger.warning("客户端在向量化阶段已断开连接，放弃提交归档 (meeting_id=%s)", meeting_id)
        raise HTTPException(
            status_code=499,
            detail="客户端已取消归档请求",
        )

    # 阶段三独立短写事务：按 Meeting -> MeetingMinutes 顺序加锁并复核输入快照
    locked_meeting = await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    locked_minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_minutes is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if locked_minutes.id != expected_minutes_id:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="归档期间纪要已重新生成，请刷新后重试",
        )
    if locked_minutes.status != "draft":
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许归档",
        )
    stage3_active_revision = await _get_active_revision_for_update(db, locked_minutes.id)
    if stage3_active_revision is not None:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="归档期间存在进行中或待确认的 AI 局部修订，请先处理后再归档",
        )
    if locked_minutes.updated_at != expected_updated_at:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="归档期间纪要内容已变更，请刷新后重试",
        )
    if locked_meeting.title != expected_meeting_title:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="归档期间会议主题已变更，请刷新后重试",
        )

    # 复核参与归档的原始资料与片段：已删资料成对剔除切片与向量平滑跳过，现存资料片段变更则 409
    alive_material_ids: set[int] = set()
    if initial_material_ids:
        alive_rows = (
            await db.scalars(
                select(Material.id).where(
                    Material.meeting_id == meeting_id,
                    Material.id.in_(initial_material_ids),
                )
            )
        ).all()
        alive_material_ids = {int(mid) for mid in alive_rows}
        if alive_material_ids:
            current_segments = await _load_segments_for_materials(
                db, meeting_id, sorted(alive_material_ids)
            )
            current_fingerprints = _build_segment_fingerprints(current_segments)
            for mid in alive_material_ids:
                if current_fingerprints.get(mid) != initial_fingerprints.get(mid):
                    await db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="归档期间原始资料内容已变更，请刷新后重试",
                    )

    filtered_pairs = [
        (chunk, vector)
        for chunk, vector in zip(chunk_drafts, vectors, strict=True)
        if chunk.material_id is None or chunk.material_id in alive_material_ids
    ]

    await db.execute(delete(ActionItem).where(ActionItem.meeting_id == meeting_id))
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))

    for item in dto.action_items:
        db.add(
            ActionItem(
                meeting_id=meeting_id,
                minutes_id=locked_minutes.id,
                client_item_id=item.id,
                title=item.title,
                assignee=item.assignee,
                due_date=item.due_date,
                status="pending",
            )
        )

    for chunk, vector in filtered_pairs:
        db.add(
            KnowledgeChunk(
                meeting_id=chunk.meeting_id,
                material_id=chunk.material_id,
                source_type=chunk.source_type,
                chunk_index=chunk.chunk_index,
                speaker=chunk.speaker,
                start_ms=chunk.start_ms,
                end_ms=chunk.end_ms,
                heading=chunk.heading,
                content=chunk.content,
                embedding=vector,
            )
        )

    now = datetime.now(timezone.utc)
    locked_minutes.status = "archived"
    locked_minutes.archived_at = now
    locked_minutes.error_message = None
    locked_minutes.updated_at = now
    await db.flush()
    result_dto = _to_minutes_response(locked_minutes)
    await db.commit()
    return result_dto


async def unarchive_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> MeetingMinutesResponse:
    """按 Meeting -> MeetingMinutes 行锁互斥解除归档：清空该会议待办与向量切片并退回 draft"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status != "archived":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅已归档状态的纪要允许解除归档",
        )

    await db.execute(delete(ActionItem).where(ActionItem.meeting_id == meeting_id))
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))
    minutes.status = "draft"
    minutes.archived_at = None
    minutes.updated_at = datetime.now(timezone.utc)
    await db.flush()
    dto = _to_minutes_response(minutes)
    await db.commit()
    return dto


async def delete_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> None:
    """按 Meeting -> MeetingMinutes 行锁互斥删除非生成/非修订中的纪要并清理待办、向量切片与检查点"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status == "generating":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在生成中，暂不支持删除",
        )
    active_revision = await _get_active_revision_for_update(db, minutes.id)
    if active_revision is not None and active_revision.status == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在 AI 局部修订中，暂不支持删除",
        )

    thread_ids = list(
        (
            await db.scalars(
                select(MinutesRevision.thread_id).where(MinutesRevision.minutes_id == minutes.id)
            )
        ).all()
    )
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))
    await db.delete(minutes)
    await db.commit()
    await delete_checkpointer_threads(checkpointer, thread_ids)


async def start_minutes_revision(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    instruction: str,
) -> tuple[MeetingMinutesResponse, int, str, str]:
    """按 Meeting -> MeetingMinutes 行锁受理单轮自然语言局部修订，返回 (纪要DTO, minutes_id, revision_id, thread_id)"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要支持 AI 局部修订，已归档纪要请先解除归档",
        )
    active_revision = await _get_active_revision_for_update(db, minutes.id)
    if active_revision is not None:
        detail = (
            "已有 AI 局部修订正在执行中，请稍候"
            if active_revision.status == "running"
            else "存在尚未确认的 AI 局部修订，请先应用或放弃后再发起新修订"
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    revision_id = str(uuid4())
    thread_id = f"minutes-rev-{meeting_id}-{revision_id}"
    now = datetime.now(timezone.utc)
    revision = MinutesRevision(
        revision_id=revision_id,
        meeting_id=meeting_id,
        minutes_id=minutes.id,
        thread_id=thread_id,
        status="running",
        stage="PREPARING_REVISION",
        instruction=instruction,
        base_updated_at=minutes.updated_at,
        validation_warnings=[],
        retry_count=0,
        created_by=user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(revision)
    await db.flush()
    dto = _to_minutes_response(minutes, active_revision=_to_active_revision_response(revision))
    await db.commit()
    return dto, minutes.id, revision_id, thread_id


async def _update_revision_stage(
    revision_id: str,
    stage: MinutesRevisionStage,
) -> None:
    """在独立短事务内按 (revision_id, status='running') 条件更新局部修订阶段"""
    async with async_session_factory() as db:
        await db.execute(
            update(MinutesRevision)
            .where(
                MinutesRevision.revision_id == revision_id,
                MinutesRevision.status == "running",
            )
            .values(stage=stage, updated_at=datetime.now(timezone.utc))
        )
        await db.commit()


async def _mark_revision_failed(
    revision_id: str,
    error_message: str,
) -> None:
    """在独立短事务内按 (revision_id, status='running') 条件将修订置为失败态（不触碰原草稿）"""
    now = datetime.now(timezone.utc)
    async with async_session_factory() as db:
        await db.execute(
            update(MinutesRevision)
            .where(
                MinutesRevision.revision_id == revision_id,
                MinutesRevision.status == "running",
            )
            .values(
                status="failed",
                stage="FAILED",
                error_message=error_message[:1000],
                updated_at=now,
                resolved_at=now,
            )
        )
        await db.commit()


async def run_minutes_revision(
    meeting_id: int,
    minutes_id: int,
    revision_id: str,
    thread_id: str,
    llm_provider: LLMProvider,
    checkpointer: BaseCheckpointSaver[Any],
) -> None:
    """后台异步执行局部修订 HITL LangGraph 至 interrupt() 挂起并持久化预览快照"""
    try:
        async with async_session_factory() as db:
            meeting = await db.scalar(select(Meeting).where(Meeting.id == meeting_id))
            minutes = await db.scalar(
                select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
            )
            revision = await db.scalar(
                select(MinutesRevision).where(MinutesRevision.revision_id == revision_id)
            )
            if (
                meeting is None
                or minutes is None
                or revision is None
                or minutes.status != "draft"
                or revision.status != "running"
                or minutes.updated_at != revision.base_updated_at
            ):
                logger.info(
                    "跳过已失效的局部修订任务 (meeting_id=%s, minutes_id=%s, revision_id=%s)",
                    meeting_id,
                    minutes_id,
                    revision_id,
                )
                return

            meeting_meta = MeetingMeta(
                title=meeting.title,
                start_time=meeting.start_time.isoformat() if meeting.start_time else None,
                end_time=meeting.end_time.isoformat() if meeting.end_time else None,
                host=meeting.host,
                participants=meeting.participants,
                agenda=meeting.agenda,
            )
            base_dto = _to_minutes_response(minutes)
            base_draft = {
                "overview": base_dto.overview.model_dump(),
                "sections": [sec.model_dump() for sec in base_dto.sections],
                "action_items": [item.model_dump() for item in base_dto.action_items],
            }
            existing_snapshots = _collect_existing_citation_snapshots(minutes)
            segments = await _load_segments_for_materials(
                db, meeting_id, base_dto.source_material_ids
            )
            instruction = revision.instruction

        # 锁外调用局部修订 HITL 图，直至 human_review 的 interrupt() 挂起
        paused = await start_minutes_revision_graph(
            llm_provider=llm_provider,
            checkpointer=checkpointer,
            thread_id=thread_id,
            meeting_meta=meeting_meta,
            segments=segments,
            base_draft=base_draft,
            existing_snapshots=existing_snapshots,
            instruction=instruction,
            on_stage_change=lambda stage: _update_revision_stage(revision_id, stage),
        )

        # 挂起落库短写事务：按 Meeting -> MeetingMinutes -> MinutesRevision 锁序复核令牌与基线
        async with async_session_factory() as db:
            locked_meeting = await db.scalar(
                select(Meeting).where(Meeting.id == meeting_id).with_for_update()
            )
            if locked_meeting is None:
                await db.rollback()
                return
            locked_minutes = await db.scalar(
                select(MeetingMinutes)
                .where(MeetingMinutes.id == minutes_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            locked_revision = await db.scalar(
                select(MinutesRevision)
                .where(MinutesRevision.revision_id == revision_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                locked_minutes is None
                or locked_revision is None
                or locked_minutes.status != "draft"
                or locked_revision.status != "running"
                or locked_minutes.updated_at != locked_revision.base_updated_at
            ):
                logger.warning(
                    "丢弃迟到或基线过期的局部修订挂起结果 (meeting_id=%s, revision_id=%s)",
                    meeting_id,
                    revision_id,
                )
                await db.rollback()
                await delete_checkpointer_threads(checkpointer, [thread_id])
                return

            locked_revision.status = "awaiting_confirmation"
            locked_revision.stage = "AWAITING_CONFIRMATION"
            locked_revision.change_summary = paused.change_summary
            locked_revision.patch_payload = paused.patch.model_dump()
            locked_revision.preview_payload = paused.preview.model_dump()
            locked_revision.validation_warnings = list(paused.validation_warnings)
            locked_revision.retry_count = paused.retry_count
            locked_revision.error_message = None
            locked_revision.updated_at = datetime.now(timezone.utc)
            await db.commit()
    except Exception as exc:
        logger.exception(
            "后台纪要局部修订失败 (meeting_id=%s, minutes_id=%s, revision_id=%s)",
            meeting_id,
            minutes_id,
            revision_id,
        )
        await _mark_revision_failed(revision_id, _format_revision_error(exc))
        await delete_checkpointer_threads(checkpointer, [thread_id])


async def accept_minutes_revision(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    revision_id: str,
    checkpointer: BaseCheckpointSaver[Any],
) -> MeetingMinutesResponse:
    """按 Meeting -> MeetingMinutes -> MinutesRevision 行锁复核基线、恢复 interrupt 并原子应用变更"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")

    revision = await db.scalar(
        select(MinutesRevision)
        .where(
            MinutesRevision.minutes_id == minutes.id,
            MinutesRevision.revision_id == revision_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if revision is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="局部修订记录不存在")
    if minutes.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许应用局部修订",
        )
    if revision.status != "awaiting_confirmation":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前修订不处于待确认状态，无法应用",
        )
    if minutes.updated_at != revision.base_updated_at:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="修订期间纪要草稿已发生变更，请放弃本次修订后重新发起",
        )

    if not await has_pending_revision_interrupt(
        checkpointer=checkpointer,
        thread_id=revision.thread_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="挂起的修订检查点已失效，请放弃后重新发起修订",
        )

    resumed = await resume_minutes_revision_graph(
        checkpointer=checkpointer,
        thread_id=revision.thread_id,
        decision="accept",
    )
    if not resumed.applied or resumed.final_draft is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="恢复局部修订状态失败，请放弃后重试",
        )

    now = datetime.now(timezone.utc)
    final_draft = resumed.final_draft
    minutes.summary = final_draft.overview.summary
    minutes.key_decisions = [item.model_dump() for item in final_draft.overview.key_decisions]
    minutes.sections = [sec.model_dump() for sec in final_draft.sections]
    minutes.action_items_draft = [item.model_dump() for item in final_draft.action_items]
    if isinstance(minutes.quality_report, dict):
        minutes.quality_report = {**minutes.quality_report, "stale_after_edit": True}
    minutes.updated_at = now

    revision.status = "applied"
    revision.stage = "APPLIED"
    revision.resolved_at = now
    revision.updated_at = now

    await db.flush()
    dto = _to_minutes_response(minutes, active_revision=None)
    await db.commit()
    await delete_checkpointer_threads(checkpointer, [revision.thread_id])
    return dto


async def reject_minutes_revision(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    revision_id: str,
    checkpointer: BaseCheckpointSaver[Any],
) -> MeetingMinutesResponse:
    """按 Meeting -> MeetingMinutes -> MinutesRevision 行锁恢复 interrupt 放弃提案并保留原草稿"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")

    revision = await db.scalar(
        select(MinutesRevision)
        .where(
            MinutesRevision.minutes_id == minutes.id,
            MinutesRevision.revision_id == revision_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if revision is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="局部修订记录不存在")
    if revision.status != "awaiting_confirmation":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="当前修订不处于待确认状态，无法放弃",
        )

    # 若检查点仍存在则通过 Command(resume) 正常结束图；若意外丢失则优雅降级直接解锁草稿
    if await has_pending_revision_interrupt(
        checkpointer=checkpointer,
        thread_id=revision.thread_id,
    ):
        await resume_minutes_revision_graph(
            checkpointer=checkpointer,
            thread_id=revision.thread_id,
            decision="reject",
        )

    now = datetime.now(timezone.utc)
    revision.status = "rejected"
    revision.stage = "REJECTED"
    revision.resolved_at = now
    revision.updated_at = now

    await db.flush()
    dto = _to_minutes_response(minutes, active_revision=None)
    await db.commit()
    await delete_checkpointer_threads(checkpointer, [revision.thread_id])
    return dto


async def recover_interrupted_minutes(
    db: AsyncSession,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> int:
    """单应用 Worker 冷启动恢复：收敛中断的 generating 纪要与 running 局部修订，保留 awaiting_confirmation"""
    now = datetime.now(timezone.utc)
    gen_result = await db.execute(
        update(MeetingMinutes)
        .where(MeetingMinutes.status == "generating")
        .values(
            status="failed",
            generation_id=None,
            generation_stage="FAILED",
            error_message="服务重启导致纪要生成中断，请点击重新生成",
            updated_at=now,
        )
    )
    rev_result = await db.execute(
        update(MinutesRevision)
        .where(MinutesRevision.status == "running")
        .values(
            status="failed",
            stage="FAILED",
            error_message="服务重启导致局部修订中断，请重新发起",
            updated_at=now,
            resolved_at=now,
        )
        .returning(MinutesRevision.thread_id)
    )
    failed_thread_ids = list(rev_result.scalars().all())
    await db.commit()
    target_cp = checkpointer or minutes_checkpointer_manager.get_checkpointer_if_ready()
    if failed_thread_ids:
        await delete_checkpointer_threads(target_cp, failed_thread_ids)
    return int(gen_result.rowcount or 0) + len(failed_thread_ids)
