from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.checkpointer import get_optional_minutes_checkpointer
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.providers.storage import StorageProvider, get_storage_provider
from app.schemas.meeting import MeetingCreate, MeetingDetail, MeetingItem, MeetingUpdate
from app.services import meeting_service

router = APIRouter(prefix="/meetings", tags=["meetings"])


@router.get("", response_model=list[MeetingItem])
async def list_meetings(
    q: str | None = Query(default=None, description="按会议主题模糊搜索"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MeetingItem]:
    """获取当前用户的会议列表"""
    return await meeting_service.list_meetings(db, current_user.id, q=q)


@router.post("", response_model=MeetingDetail, status_code=status.HTTP_201_CREATED)
async def create_meeting(
    payload: MeetingCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeetingDetail:
    """创建属于当前用户的新会议"""
    return await meeting_service.create_meeting(db, current_user.id, payload)


@router.get("/{meeting_id}", response_model=MeetingDetail)
async def get_meeting(
    meeting_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeetingDetail:
    """获取指定会议详情（仅本人可见）"""
    return await meeting_service.get_meeting_detail(db, meeting_id, current_user.id)


@router.patch("/{meeting_id}", response_model=MeetingDetail)
async def update_meeting(
    meeting_id: int,
    payload: MeetingUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeetingDetail:
    """更新指定会议信息（仅本人可改）"""
    return await meeting_service.update_meeting(db, meeting_id, current_user.id, payload)


@router.delete("/{meeting_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_meeting(
    meeting_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
    checkpointer: BaseCheckpointSaver[Any] | None = Depends(get_optional_minutes_checkpointer),
) -> Response:
    """删除指定会议及其关联资料与检查点（仅本人可删）"""
    await meeting_service.delete_meeting(
        db,
        storage,
        meeting_id,
        current_user.id,
        checkpointer=checkpointer,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
