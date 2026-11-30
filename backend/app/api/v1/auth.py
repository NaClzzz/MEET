from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import create_access_token, get_current_user, verify_password
from app.core.seed import DEMO_USERS
from app.models.user import User
from app.schemas.auth import (
    DemoSwitchRequest,
    DemoUserItem,
    LoginRequest,
    TokenResponse,
    UserPublic,
)

router = APIRouter(prefix="/auth", tags=["auth"])

# 允许快速切换的演示用户名集合
_DEMO_USERNAMES = {item["username"] for item in DEMO_USERS}


def _issue_token(user: User) -> TokenResponse:
    """为指定用户签发 JWT 并构造响应体"""
    token = create_access_token(
        subject=user.username,
        extra_claims={"display_name": user.display_name},
    )
    return TokenResponse(access_token=token, user=UserPublic.model_validate(user))


@router.get("/demo-users", response_model=list[DemoUserItem])
async def list_demo_users(db: AsyncSession = Depends(get_db)) -> list[DemoUserItem]:
    """获取可用的预设演示账号列表"""
    result = await db.scalars(
        select(User)
        .where(User.username.in_(_DEMO_USERNAMES), User.is_active.is_(True))
        .order_by(User.id.asc())
    )
    return [DemoUserItem.model_validate(user) for user in result.all()]


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    """校验用户名与密码并签发 JWT"""
    user = await db.scalar(select(User).where(User.username == payload.username))
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )
    return _issue_token(user)


@router.post("/demo-switch", response_model=TokenResponse)
async def demo_switch(
    payload: DemoSwitchRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """在内置演示账号之间快速切换并签发新 JWT"""
    if payload.username not in _DEMO_USERNAMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持切换内置演示账号",
        )
    user = await db.scalar(select(User).where(User.username == payload.username))
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="演示账号不可用",
        )
    return _issue_token(user)


@router.get("/me", response_model=UserPublic)
async def get_me(current_user: User = Depends(get_current_user)) -> UserPublic:
    """返回当前 JWT 对应的用户信息"""
    return UserPublic.model_validate(current_user)
