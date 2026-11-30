from sqlalchemy import select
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
    """幂等写入预设演示账号，已存在则跳过"""
    existing = await session.scalars(
        select(User.username).where(User.username.in_([u["username"] for u in DEMO_USERS]))
    )
    existing_names = set(existing.all())

    created = False
    for item in DEMO_USERS:
        if item["username"] in existing_names:
            continue
        session.add(
            User(
                username=item["username"],
                display_name=item["display_name"],
                role=item["role"],
                password_hash=hash_password(item["password"]),
                is_active=True,
            )
        )
        created = True

    if created:
        await session.commit()
