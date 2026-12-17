from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# 根工作区 .env 文件路径
ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


def _normalize_dashscope_compatible_base_url(base_url: str) -> str:
    """将百炼基础地址归一化为 OpenAI 兼容端点（.../compatible-mode/v1）"""
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        return "https://dashscope.aliyuncs.com/compatible-mode/v1"
    if cleaned.endswith("/compatible-mode/v1"):
        return cleaned
    parts = urlsplit(cleaned)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}/compatible-mode/v1"
    return f"{cleaned}/compatible-mode/v1"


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
    max_request_body_bytes: int = 10 * 1024 * 1024
    max_upload_request_overhead_bytes: int = 1024 * 1024
    material_token_expire_minutes: int = 10
    asr_provider: str = "dashscope"
    dashscope_api_key: str = ""
    dashscope_asr_model: str = "fun-asr"
    dashscope_base_url: str = "https://dashscope.aliyuncs.com"
    llm_provider: str = "openai_compatible"
    llm_model: str = "deepseek-v4.1-flash-1017"
    llm_enable_thinking: bool | None = False
    minutes_llm_enable_thinking: bool | None = False
    minutes_checkpointer_backend: Literal["postgres", "memory"] = "postgres"
    llm_api_key: str = ""
    llm_base_url: str = ""
    chat_llm_enable_thinking: bool | None = False
    chat_rag_top_k: int = 6
    embedding_provider: str = "openai_compatible"
    embedding_model: str = "qwen3.7-text-embedding-flash"
    embedding_dimensions: int = 1024
    embedding_batch_size: int = 16
    archive_embedding_timeout_seconds: float = 90.0
    chat_embedding_timeout_seconds: float = 30.0
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    @field_validator(
        "llm_enable_thinking",
        "minutes_llm_enable_thinking",
        "chat_llm_enable_thinking",
        mode="before",
    )
    @classmethod
    def parse_llm_enable_thinking(cls, value: bool | str | None) -> bool | None:
        """将空字符串环境变量解析为 None，以支持省略思考模式参数"""
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return value  # type: ignore[return-value]

    @field_validator("minutes_checkpointer_backend", mode="before")
    @classmethod
    def validate_minutes_checkpointer_backend(cls, value: str) -> str:
        """规整并校验纪要局部修订 Checkpointer 后端类型（postgres 或 memory）"""
        cleaned = str(value).strip().lower()
        if cleaned not in {"postgres", "memory"}:
            raise ValueError("MINUTES_CHECKPOINTER_BACKEND 仅支持 postgres 或 memory")
        return cleaned

    @field_validator("chat_rag_top_k")
    @classmethod
    def validate_chat_rag_top_k(cls, value: int) -> int:
        """校验对话向量检索 Top-K 必须为正整数"""
        if value < 1:
            raise ValueError("CHAT_RAG_TOP_K 必须为大于等于 1 的正整数")
        return value

    @field_validator(
        "archive_embedding_timeout_seconds",
        "chat_embedding_timeout_seconds",
    )
    @classmethod
    def validate_embedding_timeouts(cls, value: float) -> float:
        """校验向量化超时上限必须为正数"""
        if value <= 0:
            raise ValueError("向量化超时配置必须大于 0")
        return value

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

    @property
    def resolved_llm_api_key(self) -> str:
        """解析生效的 LLM API Key（留空回退 DASHSCOPE_API_KEY）"""
        return self.llm_api_key.strip() or self.dashscope_api_key.strip()

    @property
    def resolved_llm_base_url(self) -> str:
        """解析生效的 LLM OpenAI 兼容端点（留空回退归一化后的 DASHSCOPE_BASE_URL）"""
        if self.llm_base_url.strip():
            return self.llm_base_url.strip().rstrip("/")
        return _normalize_dashscope_compatible_base_url(self.dashscope_base_url)

    @property
    def resolved_embedding_api_key(self) -> str:
        """解析生效的 Embedding API Key（留空依次回退 LLM 与 DASHSCOPE 配置）"""
        return self.embedding_api_key.strip() or self.resolved_llm_api_key

    @property
    def resolved_embedding_base_url(self) -> str:
        """解析生效的 Embedding OpenAI 兼容端点（留空依次回退 LLM 与 DASHSCOPE 配置）"""
        if self.embedding_base_url.strip():
            return self.embedding_base_url.strip().rstrip("/")
        return self.resolved_llm_base_url


@lru_cache
def get_settings() -> Settings:
    """获取缓存的应用配置单例"""
    return Settings()


settings = get_settings()
