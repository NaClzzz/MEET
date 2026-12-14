from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.action_item import ActionItem
from app.models.meeting import Meeting
from app.models.meeting_minutes import MeetingMinutes
from app.schemas.action_item import (
    ActionItemCreate,
    ActionItemMeetingGroup,
    ActionItemOverviewEntry,
    ActionItemStatusUpdate,
)


async def list_action_item_groups(
    db: AsyncSession,
    user_id: int,
) -> list[ActionItemMeetingGroup]:
    """查询当前用户全部已归档待办事项，并按会议分组返回"""
    stmt = (
        select(ActionItem, Meeting)
        .join(Meeting, ActionItem.meeting_id == Meeting.id)
        .where(Meeting.created_by == user_id)
        .order_by(Meeting.updated_at.desc(), Meeting.id.desc(), ActionItem.id.asc())
    )
    rows = (await db.execute(stmt)).all()

    groups: dict[int, ActionItemMeetingGroup] = {}
    for action_item, meeting in rows:
        group = groups.get(meeting.id)
        if group is None:
            group = ActionItemMeetingGroup(
                meeting_id=meeting.id,
                meeting_title=meeting.title,
                meeting_start_time=meeting.start_time,
                meeting_end_time=meeting.end_time,
                meeting_host=meeting.host,
                items=[],
            )
            groups[meeting.id] = group
        group.items.append(ActionItemOverviewEntry.model_validate(action_item))

    return list(groups.values())


async def create_action_item(
    db: AsyncSession,
    user_id: int,
    payload: ActionItemCreate,
) -> ActionItemOverviewEntry:
    """在当前用户所属的已归档会议下新增待办事项，并同步写入纪要待办列表"""
    meeting = await db.scalar(
        select(Meeting).where(Meeting.id == payload.meeting_id, Meeting.created_by == user_id)
    )
    if meeting is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议不存在")

    minutes = await db.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting.id)
    )
    if minutes is None or minutes.status != "archived":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="仅已归档会议支持在待办总览中新增条目",
        )

    client_item_id = f"act_{uuid4().hex[:8]}"
    action_item = ActionItem(
        meeting_id=meeting.id,
        minutes_id=minutes.id,
        client_item_id=client_item_id,
        title=payload.title,
        assignee=payload.assignee,
        due_date=payload.due_date,
        status="pending",
    )
    db.add(action_item)

    existing_draft = list(minutes.action_items_draft or [])
    existing_draft.append(
        {
            "id": client_item_id,
            "title": payload.title,
            "assignee": payload.assignee,
            "due_date": payload.due_date,
            "citations": [],
        }
    )
    minutes.action_items_draft = existing_draft

    await db.commit()
    await db.refresh(action_item)
    return ActionItemOverviewEntry.model_validate(action_item)


async def update_action_item_status(
    db: AsyncSession,
    action_item_id: int,
    user_id: int,
    payload: ActionItemStatusUpdate,
) -> ActionItemOverviewEntry:
    """更新当前用户所属单条待办事项的完成状态"""
    stmt = (
        select(ActionItem)
        .join(Meeting, ActionItem.meeting_id == Meeting.id)
        .where(ActionItem.id == action_item_id, Meeting.created_by == user_id)
    )
    action_item = await db.scalar(stmt)
    if action_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="待办事项不存在")

    action_item.status = payload.status
    await db.commit()
    await db.refresh(action_item)
    return ActionItemOverviewEntry.model_validate(action_item)


async def delete_action_item(
    db: AsyncSession,
    action_item_id: int,
    user_id: int,
) -> None:
    """删除当前用户所属的单条待办事项，并同步从对应纪要待办列表中移除"""
    stmt = (
        select(ActionItem)
        .join(Meeting, ActionItem.meeting_id == Meeting.id)
        .where(ActionItem.id == action_item_id, Meeting.created_by == user_id)
    )
    action_item = await db.scalar(stmt)
    if action_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="待办事项不存在")

    if action_item.client_item_id:
        minutes = await db.scalar(
            select(MeetingMinutes).where(MeetingMinutes.id == action_item.minutes_id)
        )
        if minutes is not None and minutes.action_items_draft:
            minutes.action_items_draft = [
                item
                for item in minutes.action_items_draft
                if not (isinstance(item, dict) and item.get("id") == action_item.client_item_id)
            ]

    await db.delete(action_item)
    await db.commit()
