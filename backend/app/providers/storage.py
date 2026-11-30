import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from fastapi import UploadFile

from app.core.config import settings

logger = logging.getLogger(__name__)

# 流式分块写入大小（1MB）
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class StoredObject:
    """已落盘存储对象的元数据"""

    storage_key: str
    file_size: int


class StoragePathError(ValueError):
    """非法或越界存储路径异常"""


class FileTooLargeError(ValueError):
    """上传文件超出允许体积上限异常"""


class StorageProvider(Protocol):
    """文件存储抽象接口（便于后续切换本地存储与 MinIO/S3）"""

    async def save_upload(
        self,
        meeting_id: int,
        upload_file: UploadFile,
        ext: str,
        max_bytes: int,
    ) -> StoredObject:
        """流式保存上传文件并返回存储键与字节大小"""
        ...

    def resolve_local_path(self, storage_key: str) -> Path:
        """将存储键解析为本地安全文件路径"""
        ...

    def delete(self, storage_key: str) -> None:
        """按存储键删除底层文件"""
        ...


class LocalStorageProvider:
    """基于本地磁盘的文件存储实现"""

    def __init__(self, base_dir: str | Path) -> None:
        """初始化本地存储根目录并确保目录存在"""
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(
        self,
        meeting_id: int,
        upload_file: UploadFile,
        ext: str,
        max_bytes: int,
    ) -> StoredObject:
        """流式分块落盘上传文件，超限时立即中止并清理临时文件"""
        normalized_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        storage_key = f"meetings/{meeting_id}/{uuid4().hex}{normalized_ext}"
        final_path = self.resolve_local_path(storage_key)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = final_path.with_name(f"{final_path.name}.tmp.{uuid4().hex}")

        total_size = 0
        try:
            with tmp_path.open("wb") as buffer:
                while True:
                    chunk = await upload_file.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_size += len(chunk)
                    if total_size > max_bytes:
                        raise FileTooLargeError("上传文件超出允许的体积上限")
                    buffer.write(chunk)
            os.replace(tmp_path, final_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.warning("清理临时上传文件失败: %s", tmp_path)
            raise

        return StoredObject(storage_key=storage_key, file_size=total_size)

    def resolve_local_path(self, storage_key: str) -> Path:
        """解析并校验存储键位于存储根目录内，防止路径穿越"""
        if not storage_key or Path(storage_key).is_absolute():
            raise StoragePathError("非法的存储键路径")
        candidate = (self.base_dir / storage_key).resolve()
        if not candidate.is_relative_to(self.base_dir) or candidate == self.base_dir:
            raise StoragePathError("存储键路径越界")
        return candidate

    def delete(self, storage_key: str) -> None:
        """尽力删除本地存储文件，缺失或删除失败时仅记录告警"""
        try:
            target = self.resolve_local_path(storage_key)
        except StoragePathError:
            logger.warning("拒绝删除非法存储键: %s", storage_key)
            return
        try:
            if target.exists() and target.is_file():
                target.unlink()
        except OSError as exc:
            logger.warning("删除本地存储文件失败 (%s): %s", storage_key, exc)


def get_storage_provider() -> StorageProvider:
    """获取当前配置的文件存储提供器依赖"""
    return LocalStorageProvider(settings.storage_local_dir)
