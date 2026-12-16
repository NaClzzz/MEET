from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.user import User

# 内置演示账号清单（与原型保持一致）
DEMO_USERS: list[dict[str, str]] = [
    {
        "username": "linchuan",
        "display_name": "林川",
        "role": "产品",
        "password": "demo1234",
    },
    {
        "username": "chenmo",
        "display_name": "陈默",
        "role": "研发",
        "password": "demo1234",
    },
]


async def seed_demo_users(session: AsyncSession) -> None:
    """基于 PostgreSQL ON CONFLICT DO NOTHING 幂等写入预设演示账号"""
    rows = [
        {
            "username": item["username"],
            "display_name": item["display_name"],
            "role": item["role"],
            "password_hash": hash_password(item["password"]),
            "is_active": True,
        }
        for item in DEMO_USERS
    ]
    stmt = pg_insert(User).values(rows).on_conflict_do_nothing(index_elements=[User.username])
    await session.execute(stmt)
    await session.commit()
