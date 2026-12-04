import logging
from datetime import datetime, timezone
from typing import Literal, cast

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.transcription_task import TranscriptionTask
from app.models.user import User
from app.providers.asr import ASRProvider
from app.providers.storage import StorageProvider
from app.schemas.transcription import (
    MaterialSegmentItem,
    SegmentSourceType,
    SegmentsPatchRequest,
    TranscriptionTaskItem,
    TranscriptionTaskStatus,
)
from app.services.media_processor import prepare_mono_audio
from app.services.meeting_service import get_owned_meeting

logger = logging.getLogger(__name__)

# 允许发起转写的音视频类型集合
MEDIA_MATERIAL_TYPES = {"audio", "video"}


def _to_task_item(
    task: TranscriptionTask,
    original_filename: str,
    material_type: str,
    creator_name: str,
    segment_count: int,
) -> TranscriptionTaskItem:
    """将转写任务 ORM 实体组装为响应 DTO"""
    return TranscriptionTaskItem(
        id=task.id,
        meeting_id=task.meeting_id,
        material_id=task.material_id,
        original_filename=original_filename,
        material_type=cast(Literal["audio", "video"], material_type),
        status=cast(TranscriptionTaskStatus, task.status),
        progress=task.progress,
        retry_count=task.retry_count,
        duration_ms=task.duration_ms,
        external_task_id=task.external_task_id,
        error_message=task.error_message,
        created_by=task.created_by,
        creator_name=creator_name,
        segment_count=segment_count,
        started_at=task.started_at,
        completed_at=task.completed_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


def _to_segment_item(segment: MaterialSegment) -> MaterialSegmentItem:
    """将原子片段 ORM 实体组装为响应 DTO"""
    return MaterialSegmentItem(
        id=segment.id,
        meeting_id=segment.meeting_id,
        material_id=segment.material_id,
        seq=segment.seq,
        source_type=cast(SegmentSourceType, segment.source_type),
        speaker=segment.speaker,
        start_ms=segment.start_ms,
        end_ms=segment.end_ms,
        heading=segment.heading,
        text=segment.text,
        created_at=segment.created_at,
        updated_at=segment.updated_at,
    )


async def _get_owned_material(
    db: AsyncSession,
    meeting_id: int,
    material_id: int,
    user_id: int,
) -> Material:
    """校验会议所有权并获取其下的指定资料实体，不存在或越权统一返回 404"""
    await get_owned_meeting(db, meeting_id, user_id)
    material = await db.scalar(
        select(Material).where(Material.id == material_id, Material.meeting_id == meeting_id)
    )
    if material is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资料不存在")
    return material


async def create_transcription_task(
    db: AsyncSession,
    meeting_id: int,
    material_id: int,
    user: User,
) -> TranscriptionTaskItem:
    """为音视频资料创建排队中的转写任务（已存在任务含 completed 均返回 409）"""
    material = await _get_owned_material(db, meeting_id, material_id, user.id)
    if material.material_type not in MEDIA_MATERIAL_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="仅支持对音频或视频资料发起转写",
        )

    existing = await db.scalar(
        select(TranscriptionTask).where(TranscriptionTask.material_id == material.id)
    )
    if existing is not None:
        if existing.status == "completed":
            detail = "该资料已完成转写，不支持重新转写"
        elif existing.status == "failed":
            detail = "该资料转写失败，请使用重试接口"
        else:
            detail = "转写任务正在进行中，请勿重复提交"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    task = TranscriptionTask(
        meeting_id=meeting_id,
        material_id=material.id,
        status="queued",
        progress=0,
        retry_count=0,
        created_by=user.id,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return _to_task_item(
        task=task,
        original_filename=material.original_filename,
        material_type=material.material_type,
        creator_name=user.display_name,
        segment_count=0,
    )


async def retry_transcription_task(
    db: AsyncSession,
    meeting_id: int,
    task_id: int,
    user: User,
) -> TranscriptionTaskItem:
    """仅对 failed 状态的转写任务执行重试，复用记录并递增 retry_count"""
    await get_owned_meeting(db, meeting_id, user.id)
    row = (
        await db.execute(
            select(TranscriptionTask, Material, User.display_name)
            .join(Material, TranscriptionTask.material_id == Material.id)
            .join(User, TranscriptionTask.created_by == User.id)
            .where(TranscriptionTask.id == task_id, TranscriptionTask.meeting_id == meeting_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="转写任务不存在")

    task, material, creator_name = row
    if task.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅失败状态的转写任务支持重试",
        )

    task.status = "queued"
    task.progress = 0
    task.error_message = None
    task.started_at = None
    task.completed_at = None
    task.retry_count += 1
    await db.commit()
    await db.refresh(task)

    return _to_task_item(
        task=task,
        original_filename=material.original_filename,
        material_type=material.material_type,
        creator_name=creator_name,
        segment_count=0,
    )


async def _update_task_progress(
    task_id: int,
    progress: int,
    external_task_id: str | None = None,
) -> None:
    """在独立异步会话中更新后台转写进度与外部任务 ID"""
    async with async_session_factory() as db:
        values: dict[str, object] = {"progress": progress}
        if external_task_id is not None:
            values["external_task_id"] = external_task_id
        await db.execute(
            update(TranscriptionTask).where(TranscriptionTask.id == task_id).values(**values)
        )
        await db.commit()


def _format_task_error(exc: Exception) -> str:
    """格式化后台任务异常信息，空文本异常回退为异常类名"""
    return str(exc).strip() or type(exc).__name__


async def _mark_task_failed(task_id: int, error_message: str) -> None:
    """在独立异步会话中将转写任务置为失败状态并记录截断错误原因"""
    truncated = (error_message or "转写失败")[:1000]
    async with async_session_factory() as db:
        task = await db.scalar(select(TranscriptionTask).where(TranscriptionTask.id == task_id))
        if task is None:
            return
        task.status = "failed"
        task.progress = 0
        task.error_message = truncated
        task.completed_at = datetime.now(timezone.utc)
        await db.commit()


async def run_transcription_task(
    task_id: int,
    storage: StorageProvider,
    asr_provider: ASRProvider,
) -> None:
    """后台执行音视频预处理、ASR 转写与原子片段入库，防删除竞态并保证异常落库"""
    storage_key: str | None = None
    material_id: int | None = None
    meeting_id: int | None = None

    async with async_session_factory() as db:
        row = (
            await db.execute(
                select(TranscriptionTask, Material)
                .join(Material, TranscriptionTask.material_id == Material.id)
                .where(TranscriptionTask.id == task_id)
            )
        ).first()
        if row is None:
            return
        task, material = row
        storage_key = material.storage_key
        material_id = material.id
        meeting_id = material.meeting_id
        task.status = "running"
        task.progress = 10
        task.started_at = datetime.now(timezone.utc)
        task.completed_at = None
        task.error_message = None
        await db.commit()

    assert storage_key is not None and material_id is not None and meeting_id is not None

    try:
        local_path = storage.resolve_local_path(storage_key)
        if not local_path.exists() or not local_path.is_file():
            raise FileNotFoundError("原始音视频文件不存在或已被删除")

        async def on_progress(progress: int, ext_id: str | None) -> None:
            await _update_task_progress(task_id, progress, ext_id)

        if asr_provider.requires_media_preprocess:
            async with prepare_mono_audio(local_path) as mono_path:
                await _update_task_progress(task_id, 25, None)
                result = await asr_provider.transcribe(mono_path, on_progress=on_progress)
        else:
            result = await asr_provider.transcribe(local_path, on_progress=on_progress)

        final_duration_ms = result.duration_ms

        async with async_session_factory() as db:
            # 写回前再次确认任务与资料仍存在，避免用户中途删除导致外键报错
            exists_row = (
                await db.execute(
                    select(TranscriptionTask, Material)
                    .join(Material, TranscriptionTask.material_id == Material.id)
                    .where(TranscriptionTask.id == task_id)
                )
            ).first()
            if exists_row is None:
                return
            current_task, _ = exists_row

            await db.execute(
                delete(MaterialSegment).where(MaterialSegment.material_id == material_id)
            )
            for idx, seg in enumerate(result.segments):
                db.add(
                    MaterialSegment(
                        meeting_id=meeting_id,
                        material_id=material_id,
                        seq=idx,
                        source_type="transcript",
                        speaker=seg.speaker[:64] if seg.speaker else "说话人1",
                        start_ms=seg.start_ms,
                        end_ms=seg.end_ms,
                        heading=None,
                        text=seg.text,
                    )
                )

            current_task.status = "completed"
            current_task.progress = 100
            current_task.duration_ms = final_duration_ms
            if result.external_task_id is not None:
                current_task.external_task_id = result.external_task_id
            current_task.error_message = None
            current_task.completed_at = datetime.now(timezone.utc)
            await db.commit()
    except Exception as exc:
        logger.exception("后台转写任务执行失败 (task_id=%s)", task_id)
        await _mark_task_failed(task_id, _format_task_error(exc))


async def recover_interrupted_tasks(db: AsyncSession) -> int:
    """服务启动时将遗留中断的 queued/running 任务统一置为 failed，便于用户重试"""
    result = await db.execute(
        update(TranscriptionTask)
        .where(TranscriptionTask.status.in_(["queued", "running"]))
        .values(
            status="failed",
            progress=0,
            error_message="服务重启导致任务中断，请点击重试",
            completed_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()
    return int(result.rowcount or 0)


async def list_transcription_tasks(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> list[TranscriptionTaskItem]:
    """查询指定会议下按创建时间倒序排列的转写任务列表"""
    await get_owned_meeting(db, meeting_id, user_id)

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
            TranscriptionTask,
            Material.original_filename,
            Material.material_type,
            User.display_name,
            func.coalesce(seg_count_subq.c.segment_count, 0),
        )
        .join(Material, TranscriptionTask.material_id == Material.id)
        .join(User, TranscriptionTask.created_by == User.id)
        .outerjoin(seg_count_subq, seg_count_subq.c.material_id == TranscriptionTask.material_id)
        .where(TranscriptionTask.meeting_id == meeting_id)
        .order_by(TranscriptionTask.created_at.desc(), TranscriptionTask.id.desc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        _to_task_item(
            task=task,
            original_filename=original_filename,
            material_type=material_type,
            creator_name=creator_name,
            segment_count=int(segment_count),
        )
        for task, original_filename, material_type, creator_name, segment_count in rows
    ]


async def list_material_segments(
    db: AsyncSession,
    meeting_id: int,
    material_id: int,
    user_id: int,
) -> list[MaterialSegmentItem]:
    """查询指定资料下按 seq 升序排列的原子片段列表"""
    await _get_owned_material(db, meeting_id, material_id, user_id)
    stmt = (
        select(MaterialSegment)
        .where(MaterialSegment.material_id == material_id)
        .order_by(MaterialSegment.seq.asc(), MaterialSegment.id.asc())
    )
    rows = (await db.scalars(stmt)).all()
    return [_to_segment_item(seg) for seg in rows]


async def update_material_segments(
    db: AsyncSession,
    meeting_id: int,
    material_id: int,
    user_id: int,
    payload: SegmentsPatchRequest,
) -> list[MaterialSegmentItem]:
    """批量保存人工校对后的片段说话人与文本内容"""
    await _get_owned_material(db, meeting_id, material_id, user_id)
    if payload.segments:
        target_ids = [item.id for item in payload.segments]
        existing_segments = (
            await db.scalars(
                select(MaterialSegment).where(
                    MaterialSegment.material_id == material_id,
                    MaterialSegment.id.in_(target_ids),
                )
            )
        ).all()
        segment_map = {seg.id: seg for seg in existing_segments}
        if len(segment_map) != len(set(target_ids)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分片段不存在")

        for item in payload.segments:
            seg = segment_map[item.id]
            seg.speaker = item.speaker
            seg.text = item.text

        await db.commit()

    return await list_material_segments(db, meeting_id, material_id, user_id)
