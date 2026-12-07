from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.schemas.action_item import (
    ActionItemCreate,
    ActionItemMeetingGroup,
    ActionItemOverviewEntry,
    ActionItemStatusUpdate,
)
from app.services import action_item_service

router = APIRouter(prefix="/action-items", tags=["action-items"])


@router.get("", response_model=list[ActionItemMeetingGroup])
async def list_action_items(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ActionItemMeetingGroup]:
    """获取当前用户按会议分组的全部已归档待办事项"""
    return await action_item_service.list_action_item_groups(db, current_user.id)


@router.post("", response_model=ActionItemOverviewEntry, status_code=status.HTTP_201_CREATED)
async def create_action_item(
    payload: ActionItemCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ActionItemOverviewEntry:
    """在当前用户所属的已归档会议下新增一条待办事项"""
    return await action_item_service.create_action_item(db, current_user.id, payload)


@router.patch("/{action_item_id}", response_model=ActionItemOverviewEntry)
async def update_action_item_status(
    action_item_id: int,
    payload: ActionItemStatusUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ActionItemOverviewEntry:
    """切换当前用户所属单条待办事项的完成状态"""
    return await action_item_service.update_action_item_status(
        db,
        action_item_id,
        current_user.id,
        payload,
    )


@router.delete("/{action_item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_action_item(
    action_item_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """删除当前用户所属的单条待办事项"""
    await action_item_service.delete_action_item(db, action_item_id, current_user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
