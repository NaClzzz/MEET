from datetime import datetime, timezone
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
from app.services.meeting_service import get_owned_meeting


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
    """按 Meeting -> MeetingMinutes 行锁互斥在已归档会议下新增待办并同步更新 JSONB"""
    meeting = await get_owned_meeting(db, payload.meeting_id, user_id, for_update=True)

    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == meeting.id)
        .with_for_update()
        .execution_options(populate_existing=True)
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
    minutes.updated_at = datetime.now(timezone.utc)

    await db.flush()
    dto = ActionItemOverviewEntry.model_validate(action_item)
    await db.commit()
    return dto


async def update_action_item_status(
    db: AsyncSession,
    action_item_id: int,
    user_id: int,
    payload: ActionItemStatusUpdate,
) -> ActionItemOverviewEntry:
    """按 ActionItem 单行锁（of=ActionItem，不反向加父锁）更新当前用户单条待办状态"""
    stmt = (
        select(ActionItem)
        .join(Meeting, ActionItem.meeting_id == Meeting.id)
        .where(ActionItem.id == action_item_id, Meeting.created_by == user_id)
        .with_for_update(of=ActionItem)
        .execution_options(populate_existing=True)
    )
    action_item = await db.scalar(stmt)
    if action_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="待办事项不存在")

    action_item.status = payload.status
    action_item.updated_at = datetime.now(timezone.utc)
    await db.flush()
    dto = ActionItemOverviewEntry.model_validate(action_item)
    await db.commit()
    return dto


async def delete_action_item(
    db: AsyncSession,
    action_item_id: int,
    user_id: int,
) -> None:
    """按 Meeting -> MeetingMinutes -> ActionItem 行锁顺序删除待办并同步移除 JSONB 条目"""
    meeting_id = await db.scalar(
        select(ActionItem.meeting_id)
        .join(Meeting, ActionItem.meeting_id == Meeting.id)
        .where(ActionItem.id == action_item_id, Meeting.created_by == user_id)
    )
    if meeting_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="待办事项不存在")

    await get_owned_meeting(db, int(meeting_id), user_id, for_update=True)

    minutes = await db.scalar(
        select(MeetingMinutes)
        .where(MeetingMinutes.meeting_id == int(meeting_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    action_item = await db.scalar(
        select(ActionItem)
        .where(ActionItem.id == action_item_id, ActionItem.meeting_id == int(meeting_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if action_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="待办事项不存在")

    if action_item.client_item_id and minutes is not None and minutes.action_items_draft:
        minutes.action_items_draft = [
            item
            for item in minutes.action_items_draft
            if not (isinstance(item, dict) and item.get("id") == action_item.client_item_id)
        ]
        minutes.updated_at = datetime.now(timezone.utc)

    await db.delete(action_item)
    await db.commit()
