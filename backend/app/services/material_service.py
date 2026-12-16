import asyncio
import codecs
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import unquote

from fastapi import HTTPException, Request, UploadFile, status
from python_multipart import multipart
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import create_material_access_token, verify_material_access_token
from app.models.material import Material
from app.models.material_segment import MaterialSegment
from app.models.meeting import Meeting
from app.models.transcription_task import TranscriptionTask
from app.models.user import User
from app.providers.storage import (
    FileTooLargeError,
    StoragePathError,
    StorageProvider,
    StoredObject,
    UploadStreamWriter,
)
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

# 非文件表单字段允许的最大字节数（避免无关字段占用内存）
MAX_NON_FILE_FIELD_BYTES = 64 * 1024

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


@dataclass(frozen=True)
class _StreamedUploadMeta:
    """流式 multipart 解析并直接落盘后的文件元数据"""

    raw_name: str
    material_type: MaterialType
    mime_type: str
    stored: StoredObject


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


def _safe_decode(raw: bytes, charset: str) -> str:
    """按指定字符集安全解码字节串，解码失败时回退 latin-1"""
    try:
        return raw.decode(charset)
    except (UnicodeDecodeError, LookupError):
        return raw.decode("latin-1")


def _extract_multipart_filename(options: dict[bytes, bytes], charset: str) -> str | None:
    """从 Content-Disposition 参数提取文件名，兼容 RFC 5987 filename* 与常规 filename"""
    if b"filename*" in options:
        raw_ext = options[b"filename*"].decode("latin-1").strip()
        parts = raw_ext.split("'", 2)
        if len(parts) == 3:
            enc = parts[0].strip() or "utf-8"
            try:
                return unquote(parts[2], encoding=enc)
            except LookupError:
                return unquote(parts[2], encoding="utf-8")
    if b"filename" in options:
        return _safe_decode(options[b"filename"], charset)
    return None


def _parse_content_length_header(request: Request) -> int | None:
    """安全解析请求头中的 Content-Length，缺失或非法时返回 None"""
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    try:
        value = int(raw.strip())
        return value if value >= 0 else None
    except ValueError:
        return None


def _normalize_filename(filename: str | None) -> str:
    """规整上传文件名并校验非空与最大长度"""
    raw_name = Path(filename or "").name.strip()
    if not raw_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="文件名不能为空",
        )
    if len(raw_name) > 255:
        raw_name = raw_name[-255:]
    return raw_name


