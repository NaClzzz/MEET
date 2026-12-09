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
    MeetingMinutesResponse,
    MinutesActionItem,
    MinutesOverview,
    MinutesSectionItem,
    MinutesStatus,
    MinutesUpdateRequest,
    generate_action_item_id,
    generate_section_id,
)
from app.services.meeting_service import get_owned_meeting

logger = logging.getLogger(__name__)


def _format_minutes_error(exc: Exception) -> str:
    """格式化后台纪要生成异常文本，空消息回退为异常类名"""
    return (str(exc).strip() or type(exc).__name__)[:1000]


def _to_minutes_response(minutes: MeetingMinutes) -> MeetingMinutesResponse:
    """将 MeetingMinutes ORM 实体组装为前后端响应 DTO"""
    sections = [
        MinutesSectionItem(
            id=str(item.get("id") or generate_section_id()),
            title=str(item.get("title") or ""),
            overview=str(item.get("overview") or ""),
            detail=str(item.get("detail") or ""),
        )
        for item in (minutes.sections or [])
    ]
    action_items = [
        MinutesActionItem(
            id=str(item.get("id") or generate_action_item_id()),
            title=str(item.get("title") or ""),
            assignee=item.get("assignee"),
            due_date=item.get("due_date"),
        )
        for item in (minutes.action_items_draft or [])
    ]
    return MeetingMinutesResponse(
        id=minutes.id,
        meeting_id=minutes.meeting_id,
        status=cast(MinutesStatus, minutes.status),
        source_material_ids=[int(mid) for mid in (minutes.source_material_ids or [])],
        overview=MinutesOverview(
            summary=minutes.summary or "",
            key_decisions=[str(d) for d in (minutes.key_decisions or [])],
        ),
        sections=sections,
        action_items=action_items,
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
        existing.source_material_ids = resolved_ids
        existing.error_message = None
        minutes = existing
    else:
        minutes = MeetingMinutes(
            meeting_id=meeting_id,
            status="generating",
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


async def _mark_minutes_failed(minutes_id: int, error_message: str) -> None:
    """在独立异步会话中将纪要置为失败态并记录可读错误原因"""
    async with async_session_factory() as db:
        minutes = await db.scalar(select(MeetingMinutes).where(MeetingMinutes.id == minutes_id))
        if minutes is None:
            return
        minutes.status = "failed"
        minutes.error_message = error_message[:1000]
        await db.commit()


async def run_minutes_generation(
    meeting_id: int,
    minutes_id: int,
    material_ids: list[int],
    llm_provider: LLMProvider,
) -> None:
    """后台异步执行单节点 LangGraph 生成结构化纪要并落库为 draft 状态"""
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

        overview, sections, action_items = await invoke_minutes_graph(
            llm_provider=llm_provider,
            meeting_meta=meeting_meta,
            segments=segments,
        )

        async with async_session_factory() as db:
            current = await db.scalar(
                select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
            )
            if current is None:
                return
            current.summary = overview.summary
            current.key_decisions = list(overview.key_decisions)
            current.sections = [sec.model_dump() for sec in sections]
            current.action_items_draft = [item.model_dump() for item in action_items]
            current.status = "draft"
            current.error_message = None
            current.archived_at = None
            await db.commit()
    except Exception as exc:
        logger.exception("后台纪要生成失败 (meeting_id=%s, minutes_id=%s)", meeting_id, minutes_id)
        await _mark_minutes_failed(minutes_id, _format_minutes_error(exc))


async def update_meeting_minutes(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    payload: MinutesUpdateRequest,
) -> MeetingMinutesResponse:
    """仅在 draft 状态下保存人工编辑后的纪要内容并补齐缺失条目 ID"""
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

    minutes.summary = payload.overview.summary
    minutes.key_decisions = list(payload.overview.key_decisions)
    minutes.sections = [sec.model_dump() for sec in payload.sections]
    minutes.action_items_draft = [item.model_dump() for item in payload.action_items]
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
    """服务启动时将遗留中断的 generating 纪要记录收敛为 failed 以便重试"""
    result = await db.execute(
        update(MeetingMinutes)
        .where(MeetingMinutes.status == "generating")
        .values(
            status="failed",
            error_message="服务重启导致纪要生成中断，请点击重新生成",
        )
    )
    await db.commit()
    return int(result.rowcount or 0)
