from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import async_session_factory, engine, get_db
from app.core.middleware import RequestBodySizeLimitMiddleware
from app.core.seed import seed_demo_users
from app.services.minutes_service import recover_interrupted_minutes
from app.services.transcription_service import recover_interrupted_tasks


@asynccontextmanager
async def lifespan(_: FastAPI):
    """应用生命周期管理：启动时初始化存储目录、演示账号与中断任务恢复，关闭时释放连接池"""
    Path(settings.storage_local_dir).mkdir(parents=True, exist_ok=True)
    async with async_session_factory() as session:
        await seed_demo_users(session)
        await recover_interrupted_tasks(session)
        await recover_interrupted_minutes(session)
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

# 先注册请求体上限中间件，再注册 CORSMiddleware（后注册者位于最外层，保证 413 也携带 CORS 头）
app.add_middleware(RequestBodySizeLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    """检查服务与 PostgreSQL 数据库连通性"""
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok"}


app.include_router(api_router, prefix="/api/v1")
