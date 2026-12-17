from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.v1.router import api_router
from app.core.checkpointer import minutes_checkpointer_manager
from app.core.config import settings
from app.core.database import async_session_factory, engine, get_db
from app.core.errors import register_exception_handlers
from app.core.middleware import RequestBodySizeLimitMiddleware, RequestIdMiddleware
from app.core.seed import seed_demo_users
from app.services.minutes_service import recover_interrupted_minutes
from app.services.transcription_service import recover_interrupted_tasks


@asynccontextmanager
async def lifespan(_: FastAPI):
    """单应用 Worker 生命周期管理：冷启动初始化存储、Checkpointer、演示账号与中断任务恢复，关闭时释放资源"""
    Path(settings.storage_local_dir).mkdir(parents=True, exist_ok=True)
    await minutes_checkpointer_manager.startup()
    try:
        async with async_session_factory() as session:
            await seed_demo_users(session)
            await recover_interrupted_tasks(session)
            await recover_interrupted_minutes(session)
        yield
    finally:
        await minutes_checkpointer_manager.shutdown()
        await engine.dispose()


fastapi_app = FastAPI(title=settings.app_name, lifespan=lifespan)
register_exception_handlers(fastapi_app)
fastapi_app.add_middleware(RequestBodySizeLimitMiddleware)


@fastapi_app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    """检查服务与 PostgreSQL 数据库连通性"""
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok"}


fastapi_app.include_router(api_router, prefix="/api/v1")

# 外层纯 ASGI 包装：RequestIdMiddleware -> CORSMiddleware -> FastAPI(含 ServerErrorMiddleware)
# 确保未捕获 500 与 413 限流响应均携带 CORS 头与一致的 X-Request-Id
_outer_asgi_app: ASGIApp = RequestIdMiddleware(
    CORSMiddleware(
        fastapi_app,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )
)


class _MeetASGIApp:
    """对外统一 ASGI 入口，转发外层中间件链路并透传 FastAPI 实例属性以兼容测试依赖覆盖"""

    def __init__(self, wrapped: ASGIApp, inner: FastAPI) -> None:
        """绑定外层 ASGI 应用链与内部 FastAPI 实例"""
        self._wrapped = wrapped
        self._inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """按外层纯 ASGI 链路分发 HTTP 与 lifespan 请求"""
        await self._wrapped(scope, receive, send)

    def __getattr__(self, name: str) -> Any:
        """透传 FastAPI 实例属性（如 dependency_overrides、routes、state）"""
        return getattr(self._inner, name)


app = _MeetASGIApp(_outer_asgi_app, fastapi_app)
