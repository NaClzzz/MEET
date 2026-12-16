import logging
from datetime import datetime, timezone
from typing import Literal, cast
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.errors import sanitize_upstream_error
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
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

# 允许直接展示给用户的受控转写业务提示白名单
_SAFE_TRANSCRIPTION_BUSINESS_MESSAGES = {
    "原始音视频文件不存在或已被删除",
    "音频中未检测到有效人声",
}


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
    *,
    for_update: bool = False,
) -> Material:
    """校验会议所有权并获取其下指定资料（for_update=True 时严格按 Meeting -> Material 顺序加锁）"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=for_update)
    stmt = select(Material).where(Material.id == material_id, Material.meeting_id == meeting_id)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    material = await db.scalar(stmt)
    if material is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资料不存在")
    return material


async def create_transcription_task(
    db: AsyncSession,
    meeting_id: int,
    material_id: int,
    user: User,
) -> tuple[TranscriptionTaskItem, str]:
    """按 Meeting -> Material 行锁互斥创建排队中转写任务并签发 run_id（已存在返回 409）"""
    material = await _get_owned_material(
        db, meeting_id, material_id, user.id, for_update=True
    )
    if material.material_type not in MEDIA_MATERIAL_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="仅支持对音频或视频资料发起转写",
        )

    existing = await db.scalar(
        select(TranscriptionTask)
        .where(TranscriptionTask.material_id == material.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        if existing.status == "completed":
            detail = "该资料已完成转写，不支持重新转写"
        elif existing.status == "failed":
            detail = "该资料转写失败，请使用重试接口"
        else:
            detail = "转写任务正在进行中，请勿重复提交"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)

    run_id = str(uuid4())
    task = TranscriptionTask(
        meeting_id=meeting_id,
        material_id=material.id,
        status="queued",
        progress=0,
        retry_count=0,
        run_id=run_id,
        created_by=user.id,
    )
    db.add(task)
    await db.flush()
    dto = _to_task_item(
        task=task,
        original_filename=material.original_filename,
        material_type=material.material_type,
        creator_name=user.display_name,
        segment_count=0,
    )
    await db.commit()
    return dto, run_id


async def retry_transcription_task(
    db: AsyncSession,
    meeting_id: int,
    task_id: int,
    user: User,
) -> tuple[TranscriptionTaskItem, str]:
    """按 Meeting -> Material -> TranscriptionTask 行锁互斥重试失败任务，清空旧运行字段并签发新 run_id"""
    await get_owned_meeting(db, meeting_id, user.id, for_update=True)

    task_material_id = await db.scalar(
        select(TranscriptionTask.material_id).where(
            TranscriptionTask.id == task_id,
            TranscriptionTask.meeting_id == meeting_id,
        )
    )
    if task_material_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="转写任务不存在")

    material = await db.scalar(
        select(Material)
        .where(Material.id == int(task_material_id), Material.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if material is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资料不存在")

    task = await db.scalar(
        select(TranscriptionTask)
        .where(TranscriptionTask.id == task_id, TranscriptionTask.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="转写任务不存在")
    if task.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅失败状态的转写任务支持重试",
        )

    creator_name = (
        await db.scalar(select(User.display_name).where(User.id == task.created_by))
    ) or user.display_name

    run_id = str(uuid4())
    task.status = "queued"
    task.progress = 0
    task.run_id = run_id
    task.external_task_id = None
    task.duration_ms = None
    task.error_message = None
    task.started_at = None
    task.completed_at = None
    task.retry_count += 1
    task.updated_at = datetime.now(timezone.utc)

    await db.flush()
    dto = _to_task_item(
        task=task,
        original_filename=material.original_filename,
        material_type=material.material_type,
        creator_name=creator_name,
        segment_count=0,
    )
    await db.commit()
    return dto, run_id


async def _update_task_progress(
    task_id: int,
    run_id: str,
    progress: int,
    external_task_id: str | None = None,
) -> None:
    """在独立短事务内按 (task_id, run_id, running) 条件更新转写进度与外部任务 ID"""
    async with async_session_factory() as db:
        values: dict[str, object] = {
            "progress": progress,
            "updated_at": datetime.now(timezone.utc),
        }
        if external_task_id is not None:
            values["external_task_id"] = external_task_id
        await db.execute(
            update(TranscriptionTask)
            .where(
                TranscriptionTask.id == task_id,
                TranscriptionTask.run_id == run_id,
                TranscriptionTask.status == "running",
            )
            .values(**values)
        )
        await db.commit()


def _format_task_error(exc: Exception) -> str:
    """将后台转写异常脱敏为受控可读中文提示，保留安全业务提示并过滤底层原文"""
    raw = str(exc).strip()
    if raw in _SAFE_TRANSCRIPTION_BUSINESS_MESSAGES:
        return raw
    if "未检测到有效人声" in raw:
        return "音频中未检测到有效人声"
    return sanitize_upstream_error(
        exc,
        fallback="音视频转写失败，请稍后重试",
        timeout_message="音视频转写超时，请稍后重试",
    )[:1000]


async def _mark_task_failed(task_id: int, run_id: str, error_message: str) -> None:
    """在独立短事务内按 (task_id, run_id, queued/running) 条件将本轮任务置为失败态"""
    truncated = (error_message or "音视频转写失败，请稍后重试")[:1000]
    now = datetime.now(timezone.utc)
    async with async_session_factory() as db:
        await db.execute(
            update(TranscriptionTask)
            .where(
                TranscriptionTask.id == task_id,
                TranscriptionTask.run_id == run_id,
                TranscriptionTask.status.in_(["queued", "running"]),
            )
            .values(
                status="failed",
                progress=0,
                error_message=truncated,
                completed_at=now,
                updated_at=now,
            )
        )
        await db.commit()


async def run_transcription_task(
    task_id: int,
    run_id: str,
    storage: StorageProvider,
    asr_provider: ASRProvider,
) -> None:
    """后台原子领取并执行音视频预处理、ASR 转写与片段入库，全链路校验 run_id 防覆盖与死锁"""
    storage_key: str | None = None
    material_id: int | None = None
    meeting_id: int | None = None

    # 阶段一：原子条件切态 queued -> running 领取本轮执行资格，未领取成功则直接退出（不标失败）
    async with async_session_factory() as db:
        now = datetime.now(timezone.utc)
        claimed = (
            await db.execute(
                update(TranscriptionTask)
                .where(
                    TranscriptionTask.id == task_id,
                    TranscriptionTask.run_id == run_id,
                    TranscriptionTask.status == "queued",
                )
                .values(
                    status="running",
                    progress=10,
                    started_at=now,
                    completed_at=None,
                    error_message=None,
                    updated_at=now,
                )
                .returning(TranscriptionTask.meeting_id, TranscriptionTask.material_id)
            )
        ).first()
        if claimed is None:
            await db.rollback()
            logger.info("跳过已失效或已被领取的转写任务 (task_id=%s, run_id=%s)", task_id, run_id)
            return

        meeting_id, material_id = int(claimed[0]), int(claimed[1])
        storage_key = await db.scalar(
            select(Material.storage_key).where(Material.id == material_id)
        )
        if not storage_key:
            await db.rollback()
            return
        await db.commit()

    assert storage_key is not None and material_id is not None and meeting_id is not None

    try:
        local_path = storage.resolve_local_path(storage_key)
        if not local_path.exists() or not local_path.is_file():
            raise FileNotFoundError("原始音视频文件不存在或已被删除")

        async def on_progress(progress: int, ext_id: str | None) -> None:
            await _update_task_progress(task_id, run_id, progress, ext_id)

        if asr_provider.requires_media_preprocess:
            async with prepare_mono_audio(local_path) as mono_path:
                await _update_task_progress(task_id, run_id, 25, None)
                result = await asr_provider.transcribe(mono_path, on_progress=on_progress)
        else:
            result = await asr_provider.transcribe(local_path, on_progress=on_progress)

        final_duration_ms = result.duration_ms

        # 终态短写事务：严格按 Meeting -> Material -> TranscriptionTask 顺序加锁并复核 run_id + running
        async with async_session_factory() as db:
            locked_meeting = await db.scalar(
                select(Meeting).where(Meeting.id == meeting_id).with_for_update()
            )
            if locked_meeting is None:
                await db.rollback()
                return
            locked_material = await db.scalar(
                select(Material)
                .where(Material.id == material_id, Material.meeting_id == meeting_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if locked_material is None:
                await db.rollback()
                return
            current_task = await db.scalar(
                select(TranscriptionTask)
                .where(TranscriptionTask.id == task_id, TranscriptionTask.material_id == material_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                current_task is None
                or current_task.status != "running"
                or current_task.run_id != run_id
            ):
                logger.warning(
                    "丢弃迟到的转写完成结果 (task_id=%s, run_id=%s)",
                    task_id,
                    run_id,
                )
                await db.rollback()
                return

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

            completed_at = datetime.now(timezone.utc)
            current_task.status = "completed"
            current_task.progress = 100
            current_task.duration_ms = final_duration_ms
            if result.external_task_id is not None:
                current_task.external_task_id = result.external_task_id
            current_task.error_message = None
            current_task.completed_at = completed_at
            current_task.updated_at = completed_at
            await db.commit()
    except Exception as exc:
        logger.exception("后台转写任务执行失败 (task_id=%s, run_id=%s)", task_id, run_id)
        await _mark_task_failed(task_id, run_id, _format_task_error(exc))


async def recover_interrupted_tasks(db: AsyncSession) -> int:
    """单应用 Worker 冷启动恢复：将遗留中断的 queued/running 任务置为 failed 并清空 run_id"""
    now = datetime.now(timezone.utc)
    result = await db.execute(
        update(TranscriptionTask)
        .where(TranscriptionTask.status.in_(["queued", "running"]))
        .values(
            status="failed",
            progress=0,
            run_id=None,
            error_message="服务重启导致任务中断，请点击重试",
            completed_at=now,
            updated_at=now,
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
    """按 Meeting -> Material 行锁互斥批量保存人工校对片段，转写进行中拦截返回 409"""
    await _get_owned_material(db, meeting_id, material_id, user_id, for_update=True)

    task_status = await db.scalar(
        select(TranscriptionTask.status).where(TranscriptionTask.material_id == material_id)
    )
    if task_status in {"queued", "running"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="转写任务进行中，暂不支持编辑逐字稿",
        )

    if payload.segments:
        target_ids = [item.id for item in payload.segments]
        existing_segments = (
            await db.scalars(
                select(MaterialSegment)
                .where(
                    MaterialSegment.material_id == material_id,
                    MaterialSegment.id.in_(target_ids),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
        segment_map = {seg.id: seg for seg in existing_segments}
        if len(segment_map) != len(set(target_ids)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分片段不存在")

        now = datetime.now(timezone.utc)
        for item in payload.segments:
            seg = segment_map[item.id]
            seg.speaker = item.speaker
            seg.text = item.text
            seg.updated_at = now

        await db.flush()

    rows = (
        await db.scalars(
            select(MaterialSegment)
            .where(MaterialSegment.material_id == material_id)
            .order_by(MaterialSegment.seq.asc(), MaterialSegment.id.asc())
        )
    ).all()
    dtos = [_to_segment_item(seg) for seg in rows]
    await db.commit()
    return dtos
