import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Literal, cast

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.minutes_graph import (
    MaterialSegmentContext,
    MeetingMeta,
    invoke_minutes_graph,
)
from app.core.config import settings
from app.core.database import async_session_factory
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
from app.models.meeting_minutes import MeetingMinutes
from app.models.transcription_task import TranscriptionTask
from app.providers.embedding import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.rag.chunker import build_meeting_knowledge_chunks
from app.schemas.minutes import (
    MAX_CITATIONS_PER_ITEM,
    MeetingMinutesResponse,
    MinutesActionItem,
    MinutesCitation,
    MinutesGenerationStage,
    MinutesOverview,
    MinutesQualityReport,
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


def _format_minutes_error(exc: Exception) -> str:
    """格式化后台纪要生成异常文本，空消息回退为异常类名"""
    return (str(exc).strip() or type(exc).__name__)[:1000]


def _to_minutes_response(minutes: MeetingMinutes) -> MeetingMinutesResponse:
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
        error_message=minutes.error_message,
        archived_at=minutes.archived_at,
        created_at=minutes.created_at,
        updated_at=minutes.updated_at,
    )


async def _list_ready_material_ids(db: AsyncSession, meeting_id: int) -> list[int]:
    """查询会议下全部已就绪资料 ID（含片段的 Markdown 或已转写完成的音视频）"""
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
        if material_type == "markdown":
            ready_ids.append(int(material_id))
        elif material_type in {"audio", "video"} and task_status == "completed":
            ready_ids.append(int(material_id))
    return ready_ids


