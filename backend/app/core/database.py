from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    """所有 SQLAlchemy ORM 模型的声明式基类"""


# 异步数据库引擎
engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)

# 异步数据库会话工厂
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """提供请求级异步数据库会话的 FastAPI 依赖"""
    async with async_session_factory() as session:
        yield session
