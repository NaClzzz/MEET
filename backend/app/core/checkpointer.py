import asyncio
import logging
from collections.abc import Iterable
from typing import Any, Literal

from fastapi import Request
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool

from app.core.config import settings

logger = logging.getLogger(__name__)

# Checkpointer 后端类型字面量
CheckpointerBackend = Literal["postgres", "memory"]


def to_psycopg_conninfo(database_url: str) -> str:
    """将 SQLAlchemy 异步连接串转换为 psycopg3 标准 PostgreSQL 连接串"""
    cleaned = database_url.strip()
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned.removeprefix("postgresql+asyncpg://")
    if cleaned.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned.removeprefix("postgresql+psycopg://")
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned.removeprefix("postgres://")
    return cleaned


def _ensure_psycopg_compatible_event_loop() -> None:
    """在 Windows 下校验当前事件循环非 ProactorEventLoop，避免 psycopg3 异步模式隐式崩溃"""
    proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
    if proactor_cls is None:
        return
    running_loop = asyncio.get_running_loop()
    if isinstance(running_loop, proactor_cls):
        raise RuntimeError(
            "Windows 下 psycopg 异步连接池不支持 ProactorEventLoop；"
            "请使用 `uv run uvicorn app.main:app --reload`（SelectorEventLoop）启动，"
            "或在本地调试/单测中设置 MINUTES_CHECKPOINTER_BACKEND=memory"
        )


class MinutesCheckpointerManager:
    """纪要局部修订 HITL LangGraph Checkpointer 生命周期管理器（支持 Postgres 与内存模式）"""

    def __init__(
        self,
        *,
        backend: CheckpointerBackend | None = None,
        database_url: str | None = None,
    ) -> None:
        """初始化 Checkpointer 管理器配置"""
        self._backend_override = backend
        self._database_url_override = database_url
        self._pool: AsyncConnectionPool[Any] | None = None
        self._checkpointer: BaseCheckpointSaver[Any] | None = None

    @property
    def backend(self) -> CheckpointerBackend:
        """解析当前生效的 Checkpointer 后端模式"""
        return self._backend_override or settings.minutes_checkpointer_backend

    @property
    def database_url(self) -> str:
        """解析当前生效的数据库连接串"""
        return self._database_url_override or settings.database_url

    async def startup(self) -> BaseCheckpointSaver[Any]:
        """在应用 lifespan 启动阶段初始化 Checkpointer（Postgres 模式会建池并幂等建表）"""
        if self._checkpointer is not None:
            return self._checkpointer

        if self.backend == "memory":
            self._checkpointer = InMemorySaver()
            logger.info("纪要 HITL Checkpointer 已启用 InMemorySaver（memory 模式）")
            return self._checkpointer

        _ensure_psycopg_compatible_event_loop()
        conninfo = to_psycopg_conninfo(self.database_url)
        pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            conninfo=conninfo,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        try:
            await pool.open()
            saver = AsyncPostgresSaver(pool)
            await saver.setup()
        except Exception:
            await pool.close()
            raise

        self._pool = pool
        self._checkpointer = saver
        logger.info("纪要 HITL Checkpointer 已连接 AsyncPostgresSaver 并完成初始化")
        return saver

    async def shutdown(self) -> None:
        """在应用 lifespan 关闭阶段释放连接池并清空状态"""
        pool = self._pool
        self._pool = None
        self._checkpointer = None
        if pool is not None:
            await pool.close()

    def get_checkpointer(self) -> BaseCheckpointSaver[Any]:
        """返回当前活跃的 Checkpointer 实例（memory 模式支持测试场景惰性初始化）"""
        if self._checkpointer is not None:
            return self._checkpointer
        if self.backend == "memory":
            self._checkpointer = InMemorySaver()
            return self._checkpointer
        raise RuntimeError(
            "纪要 HITL Checkpointer 尚未初始化，请确认应用 lifespan 已执行或通过依赖覆盖注入 Checkpointer"
        )

    def get_checkpointer_if_ready(self) -> BaseCheckpointSaver[Any] | None:
        """返回已就绪的 Checkpointer 实例，未初始化时返回 None（用于清理路径优雅降级）"""
        if self._checkpointer is not None:
            return self._checkpointer
        if self.backend == "memory":
            self._checkpointer = InMemorySaver()
            return self._checkpointer
        return None


# 全局纪要 HITL Checkpointer 管理器单例
minutes_checkpointer_manager = MinutesCheckpointerManager()


def get_minutes_checkpointer() -> BaseCheckpointSaver[Any]:
    """FastAPI 依赖：获取当前生效的纪要 HITL Checkpointer 实例"""
    return minutes_checkpointer_manager.get_checkpointer()


def get_optional_minutes_checkpointer(request: Request) -> BaseCheckpointSaver[Any] | None:
    """FastAPI 依赖：优先读取测试覆盖的 Checkpointer，否则返回已就绪实例（未启动时返回 None）"""
    override = request.app.dependency_overrides.get(get_minutes_checkpointer)
    if callable(override):
        return override()
    return minutes_checkpointer_manager.get_checkpointer_if_ready()


async def delete_checkpointer_threads(
    checkpointer: BaseCheckpointSaver[Any] | None,
    thread_ids: Iterable[str],
) -> None:
    """在业务事务提交后尽力清理指定 thread_id 对应的 LangGraph 检查点数据，避免隐私残留"""
    if checkpointer is None:
        return
    unique_ids = list(dict.fromkeys(tid for tid in thread_ids if tid))
    for thread_id in unique_ids:
        try:
            await checkpointer.adelete_thread(thread_id)
        except Exception:
            logger.warning(
                "清理 LangGraph Checkpointer 线程失败 (thread_id=%s)",
                thread_id,
                exc_info=True,
            )
