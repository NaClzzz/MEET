import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol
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


class UploadStreamWriter(Protocol):
    """单次上传流式写入器接口，支持边接收边校验体积并原子提交"""

    async def write(self, data: bytes) -> None:
        """写入一段字节并在超出体积上限时立即抛出 FileTooLargeError"""
        ...

    async def commit(self) -> StoredObject:
        """关闭临时文件并原子提交至目标存储键"""
        ...

    async def abort(self) -> None:
        """中止写入并尽力清理临时文件"""
        ...


class LocalUploadStreamWriter:
    """本地磁盘单次上传流式写入器，避免额外临时缓冲拷贝"""

    def __init__(
        self,
        storage_key: str,
        final_path: Path,
        max_bytes: int,
    ) -> None:
        """初始化目标路径、临时文件与体积上限"""
        self._storage_key = storage_key
        self._final_path = final_path
        self._max_bytes = max_bytes
        self._final_path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp_path = final_path.with_name(f"{final_path.name}.tmp.{uuid4().hex}")
        self._file: BinaryIO | None = self._tmp_path.open("wb")
        self._total_size = 0
        self._closed = False

    def _close_handle(self) -> None:
        """安全关闭底层文件句柄"""
        if self._file is not None:
            try:
                self._file.close()
            finally:
                self._file = None

    def _unlink_tmp(self) -> None:
        """尽力删除未提交的临时文件"""
        if self._tmp_path.exists():
            try:
                self._tmp_path.unlink()
            except OSError:
                logger.warning("清理临时上传文件失败: %s", self._tmp_path)

    async def write(self, data: bytes) -> None:
        """校验累计大小并将数据块写入临时文件"""
        if not data:
            return
        self._total_size += len(data)
        if self._total_size > self._max_bytes:
            raise FileTooLargeError("上传文件超出允许的体积上限")
        if self._file is None or self._closed:
            raise RuntimeError("上传写入器已关闭")
        await asyncio.to_thread(self._file.write, data)

    async def commit(self) -> StoredObject:
        """关闭文件句柄并原子重命名至最终存储路径"""
        if self._closed:
            raise RuntimeError("上传写入器已关闭")
        self._closed = True
        try:
            await asyncio.to_thread(self._close_handle)
            await asyncio.to_thread(os.replace, self._tmp_path, self._final_path)
        except Exception:
            await asyncio.to_thread(self._unlink_tmp)
            raise
        return StoredObject(storage_key=self._storage_key, file_size=self._total_size)

    async def abort(self) -> None:
        """关闭句柄并清理临时文件，可重复安全调用"""
        self._closed = True
        await asyncio.to_thread(self._close_handle)
        await asyncio.to_thread(self._unlink_tmp)


class StorageProvider(Protocol):
    """文件存储抽象接口（便于后续切换本地存储与 MinIO/S3）"""

    def open_upload_writer(
        self,
        meeting_id: int,
        ext: str,
        max_bytes: int,
    ) -> UploadStreamWriter:
        """创建面向单次流式上传的写入器，直接边读网络流边校验体积落盘"""
        ...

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

    def open_upload_writer(
        self,
        meeting_id: int,
        ext: str,
        max_bytes: int,
    ) -> LocalUploadStreamWriter:
        """为指定会议创建直接落盘的流式上传写入器"""
        normalized_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        storage_key = f"meetings/{meeting_id}/{uuid4().hex}{normalized_ext}"
        final_path = self.resolve_local_path(storage_key)
        return LocalUploadStreamWriter(
            storage_key=storage_key,
            final_path=final_path,
            max_bytes=max_bytes,
        )

    async def save_upload(
        self,
        meeting_id: int,
        upload_file: UploadFile,
        ext: str,
        max_bytes: int,
    ) -> StoredObject:
        """流式分块落盘上传文件，超限时立即中止并清理临时文件"""
        writer = self.open_upload_writer(meeting_id=meeting_id, ext=ext, max_bytes=max_bytes)
        try:
            while True:
                chunk = await upload_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                await writer.write(chunk)
            return await writer.commit()
        except Exception:
            await writer.abort()
            raise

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
