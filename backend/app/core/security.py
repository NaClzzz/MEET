from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.user import User

# 密码哈希器（Argon2）
password_hasher = PasswordHash.recommended()

# HTTP Bearer 令牌提取器
bearer_scheme = HTTPBearer(auto_error=False)

# 资料访问短效票据类型标识
MATERIAL_ACCESS_TOKEN_TYPE = "material_access"


def hash_password(plain_password: str) -> str:
    """对明文密码进行 Argon2 哈希"""
    return password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """校验明文密码与存储哈希是否匹配"""
    return password_hasher.verify(plain_password, hashed_password)


def create_access_token(subject: str, extra_claims: dict[str, Any] | None = None) -> str:
    """签发带过期时间的 JWT 访问令牌"""
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.jwt_expire_minutes)
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    """解析并校验 JWT 访问令牌，失败时抛出 401 异常"""
    try:
        return jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效或已过期的访问令牌",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """从 Bearer Token 解析当前已认证且处于启用状态的用户"""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少认证令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_access_token(credentials.credentials)
    if payload.get("typ") == MATERIAL_ACCESS_TOKEN_TYPE:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="资源访问票据不可用于业务接口认证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    username = payload.get("sub")
    if not isinstance(username, str) or not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="认证令牌载荷无效",
            headers={"WWW-Authenticate": "Bearer"},
        )

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在或已停用",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def create_material_access_token(
    user_id: int,
    material_id: int,
    expires_minutes: int | None = None,
) -> tuple[str, int]:
    """签发仅绑定用户与单份资料的短效访问票据，返回 (token, expires_in_seconds)"""
    minutes = expires_minutes if expires_minutes is not None else settings.material_token_expire_minutes
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=minutes)
    payload: dict[str, Any] = {
        "typ": MATERIAL_ACCESS_TOKEN_TYPE,
        "uid": user_id,
        "mid": material_id,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return token, max(0, int((expire - now).total_seconds()))


def verify_material_access_token(token: str, expected_material_id: int) -> int:
    """校验短效资料访问票据并返回归属用户 ID"""
    payload = decode_access_token(token)
    if payload.get("typ") != MATERIAL_ACCESS_TOKEN_TYPE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无效的资料访问票据类型",
        )
    mid = payload.get("mid")
    uid = payload.get("uid")
    if mid != expected_material_id or not isinstance(uid, int):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="资料访问票据作用域不匹配",
        )
    return uid