async def _load_segments_for_materials(
    db: AsyncSession,
    meeting_id: int,
    material_ids: list[int],
) -> list[MaterialSegmentContext]:
    """按资料创建时间与片段序号读取指定资料的原子片段上下文列表"""
    if not material_ids:
        return []
    stmt = (
        select(MaterialSegment, Material.original_filename)
        .join(Material, MaterialSegment.material_id == Material.id)
        .where(
            MaterialSegment.meeting_id == meeting_id,
            MaterialSegment.material_id.in_(material_ids),
        )
        .order_by(Material.created_at.asc(), Material.id.asc(), MaterialSegment.seq.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        MaterialSegmentContext(
            segment_id=int(seg.id),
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


async def _load_meeting_segment_map(
    db: AsyncSession,
    meeting_id: int,
) -> dict[int, MaterialSegmentContext]:
    """查询指定会议下全部现存原子片段并按 segment_id 建索引表"""
    stmt = (
        select(MaterialSegment, Material.original_filename)
        .join(Material, MaterialSegment.material_id == Material.id)
        .where(MaterialSegment.meeting_id == meeting_id)
    )
    rows = (await db.execute(stmt)).all()
    return {
        int(seg.id): MaterialSegmentContext(
            segment_id=int(seg.id),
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


def _collect_existing_citation_snapshots(minutes: MeetingMinutes) -> dict[int, MinutesCitation]:
    """收集当前纪要记录中已持久化的引用快照，用于原资料删除后的编辑校验留存"""
    snapshots: dict[int, MinutesCitation] = {}
    for decision in normalize_stored_key_decisions(minutes.key_decisions):
        for cite in decision.citations:
            snapshots[cite.segment_id] = cite
    for sec in minutes.sections or []:
        if isinstance(sec, dict):
            for cite in normalize_stored_citations(sec.get("citations")):
                snapshots[cite.segment_id] = cite
    for item in minutes.action_items_draft or []:
        if isinstance(item, dict):
            for cite in normalize_stored_citations(item.get("citations")):
                snapshots[cite.segment_id] = cite
    return snapshots


def _sanitize_submitted_citations(
    submitted: list[MinutesCitation],
    live_segments: dict[int, MaterialSegmentContext],
    existing_snapshots: dict[int, MinutesCitation],
) -> list[dict[str, object]]:
    """校验草稿编辑提交的引用列表：现存片段真值水合、已删资料保留既有快照、伪造引用过滤剔除"""
    sanitized: list[dict[str, object]] = []
    seen_ids: set[int] = set()
    for cite in submitted:
        seg_id = cite.segment_id
        if seg_id in seen_ids:
            continue
        if seg_id in live_segments:
            verified = build_citation_from_segment(live_segments[seg_id])
        elif seg_id in existing_snapshots:
            verified = existing_snapshots[seg_id]
        else:
            continue
        seen_ids.add(seg_id)
        sanitized.append(verified.model_dump())
        if len(sanitized) >= MAX_CITATIONS_PER_ITEM:
            break
    return sanitized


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
    return _to_minutes_response(minutes)


async def start_minutes_generation(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    material_ids: list[int] | None,
) -> tuple[MeetingMinutesResponse, list[int]]:
    """校验选材并受理初次或覆盖重新生成纪要（受理重生成已归档纪要时立即清空旧归档）"""
    await get_owned_meeting(db, meeting_id, user_id)

    existing = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
    )
    if existing is not None and existing.status == "generating":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在生成中，请勿重复提交",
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

    if existing is not None:
        if existing.status == "archived":
            await db.execute(delete(ActionItem).where(ActionItem.meeting_id == meeting_id))
            await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))
            existing.archived_at = None
        existing.status = "generating"
        existing.generation_stage = "PREPARING_INPUT"
        existing.quality_report = None
        existing.source_material_ids = resolved_ids
        existing.error_message = None
        minutes = existing
    else:
        minutes = MeetingMinutes(
            meeting_id=meeting_id,
            status="generating",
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

    await db.commit()
    await db.refresh(minutes)
    return _to_minutes_response(minutes), resolved_ids


async def _update_minutes_stage(minutes_id: int, stage: MinutesGenerationStage) -> None:
    """在独立短事务中更新生成中纪要的实时阶段枚举供前端轮询展示"""
    async with async_session_factory() as db:
        await db.execute(
            update(MeetingMinutes)
            .where(MeetingMinutes.id == minutes_id, MeetingMinutes.status == "generating")
            .values(generation_stage=stage)
        )
        await db.commit()


async def _mark_minutes_failed(minutes_id: int, error_message: str) -> None:
    """在独立异步会话中将纪要置为失败态、阶段置为 FAILED 并记录可读错误原因"""
    async with async_session_factory() as db:
        minutes = await db.scalar(select(MeetingMinutes).where(MeetingMinutes.id == minutes_id))
        if minutes is None:
            return
        minutes.status = "failed"
        minutes.generation_stage = "FAILED"
        minutes.error_message = error_message[:1000]
        await db.commit()


async def run_minutes_generation(
    meeting_id: int,
    minutes_id: int,
    material_ids: list[int],
    llm_provider: LLMProvider,
) -> None:
    """后台异步执行双层 Critic 自检 LangGraph，生成带引用纪要与质量报告并落库为 draft 状态"""
    try:
        async with async_session_factory() as db:
            meeting = await db.scalar(select(Meeting).where(Meeting.id == meeting_id))
            minutes = await db.scalar(
                select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
            )
            if meeting is None or minutes is None:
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
            on_stage_change=lambda stage: _update_minutes_stage(minutes_id, stage),
        )

        async with async_session_factory() as db:
            current = await db.scalar(
                select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
            )
            if current is None:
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
            await db.commit()

        logger.info(
            "纪要生成完成 (meeting_id=%s, minutes_id=%s, outcome=%s, critic_rounds=%s, retry_count=%s, critic_passed=%s, exhausted=%s, selected_attempt=%s, total_ms=%s)",
            meeting_id,
            minutes_id,
            output.quality_report.outcome,
            output.quality_report.critic_rounds,
            output.quality_report.retry_count,
            output.quality_report.critic_passed,
            output.quality_report.exhausted,
            output.quality_report.selected_attempt,
            output.quality_report.stage_timings_ms.total_ms,
        )
    except Exception as exc:
        logger.exception("后台纪要生成失败 (meeting_id=%s, minutes_id=%s)", meeting_id, minutes_id)
        await _mark_minutes_failed(minutes_id, _format_minutes_error(exc))


async def update_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    payload: MinutesUpdateRequest,
) -> MeetingMinutesResponse:
    """仅在 draft 状态下保存人工编辑后的纪要内容、校验并过滤引用快照及补齐缺失条目 ID"""
    await get_owned_meeting(db, meeting_id, user_id)
    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许编辑，已归档纪要请先解除归档",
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
    await db.commit()
    await db.refresh(minutes)
    return _to_minutes_response(minutes)


async def archive_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    embedding_provider: EmbeddingProvider,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> MeetingMinutesResponse:
    """同步一键归档：释放读事务后执行受超时保护的分批向量化，再在短写事务内原子落库"""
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

    meeting_title = meeting.title
    expected_updated_at = minutes.updated_at
    dto = _to_minutes_response(minutes)
    # 仅读取仍存在的 source_material_ids 对应片段，期间被删除的资料自动跳过
    segments = await _load_segments_for_materials(db, meeting_id, dto.source_material_ids)
    # 调用外部 Embedding 前主动结束读事务并归还连接，避免长事务占用连接池
    await db.rollback()

    chunk_drafts = build_meeting_knowledge_chunks(
        meeting_id=meeting_id,
        meeting_title=meeting_title,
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
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="归档向量化超时，请稍后重试",
        ) from exc
    except Exception as exc:
        logger.exception("纪要归档向量化失败 (meeting_id=%s)", meeting_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"归档向量化失败：{_format_minutes_error(exc)}",
        ) from exc

    if is_disconnected is not None and await is_disconnected():
        logger.warning("客户端在向量化阶段已断开连接，放弃提交归档 (meeting_id=%s)", meeting_id)
        raise HTTPException(
            status_code=499,
            detail="客户端已取消归档请求",
        )

    # 独立短写事务：加行锁复核纪要状态与版本，原子替换待办与知识切片并切换为 archived
    locked_minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting_id)
        .with_for_update()
    )
    if locked_minutes is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if locked_minutes.status != "draft":
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅待修订状态的纪要允许归档",
        )
    if locked_minutes.updated_at != expected_updated_at:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="归档期间纪要内容已变更，请刷新后重试",
        )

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

    for chunk, vector in zip(chunk_drafts, vectors, strict=True):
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

    locked_minutes.status = "archived"
    locked_minutes.archived_at = datetime.now(timezone.utc)
    locked_minutes.error_message = None
    await db.commit()
    await db.refresh(locked_minutes)
    return _to_minutes_response(locked_minutes)


async def unarchive_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> MeetingMinutesResponse:
    """解除归档：同一事务内清空该会议待办与向量切片并退回 draft 状态"""
    await get_owned_meeting(db, meeting_id, user_id)
    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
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
    await db.commit()
    await db.refresh(minutes)
    return _to_minutes_response(minutes)


async def delete_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> None:
    """删除非生成中的会议纪要并清理该会议关联的待办与向量切片"""
    await get_owned_meeting(db, meeting_id, user_id)
    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
    )
    if minutes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议纪要不存在")
    if minutes.status == "generating":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="纪要正在生成中，暂不支持删除",
        )

    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id))
    await db.delete(minutes)
    await db.commit()


async def recover_interrupted_minutes(db: AsyncSession) -> int:
    """服务启动时将遗留中断的 generating 纪要记录收敛为 failed、阶段置为 FAILED 以便重试"""
    result = await db.execute(
        update(MeetingMinutes)
        .where(MeetingMinutes.status == "generating")
        .values(
            status="failed",
            generation_stage="FAILED",
            error_message="服务重启导致纪要生成中断，请点击重新生成",
        )
    )
    await db.commit()
    return int(result.rowcount or 0)
