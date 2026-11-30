from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """账号密码登录请求体"""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class DemoSwitchRequest(BaseModel):
    """演示账号快速切换请求体"""

    username: str = Field(min_length=1, max_length=64)


class DemoUserItem(BaseModel):
    """公开展示的演示账号信息"""

    model_config = ConfigDict(from_attributes=True)

    username: str
    display_name: str
    role: str


class UserPublic(BaseModel):
    """当前登录用户公开信息"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    """登录或切换成功返回的 JWT 令牌与用户信息"""

    access_token: str
    token_type: str = "bearer"
    user: UserPublic
