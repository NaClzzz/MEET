import mimetypes
from pathlib import Path
from typing import cast

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_material_access_token, verify_material_access_token
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
from app.models.transcription_task import TranscriptionTask
from app.models.user import User
from app.providers.storage import FileTooLargeError, StoragePathError, StorageProvider
from app.rag.markdown_parser import parse_markdown_segments
from app.schemas.material import (
    MaterialAccessTokenResponse,
    MaterialItem,
    MaterialTranscriptionStatus,
    MaterialType,
)
from app.services.meeting_service import get_owned_meeting

# 支持的音视频与 Markdown 扩展名白名单
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm"}
MARKDOWN_EXTENSIONS = {".md", ".markdown"}

# 扩展名到兜底 MIME 类型的映射
FALLBACK_MIME_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
}


def _classify_extension(filename: str) -> tuple[str, MaterialType, int]:
    """根据文件名后缀判定资料类型与允许的最大字节数"""
    ext = Path(filename).suffix.lower()
    if ext in AUDIO_EXTENSIONS:
        return ext, "audio", settings.max_media_upload_bytes
    if ext in VIDEO_EXTENSIONS:
        return ext, "video", settings.max_media_upload_bytes
    if ext in MARKDOWN_EXTENSIONS:
        return ext, "markdown", settings.max_markdown_upload_bytes
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail="不支持的文件格式，仅支持音频(.mp3/.wav/.m4a/.ogg/.flac)、视频(.mp4/.mov/.mkv/.webm)和 Markdown(.md/.markdown)",
    )


def _resolve_mime_type(ext: str, content_type: str | None) -> str:
    """结合上传 Content-Type 与扩展名推断合理的 MIME 类型"""
    if ext in MARKDOWN_EXTENSIONS:
        return "text/markdown; charset=utf-8"
    if content_type and content_type != "application/octet-stream":
        return content_type
    guessed, _ = mimetypes.guess_type(f"file{ext}")
    return guessed or FALLBACK_MIME_TYPES.get(ext, "application/octet-stream")


def _to_material_item(
    material: Material,
    uploader_name: str,
    transcription_status: MaterialTranscriptionStatus = "none",
    transcription_task_id: int | None = None,
    segment_count: int = 0,
) -> MaterialItem:
    """将 ORM 资料模型与上传人展示名、转写状态及片段数组装为响应 DTO"""
    return MaterialItem(
        id=material.id,
        meeting_id=material.meeting_id,
        original_filename=material.original_filename,
        material_type=cast(MaterialType, material.material_type),
        mime_type=material.mime_type,
        file_size=material.file_size,
        uploaded_by=material.uploaded_by,
        uploader_name=uploader_name,
        transcription_status=transcription_status,
        transcription_task_id=transcription_task_id,
        segment_count=segment_count,
        created_at=material.created_at,
    )


async def list_materials(
    db: AsyncSession,
    meeting_id: int,
    user_id: int,
) -> list[MaterialItem]:
    """查询指定会议下按上传时间倒序排列的资料列表（含转写状态与片段数）"""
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
            Material,
            User.display_name,
            TranscriptionTask.status,
            TranscriptionTask.id,
            func.coalesce(seg_count_subq.c.segment_count, 0),
        )
        .join(User, Material.uploaded_by == User.id)
        .outerjoin(TranscriptionTask, TranscriptionTask.material_id == Material.id)
        .outerjoin(seg_count_subq, seg_count_subq.c.material_id == Material.id)
        .where(Material.meeting_id == meeting_id)
        .order_by(Material.created_at.desc(), Material.id.desc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        _to_material_item(
            material=material,
            uploader_name=display_name,
            transcription_status=cast(MaterialTranscriptionStatus, task_status or "none"),
            transcription_task_id=task_id,
            segment_count=int(segment_count),
        )
        for material, display_name, task_status, task_id, segment_count in rows
    ]


async def upload_material(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    user: User,
    upload_file: UploadFile,
) -> MaterialItem:
    """校验会议归属、格式与体积上限后流式落盘并保存资料记录"""
    await get_owned_meeting(db, meeting_id, user.id)

    raw_name = Path(upload_file.filename or "").name.strip()
    if not raw_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="文件名不能为空",
        )
    if len(raw_name) > 255:
        raw_name = raw_name[-255:]

    ext, material_type, max_bytes = _classify_extension(raw_name)
    mime_type = _resolve_mime_type(ext, upload_file.content_type)

    try:
        stored = await storage.save_upload(
            meeting_id=meeting_id,
            upload_file=upload_file,
            ext=ext,
            max_bytes=max_bytes,
        )
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc

    material = Material(
        meeting_id=meeting_id,
        uploaded_by=user.id,
        original_filename=raw_name,
        material_type=material_type,
        mime_type=mime_type,
        file_size=stored.file_size,
        storage_key=stored.storage_key,
    )
    db.add(material)
    segment_count = 0
    try:
        await db.flush()
        if material_type == "markdown":
            local_path = storage.resolve_local_path(stored.storage_key)
            markdown_text = local_path.read_text(encoding="utf-8", errors="replace")
            parsed_segments = parse_markdown_segments(markdown_text)
            for idx, seg in enumerate(parsed_segments):
                db.add(
                    MaterialSegment(
                        meeting_id=meeting_id,
                        material_id=material.id,
                        seq=idx,
                        source_type="markdown",
                        speaker=None,
                        start_ms=None,
                        end_ms=None,
                        heading=seg.heading,
                        text=seg.text,
                    )
                )
            segment_count = len(parsed_segments)
        await db.commit()
        await db.refresh(material)
    except Exception:
        await db.rollback()
        storage.delete(stored.storage_key)
        raise

    return _to_material_item(material, user.display_name, segment_count=segment_count)


async def delete_material(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    material_id: int,
    user_id: int,
) -> None:
    """删除本人会议下的指定资料，事务提交后尽力清理底层文件"""
    await get_owned_meeting(db, meeting_id, user_id)
    material = await db.scalar(
        select(Material).where(Material.id == material_id, Material.meeting_id == meeting_id),
    )
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="资料不存在",
        )
    storage_key = material.storage_key
    await db.delete(material)
    await db.commit()
    storage.delete(storage_key)


async def issue_material_access_token(
    db: AsyncSession,
    material_id: int,
    user_id: int,
) -> MaterialAccessTokenResponse:
    """为本人会议下的资料签发短效只读访问票据"""
    material = await db.scalar(
        select(Material)
        .join(Meeting, Material.meeting_id == Meeting.id)
        .where(Material.id == material_id, Meeting.created_by == user_id),
    )
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="资料不存在",
        )
    token, expires_in = create_material_access_token(user_id=user_id, material_id=material.id)
    return MaterialAccessTokenResponse(
        token=token,
        expires_in=expires_in,
        content_url=f"/api/v1/materials/{material.id}/content?token={token}",
    )


async def resolve_material_for_content(
    db: AsyncSession,
    storage: StorageProvider,
    material_id: int,
    token: str,
) -> tuple[Material, Path]:
    """校验短效访问票据与资料归属，并返回资料实体及本地文件路径"""
    uid = verify_material_access_token(token, expected_material_id=material_id)
    material = await db.scalar(
        select(Material)
        .join(Meeting, Material.meeting_id == Meeting.id)
        .where(Material.id == material_id, Meeting.created_by == uid),
    )
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="资料不存在",
        )
    try:
        local_path = storage.resolve_local_path(material.storage_key)
    except StoragePathError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="资料文件不可用",
        ) from exc

    if not local_path.exists() or not local_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="资料文件不存在",
        )
    return material, local_path
