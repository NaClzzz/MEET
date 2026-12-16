from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.providers.embedding import EmbeddingProvider, get_embedding_provider
from app.providers.llm import LLMProvider, get_llm_provider
from app.schemas.minutes import (
    MeetingMinutesResponse,
    MinutesGenerateRequest,
    MinutesUpdateRequest,
)
from app.services.minutes_service import (
    archive_meeting_minutes,
    delete_meeting_minutes,
    get_meeting_minutes,
    run_minutes_generation,
    start_minutes_generation,
    unarchive_meeting_minutes,
    update_meeting_minutes,
)

# 会议纪要生成、编辑与归档路由
router = APIRouter(tags=["minutes"])


@router.get(
    "/meetings/{meeting_id}/minutes",
    response_model=MeetingMinutesResponse | None,
)
async def get_minutes_endpoint(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MeetingMinutesResponse | None:
    """获取当前用户指定会议的纪要详情（尚未生成时返回 null）"""
    return await get_meeting_minutes(db, meeting_id, current_user.id)


@router.post(
    "/meetings/{meeting_id}/minutes/generate",
    response_model=MeetingMinutesResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_minutes_endpoint(
    meeting_id: int,
    background_tasks: BackgroundTasks,
    payload: MinutesGenerateRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> MeetingMinutesResponse:
    """发起初次或覆盖重新生成会议纪要（202 异步后台执行）"""
    material_ids = payload.material_ids if payload is not None else None
    minutes, resolved_ids, generation_id = await start_minutes_generation(
        db=db,
        meeting_id=meeting_id,
        user_id=current_user.id,
        material_ids=material_ids,
    )
    background_tasks.add_task(
        run_minutes_generation,
        meeting_id,
        minutes.id,
        generation_id,
        resolved_ids,
        llm_provider,
    )
    return minutes


@router.put(
    "/meetings/{meeting_id}/minutes",
    response_model=MeetingMinutesResponse,
)
async def update_minutes_endpoint(
    meeting_id: int,
    payload: MinutesUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MeetingMinutesResponse:
    """保存草稿态下的人工编辑内容"""
    return await update_meeting_minutes(db, meeting_id, current_user.id, payload)


@router.post(
    "/meetings/{meeting_id}/minutes/archive",
    response_model=MeetingMinutesResponse,
)
async def archive_minutes_endpoint(
    meeting_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    embedding_provider: EmbeddingProvider = Depends(get_embedding_provider),
) -> MeetingMinutesResponse:
    """同步一键归档：写入结构化待办表与 pgvector 向量知识库"""
    return await archive_meeting_minutes(
        db=db,
        meeting_id=meeting_id,
        user_id=current_user.id,
        embedding_provider=embedding_provider,
        is_disconnected=request.is_disconnected,
    )


@router.post(
    "/meetings/{meeting_id}/minutes/unarchive",
    response_model=MeetingMinutesResponse,
)
async def unarchive_minutes_endpoint(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MeetingMinutesResponse:
    """解除归档：清空该会议待办与向量切片并退回草稿态"""
    return await unarchive_meeting_minutes(db, meeting_id, current_user.id)


@router.delete(
    "/meetings/{meeting_id}/minutes",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_minutes_endpoint(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """删除会议纪要及其关联的待办与向量切片"""
    await delete_meeting_minutes(db, meeting_id, current_user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
