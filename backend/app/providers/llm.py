from abc import ABC, abstractmethod
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.core.config import settings
from app.schemas.minutes import (
    MINUTES_JSON_SCHEMA,
    GeneratedActionItem,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    MinutesOverview,
)


class LLMError(RuntimeError):
    """LLM 调用或结构化输出解析失败异常"""


def _strip_json_code_fence(raw: str) -> str:
    """移除模型偶发包裹的 Markdown JSON 代码块围栏"""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return cleaned


class LLMProvider(ABC):
    """结构化纪要生成 LLM 抽象提供器"""

    @abstractmethod
    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """调用大模型生成符合结构化契约的会议纪要"""


class OpenAICompatibleLLMProvider(LLMProvider):
    """基于官方 OpenAI SDK 对接百炼或其他 OpenAI 兼容接口的 LLM 提供器"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "deepseek-v4.1-flash-1017",
        enable_thinking: bool | None = True,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._model = model.strip() or "deepseek-v4.1-flash-1017"
        self._enable_thinking = enable_thinking
        self._client = client

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """使用严格 json_schema 调用 Chat Completions 并解析为 Pydantic 模型"""
        if not self._api_key and self._client is None:
            raise LLMError("未配置 LLM_API_KEY 或 DASHSCOPE_API_KEY，无法调用大模型生成纪要")

        request_kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "meeting_minutes",
                    "strict": True,
                    "schema": MINUTES_JSON_SCHEMA,
                },
            },
        }
        if self._enable_thinking is not None:
            request_kwargs["extra_body"] = {"enable_thinking": self._enable_thinking}

        if self._client is not None:
            response = await self._client.chat.completions.create(**request_kwargs)
        else:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(180.0, connect=15.0),
                trust_env=False,
            ) as http_client:
                sdk_client = AsyncOpenAI(
                    api_key=self._api_key,
                    base_url=self._base_url,
                    http_client=http_client,
                )
                response = await sdk_client.chat.completions.create(**request_kwargs)

        if not response.choices:
            raise LLMError("模型未返回有效候选结果")
        content = response.choices[0].message.content
        if not content or not content.strip():
            raise LLMError("模型返回内容为空")

        try:
            return GeneratedMinutesPayload.model_validate_json(_strip_json_code_fence(content))
        except Exception as exc:
            raise LLMError(f"模型输出未能通过结构化校验: {exc}") from exc


class MockLLMProvider(LLMProvider):
    """离线测试与本地演示用确定性 Mock LLM 提供器"""

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """基于输入上下文生成结构完整的确定性模拟纪要"""
        _ = system_prompt
        title_line = "本次会议"
        for line in user_prompt.splitlines():
            if line.startswith("会议主题："):
                extracted = line.removeprefix("会议主题：").strip()
                if extracted:
                    title_line = extracted
                break

        snippet = user_prompt.strip().splitlines()[-1][:80] if user_prompt.strip() else ""
        return GeneratedMinutesPayload(
            overview=MinutesOverview(
                summary=f"围绕「{title_line}」完成了核心议题同步，并明确了后续交付与协同安排。",
                key_decisions=[
                    f"确认「{title_line}」优先交付 MVP 核心闭环。",
                    "明确纪要归档后同步沉淀待办表与向量知识库。",
                ],
            ),
            sections=[
                GeneratedMinutesSection(
                    title="议题同步与核心共识",
                    overview="对齐目标范围与验收标准，优先保障主链路稳定。",
                    detail=(
                        f"会议围绕「{title_line}」展开讨论，参考原始片段：{snippet or '已汇总关联资料'}。\n\n"
                        "- 优先保证核心链路可演示与可验证。\n"
                        "- 暂缓非核心扩展，留待下一阶段迭代。"
                    ),
                ),
                GeneratedMinutesSection(
                    title="执行计划与协同分工",
                    overview="明确接口联调与验收责任人及时间节点。",
                    detail=(
                        "- 完成后端结构化接口与自动化测试。\n"
                        "- 完成前端工作台交互联调与回归检查。"
                    ),
                ),
            ],
            action_items=[
                GeneratedActionItem(
                    title="完成接口联调与单元测试验证",
                    assignee="陈默",
                    due_date="2026-12-12",
                ),
                GeneratedActionItem(
                    title="确认纪要归档效果并推进下一阶段评审",
                    assignee="林川",
                    due_date=None,
                ),
            ],
        )


def get_llm_provider() -> LLMProvider:
    """FastAPI 依赖：根据配置返回生效的 LLM 提供器实例"""
    provider = settings.llm_provider.strip().lower()
    if provider == "mock":
        return MockLLMProvider()
    if provider == "openai_compatible":
        return OpenAICompatibleLLMProvider(
            api_key=settings.resolved_llm_api_key,
            base_url=settings.resolved_llm_base_url,
            model=settings.llm_model,
            enable_thinking=settings.llm_enable_thinking,
        )
    raise LLMError(f"不支持的 LLM_PROVIDER 配置: {settings.llm_provider}")
