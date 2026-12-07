import hashlib
import math
from abc import ABC, abstractmethod

import httpx
from openai import AsyncOpenAI

from app.core.config import settings


class EmbeddingError(RuntimeError):
    """文本向量化调用失败或维度异常"""


class EmbeddingProvider(ABC):
    """文本向量化抽象提供器"""

    @abstractmethod
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """将输入文本列表批量编码为等长浮点向量列表"""


class OpenAICompatibleEmbeddingProvider(EmbeddingProvider):
    """基于官方 OpenAI SDK 对接百炼或其他 OpenAI 兼容 /embeddings 的向量提供器"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "qwen3.7-text-embedding-flash",
        dimensions: int = 1024,
        batch_size: int = 16,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._model = model.strip() or "qwen3.7-text-embedding-flash"
        self._dimensions = max(1, dimensions)
        self._batch_size = max(1, batch_size)
        self._client = client

    async def _embed_with_client(
        self,
        sdk_client: AsyncOpenAI,
        texts: list[str],
    ) -> list[list[float]]:
        """使用指定 AsyncOpenAI 客户端按批大小分批请求向量并校验维度"""
        vectors: list[list[float]] = []
        for offset in range(0, len(texts), self._batch_size):
            batch = texts[offset : offset + self._batch_size]
            response = await sdk_client.embeddings.create(
                model=self._model,
                input=batch,
                dimensions=self._dimensions,
                encoding_format="float",
            )
            ordered = sorted(response.data, key=lambda item: item.index)
            if len(ordered) != len(batch):
                raise EmbeddingError(
                    f"向量返回条数不匹配：期望 {len(batch)}，实际 {len(ordered)}"
                )
            for item in ordered:
                vec = [float(v) for v in item.embedding]
                if len(vec) != self._dimensions:
                    raise EmbeddingError(
                        f"向量维度不匹配：期望 {self._dimensions}，实际 {len(vec)}"
                    )
                vectors.append(vec)
        return vectors

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """按配置批大小批量生成文本向量（空列表直接返回）"""
        if not texts:
            return []
        if not self._api_key and self._client is None:
            raise EmbeddingError("未配置 EMBEDDING_API_KEY 或 DASHSCOPE_API_KEY，无法调用向量化接口")

        if self._client is not None:
            return await self._embed_with_client(self._client, texts)

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=15.0),
            trust_env=False,
        ) as http_client:
            sdk_client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                http_client=http_client,
            )
            return await self._embed_with_client(sdk_client, texts)


class MockEmbeddingProvider(EmbeddingProvider):
    """离线测试用确定性归一化向量提供器（基于 SHA-256 哈希映射）"""

    def __init__(self, dimensions: int = 1024) -> None:
        self._dimensions = max(1, dimensions)

    def _hash_vector(self, text: str) -> list[float]:
        """将任意文本稳定映射为指定维度的单位向量"""
        raw: list[float] = []
        counter = 0
        seed = text.encode("utf-8")
        while len(raw) < self._dimensions:
            digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for idx in range(0, len(digest), 2):
                if len(raw) >= self._dimensions:
                    break
                val = int.from_bytes(digest[idx : idx + 2], "big")
                raw.append((val / 32767.5) - 1.0)
            counter += 1
        norm = math.sqrt(sum(v * v for v in raw)) or 1.0
        return [v / norm for v in raw]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """离线返回与输入等长的确定性单位向量列表"""
        return [self._hash_vector(text) for text in texts]


def get_embedding_provider() -> EmbeddingProvider:
    """FastAPI 依赖：根据配置返回生效的 Embedding 提供器实例"""
    provider = settings.embedding_provider.strip().lower()
    if provider == "mock":
        return MockEmbeddingProvider(dimensions=settings.embedding_dimensions)
    if provider == "openai_compatible":
        return OpenAICompatibleEmbeddingProvider(
            api_key=settings.resolved_embedding_api_key,
            base_url=settings.resolved_embedding_base_url,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            batch_size=settings.embedding_batch_size,
        )
    raise EmbeddingError(f"不支持的 EMBEDDING_PROVIDER 配置: {settings.embedding_provider}")
