from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.checkpointer import delete_checkpointer_threads
from app.models.material import Material
from app.models.meeting import Meeting
from app.models.minutes_revision import MinutesRevision
from app.providers.storage import StorageProvider
from app.schemas.meeting import (
    MeetingCreate,
    MeetingDetail,
    MeetingItem,
    MeetingUpdate,
    normalize_datetime_for_compare,
)


async def list_meetings(
    db: AsyncSession,
    user_id: int,
    q: str | None = None,
) -> list[MeetingItem]:
    """查询当前用户的会议列表（支持主题关键词筛选与资料数统计）"""
    count_subquery = (
        select(
            Material.meeting_id.label("meeting_id"),
            func.count(Material.id).label("material_count"),
        )
        .group_by(Material.meeting_id)
        .subquery()
    )

    stmt = (
        select(
            Meeting,
            func.coalesce(count_subquery.c.material_count, 0).label("material_count"),
        )
        .outerjoin(count_subquery, Meeting.id == count_subquery.c.meeting_id)
        .where(Meeting.created_by == user_id)
    )

    if q is not None and q.strip():
        keyword = f"%{q.strip()}%"
        stmt = stmt.where(Meeting.title.ilike(keyword))

    stmt = stmt.order_by(Meeting.updated_at.desc(), Meeting.id.desc())
    rows = (await db.execute(stmt)).all()

    items: list[MeetingItem] = []
    for meeting, material_count in rows:
        item = MeetingItem.model_validate(meeting)
        item.material_count = int(material_count or 0)
        items.append(item)
    return items


async def get_owned_meeting(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    *,
    for_update: bool = False,
) -> Meeting:
    """获取属于当前用户的会议（可选加行锁并刷新实例），不存在或无权访问统一抛出 404"""
    stmt = select(Meeting).where(Meeting.id == meeting_id, Meeting.created_by == user_id)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    meeting = await db.scalar(stmt)
    if meeting is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会议不存在",
        )
    return meeting


async def get_meeting_detail(db: AsyncSession, meeting_id: int, user_id: int) -> MeetingDetail:
    """获取当前用户指定会议的详情及资料计数"""
    meeting = await get_owned_meeting(db, meeting_id, user_id)
    material_count = await db.scalar(
        select(func.count(Material.id)).where(Material.meeting_id == meeting.id),
    )
    detail = MeetingDetail.model_validate(meeting)
    detail.material_count = int(material_count or 0)
    return detail


async def create_meeting(
    db: AsyncSession,
    user_id: int,
    payload: MeetingCreate,
) -> MeetingDetail:
    """创建新会议并归属当前登录用户（提交前 flush 构造 DTO，避免提交后多余 refresh）"""
    meeting = Meeting(
        created_by=user_id,
        title=payload.title,
        start_time=payload.start_time,
        end_time=payload.end_time,
        host=payload.host,
        participants=payload.participants,
        agenda=payload.agenda,
    )
    db.add(meeting)
    await db.flush()
    detail = MeetingDetail.model_validate(meeting)
    detail.material_count = 0
    await db.commit()
    return detail


async def update_meeting(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
    payload: MeetingUpdate,
) -> MeetingDetail:
    """加会议行锁局部更新当前用户的会议信息，合并校验起止时间顺序后短事务提交"""
    meeting = await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    updates = payload.model_dump(exclude_unset=True)

    next_start = updates.get("start_time", meeting.start_time)
    next_end = updates.get("end_time", meeting.end_time)
    if next_start is not None and next_end is not None:
        if normalize_datetime_for_compare(next_end) < normalize_datetime_for_compare(next_start):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="结束时间不能早于开始时间",
            )

    for field_name, field_value in updates.items():
        setattr(meeting, field_name, field_value)

    if updates:
        meeting.updated_at = datetime.now(timezone.utc)
        await db.flush()

    material_count = await db.scalar(
        select(func.count(Material.id)).where(Material.meeting_id == meeting.id),
    )
    detail = MeetingDetail.model_validate(meeting)
    detail.material_count = int(material_count or 0)
    await db.commit()
    return detail


async def delete_meeting(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    user_id: int,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> None:
    """加会议行锁删除当前用户的会议，级联删除资料与纪要并在提交后尽力清理底层文件与检查点"""
    meeting = await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    storage_keys = list(
        (
            await db.scalars(
                select(Material.storage_key).where(Material.meeting_id == meeting.id),
            )
        ).all(),
    )
    revision_thread_ids = list(
        (
            await db.scalars(
                select(MinutesRevision.thread_id).where(MinutesRevision.meeting_id == meeting.id),
            )
        ).all(),
    )

    await db.delete(meeting)
    await db.commit()

    for key in storage_keys:
        storage.delete(key)
    await delete_checkpointer_threads(checkpointer, revision_thread_ids)
