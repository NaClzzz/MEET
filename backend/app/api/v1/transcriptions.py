from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.providers.asr import ASRProvider, get_asr_provider
from app.providers.storage import StorageProvider, get_storage_provider
from app.schemas.transcription import (
    MaterialSegmentItem,
    SegmentsPatchRequest,
    TranscriptionTaskItem,
)
from app.services import transcription_service

router = APIRouter(tags=["transcriptions"])


@router.post(
    "/meetings/{meeting_id}/materials/{material_id}/transcribe",
    response_model=TranscriptionTaskItem,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_material_transcription(
    meeting_id: int,
    material_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
    asr_provider: ASRProvider = Depends(get_asr_provider),
) -> TranscriptionTaskItem:
    """为音视频资料发起异步转写任务（完成后禁止重转写）"""
    task, run_id = await transcription_service.create_transcription_task(
        db, meeting_id, material_id, current_user
    )
    background_tasks.add_task(
        transcription_service.run_transcription_task,
        task.id,
        run_id,
        storage,
        asr_provider,
    )
    return task


@router.post(
    "/meetings/{meeting_id}/transcriptions/{task_id}/retry",
    response_model=TranscriptionTaskItem,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_material_transcription(
    meeting_id: int,
    task_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
    asr_provider: ASRProvider = Depends(get_asr_provider),
) -> TranscriptionTaskItem:
    """重试失败状态的音视频转写任务"""
    task, run_id = await transcription_service.retry_transcription_task(
        db, meeting_id, task_id, current_user
    )
    background_tasks.add_task(
        transcription_service.run_transcription_task,
        task.id,
        run_id,
        storage,
        asr_provider,
    )
    return task


@router.get("/meetings/{meeting_id}/transcriptions", response_model=list[TranscriptionTaskItem])
async def list_meeting_transcriptions(
    meeting_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[TranscriptionTaskItem]:
    """获取指定会议下的音视频转写任务列表"""
    return await transcription_service.list_transcription_tasks(db, meeting_id, current_user.id)


@router.get(
    "/meetings/{meeting_id}/materials/{material_id}/segments",
    response_model=list[MaterialSegmentItem],
)
async def list_material_segments_endpoint(
    meeting_id: int,
    material_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MaterialSegmentItem]:
    """获取指定资料的逐字稿或 Markdown 原子片段列表"""
    return await transcription_service.list_material_segments(
        db, meeting_id, material_id, current_user.id
    )


@router.patch(
    "/meetings/{meeting_id}/materials/{material_id}/segments",
    response_model=list[MaterialSegmentItem],
)
async def update_material_segments_endpoint(
    meeting_id: int,
    material_id: int,
    payload: SegmentsPatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MaterialSegmentItem]:
    """批量保存人工校对后的逐字稿说话人与文本"""
    return await transcription_service.update_material_segments(
        db, meeting_id, material_id, current_user.id, payload
    )