async def _stream_multipart_file_to_storage(
    request: Request,
    storage: StorageProvider,
    meeting_id: int,
) -> _StreamedUploadMeta:
    """直接流式解析 multipart/form-data 中的 file 字段并写入存储，避免临时文件二次落盘"""
    raw_content_type = request.headers.get("content-type", "")
    media_type, params = parse_options_header(raw_content_type)
    if media_type.lower() != b"multipart/form-data" or b"boundary" not in params:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="请使用 multipart/form-data 上传文件",
        )

    raw_charset = params.get(b"charset", b"utf-8")
    charset_str = raw_charset.decode("latin-1") if isinstance(raw_charset, bytes) else str(raw_charset)
    try:
        charset = codecs.lookup(charset_str).name
    except LookupError:
        charset = "utf-8"

    boundary = params[b"boundary"]
    content_length = _parse_content_length_header(request)
    overhead_bytes = settings.max_upload_request_overhead_bytes

    if (
        content_length is not None
        and content_length > settings.max_media_upload_bytes + overhead_bytes
    ):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="上传文件超出允许的体积上限",
        )

    header_name = b""
    header_value = b""
    part_headers: dict[bytes, bytes] = {}
    is_target_file_part = False
    non_file_bytes = 0
    file_seen = False
    file_completed = False
    pending_chunks: list[bytes] = []

    raw_name: str | None = None
    material_type: MaterialType | None = None
    mime_type: str | None = None
    writer: UploadStreamWriter | None = None

    def on_part_begin() -> None:
        """重置当前 multipart 分段状态"""
        nonlocal header_name, header_value, part_headers, is_target_file_part, non_file_bytes
        header_name = b""
        header_value = b""
        part_headers = {}
        is_target_file_part = False
        non_file_bytes = 0

    def on_header_field(data: bytes, start: int, end: int) -> None:
        """累积当前分段请求头名称"""
        nonlocal header_name
        header_name += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        """累积当前分段请求头值"""
        nonlocal header_value
        header_value += data[start:end]

    def on_header_end() -> None:
        """保存当前分段单个请求头"""
        nonlocal header_name, header_value
        part_headers[header_name.lower()] = header_value
        header_name = b""
        header_value = b""

    def on_headers_finished() -> None:
        """在收到文件分段头部的瞬间完成扩展名与类型体积上限前置校验并打开流式写入器"""
        nonlocal is_target_file_part, file_seen, raw_name, material_type, mime_type, writer
        disposition_raw = part_headers.get(b"content-disposition", b"")
        _, options = parse_options_header(disposition_raw)
        field_name_bytes = options.get(b"name")
        if field_name_bytes is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="multipart 字段缺少 name 属性",
            )
        field_name = _safe_decode(field_name_bytes, charset)
        extracted_filename = _extract_multipart_filename(options, charset)

        if field_name != "file" or extracted_filename is None:
            is_target_file_part = False
            return

        if file_seen:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="单次请求仅支持上传一份文件",
            )

        file_seen = True
        is_target_file_part = True
        normalized_name = _normalize_filename(extracted_filename)
        ext, resolved_type, max_bytes = _classify_extension(normalized_name)

        # 已拿到扩展名与对应类型上限（如 Markdown 10MB），若 Content-Length 明显超限直接拒绝，零字节落盘
        if content_length is not None and content_length > max_bytes + overhead_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="上传文件超出允许的体积上限",
            )

        part_ct_bytes = part_headers.get(b"content-type")
        part_content_type = _safe_decode(part_ct_bytes, "latin-1") if part_ct_bytes else None

        raw_name = normalized_name
        material_type = resolved_type
        mime_type = _resolve_mime_type(ext, part_content_type)
        writer = storage.open_upload_writer(
            meeting_id=meeting_id,
            ext=ext,
            max_bytes=max_bytes,
        )

    def on_part_data(data: bytes, start: int, end: int) -> None:
        """收集文件分段待写入字节块，并限制无关表单字段体积"""
        nonlocal non_file_bytes
        piece = data[start:end]
        if is_target_file_part:
            if piece:
                pending_chunks.append(piece)
        else:
            non_file_bytes += len(piece)
            if non_file_bytes > MAX_NON_FILE_FIELD_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="非文件表单字段超出允许大小",
                )

    def on_part_end() -> None:
        """标记目标文件分段结束"""
        nonlocal is_target_file_part, file_completed
        if is_target_file_part:
            file_completed = True
            is_target_file_part = False

    parser = multipart.MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )

    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            parser.write(chunk)
            if pending_chunks:
                assert writer is not None
                for piece in pending_chunks:
                    await writer.write(piece)
                pending_chunks.clear()
        parser.finalize()
        if pending_chunks and writer is not None:
            for piece in pending_chunks:
                await writer.write(piece)
            pending_chunks.clear()

        if not file_seen or not file_completed or writer is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="缺少上传文件字段 file",
            )

        stored = await writer.commit()
    except FileTooLargeError as exc:
        if writer is not None:
            await writer.abort()
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except FormParserError as exc:
        if writer is not None:
            await writer.abort()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的 multipart 上传数据",
        ) from exc
    except BaseException:
        if writer is not None:
            await writer.abort()
        raise

    assert raw_name is not None and material_type is not None and mime_type is not None
    return _StreamedUploadMeta(
        raw_name=raw_name,
        material_type=material_type,
        mime_type=mime_type,
        stored=stored,
    )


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


