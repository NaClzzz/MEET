from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# 根工作区 .env 文件路径
ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """应用全局配置，从根目录 .env 与环境变量加载"""

    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "MEET Agent API"
    database_url: str = "postgresql+asyncpg://meet:meet_dev_password@127.0.0.1:5432/meet"
    redis_url: str = "redis://127.0.0.1:6379/0"
    jwt_secret_key: str = "meet-dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    storage_local_dir: str = str(Path(__file__).resolve().parents[2] / "storage")
    max_media_upload_bytes: int = 200 * 1024 * 1024
    max_markdown_upload_bytes: int = 10 * 1024 * 1024
    material_token_expire_minutes: int = 10
    asr_provider: str = "dashscope"
    dashscope_api_key: str = ""
    dashscope_asr_model: str = "fun-asr-flash-2026-06-15"
    dashscope_base_url: str = "https://dashscope.aliyuncs.com"
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    @field_validator("storage_local_dir", mode="after")
    @classmethod
    def resolve_storage_local_dir(cls, value: str) -> str:
        """将相对本地存储路径统一按仓库根目录解析为绝对路径"""
        path = Path(value)
        if not path.is_absolute():
            path = ROOT_ENV_PATH.parent / path
        return str(path.resolve())

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """将逗号分隔的 CORS_ORIGINS 字符串解析为列表"""
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    """获取缓存的应用配置单例"""
    return Settings()


settings = get_settings()