def _is_meeting_foreign_key_violation(exc: IntegrityError) -> bool:
    """判断数据库 IntegrityError 是否由所属会议已被并发删除的外键约束 23503 引起"""
    orig = getattr(exc, "orig", None)
    driver_exc = getattr(exc, "driver_exception", None) or orig
    sqlstate = getattr(driver_exc, "sqlstate", None) or getattr(orig, "sqlstate", None) or getattr(
        orig, "pgcode", None
    )
    if sqlstate != "23503":
        return False
    detail_text = f"{driver_exc} {orig} {exc}".lower()
    return "meeting" in detail_text


async def _persist_uploaded_material(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    user_id: int,
    uploader_name: str,
    meta: _StreamedUploadMeta,
) -> MaterialItem:
    """先在事务外解析 Markdown，再在锁 Meeting 的短事务内落库；仅提交前失败才清理已落盘文件"""
    parsed_segments = []
    try:
        if meta.material_type == "markdown":
            local_path = storage.resolve_local_path(meta.stored.storage_key)
            markdown_text = await asyncio.to_thread(
                local_path.read_text,
                encoding="utf-8",
                errors="replace",
            )
            parsed_segments = parse_markdown_segments(markdown_text)
    except Exception:
        storage.delete(meta.stored.storage_key)
        raise

    committed = False
    try:
        await get_owned_meeting(db, meeting_id, user_id, for_update=True)
        material = Material(
            meeting_id=meeting_id,
            uploaded_by=user_id,
            original_filename=meta.raw_name,
            material_type=meta.material_type,
            mime_type=meta.mime_type,
            file_size=meta.stored.file_size,
            storage_key=meta.stored.storage_key,
        )
        db.add(material)
        await db.flush()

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
        dto = _to_material_item(material, uploader_name, segment_count=segment_count)
        await db.commit()
        committed = True
    except IntegrityError as exc:
        if not committed:
            await db.rollback()
            storage.delete(meta.stored.storage_key)
        if _is_meeting_foreign_key_violation(exc):
            raise AppError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="NOT_FOUND",
                message="会议不存在",
            ) from exc
        raise
    except Exception:
        if not committed:
            await db.rollback()
            storage.delete(meta.stored.storage_key)
        raise

    return dto


async def upload_material_from_request(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    user: User,
    request: Request,
) -> MaterialItem:
    """先校验会议归属并释放读事务，再直接流式解析 multipart 校验体积并落盘保存"""
    user_id = user.id
    uploader_name = user.display_name
    await get_owned_meeting(db, meeting_id, user_id)
    # 接收大文件网络流前先结束只读事务并归还连接，避免长时间占用连接池
    await db.rollback()

    meta = await _stream_multipart_file_to_storage(
        request=request,
        storage=storage,
        meeting_id=meeting_id,
    )
    return await _persist_uploaded_material(
        db=db,
        storage=storage,
        meeting_id=meeting_id,
        user_id=user_id,
        uploader_name=uploader_name,
        meta=meta,
    )


async def upload_material(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    user: User,
    upload_file: UploadFile,
) -> MaterialItem:
    """兼容 UploadFile 入参的资料上传实现（校验归属、格式与体积上限后流式落盘）"""
    user_id = user.id
    uploader_name = user.display_name
    await get_owned_meeting(db, meeting_id, user_id)
    await db.rollback()

    raw_name = _normalize_filename(upload_file.filename)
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

    return await _persist_uploaded_material(
        db=db,
        storage=storage,
        meeting_id=meeting_id,
        user_id=user_id,
        uploader_name=uploader_name,
        meta=_StreamedUploadMeta(
            raw_name=raw_name,
            material_type=material_type,
            mime_type=mime_type,
            stored=stored,
        ),
    )


async def delete_material(
    db: AsyncSession,
    storage: StorageProvider,
    meeting_id: int,
    material_id: int,
    user_id: int,
) -> None:
    """按 Meeting -> Material 行锁顺序删除本人会议下的指定资料，提交后尽力清理底层文件"""
    await get_owned_meeting(db, meeting_id, user_id, for_update=True)
    material = await db.scalar(
        select(Material)
        .where(Material.id == material_id, Material.meeting_id == meeting_id)
        .with_for_update()
        .execution_options(populate_existing=True),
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
