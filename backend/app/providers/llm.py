import asyncio
import inspect
import logging
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.core.config import settings
from app.schemas.minutes import (
    MINUTES_JSON_SCHEMA,
    MINUTES_REVISION_PATCH_JSON_SCHEMA,
    SEMANTIC_CRITIC_JSON_SCHEMA,
    ActionItemPatchOp,
    GeneratedActionItem,
    GeneratedKeyDecision,
    GeneratedMinutesOverview,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    KeyDecisionPatchOp,
    MinutesRevisionPatchPayload,
    SectionPatchOp,
    SemanticReviewPayload,
)

logger = logging.getLogger(__name__)

# 提取 Prompt 中 [S{segment_id}] 标记的正则表达式
_SEGMENT_TAG_RE = re.compile(r"\[S(\d+)\b")
# 提取 Prompt 中既有条目稳定 ID（dec_*/sec_*/act_*）的正则表达式
_DECISION_ID_RE = re.compile(r"\b(dec_[A-Za-z0-9_]+)\b")
_SECTION_ID_RE = re.compile(r"\b(sec_[A-Za-z0-9_]+)\b")
_ACTION_ID_RE = re.compile(r"\b(act_[A-Za-z0-9_]+)\b")


@dataclass(slots=True)
class LLMCallUsage:
    """单次 LLM 调用的 Token 用量、缓存命中与耗时采样记录"""

    operation: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int
    latency_ms: int
    ttft_ms: int | None = None
    success: bool = True
    error: str | None = None


# 单次 LLM 调用用量采样回调类型
LLMUsageCallback = Callable[[LLMCallUsage], None]

# 当前异步上下文挂载的 LLM 用量采集回调（默认关闭，零业务侵入）
_LLM_USAGE_CALLBACK: ContextVar[LLMUsageCallback | None] = ContextVar(
    "llm_usage_callback",
    default=None,
)


@contextmanager
def capture_llm_usage(callback: LLMUsageCallback) -> Iterator[None]:
    """在当前异步上下文内挂载 LLM 用量与耗时采集回调，退出时自动恢复"""
    token = _LLM_USAGE_CALLBACK.set(callback)
    try:
        yield
    finally:
        _LLM_USAGE_CALLBACK.reset(token)


def _read_field(obj: Any, name: str, default: Any = None) -> Any:
    """兼容对象属性与字典键读取字段值"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _to_non_negative_int(value: Any) -> int:
    """将任意数值字段安全规整为非负整数"""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _extract_usage_metrics(usage: Any) -> tuple[int, int, int, int]:
    """从 OpenAI / 百炼兼容响应 usage 中提取 (prompt, completion, total, cached) 令牌数"""
    if usage is None:
        return 0, 0, 0, 0

    prompt_tokens = _to_non_negative_int(_read_field(usage, "prompt_tokens", 0))
    completion_tokens = _to_non_negative_int(_read_field(usage, "completion_tokens", 0))
    total_tokens = _to_non_negative_int(_read_field(usage, "total_tokens", 0))
    if total_tokens == 0 and (prompt_tokens or completion_tokens):
        total_tokens = prompt_tokens + completion_tokens

    prompt_details = _read_field(usage, "prompt_tokens_details", None)
    cached_tokens = _to_non_negative_int(_read_field(prompt_details, "cached_tokens", 0))
    if cached_tokens == 0:
        # 兼容部分 OpenAI 兼容端点直接在 usage 顶层返回 prompt_cache_hit_tokens
        cached_tokens = _to_non_negative_int(_read_field(usage, "prompt_cache_hit_tokens", 0))
    return prompt_tokens, completion_tokens, total_tokens, cached_tokens


def _emit_llm_usage(record: LLMCallUsage) -> None:
    """若当前上下文挂载了采集回调则派发采样记录，确保采集异常不影响主链路"""
    callback = _LLM_USAGE_CALLBACK.get()
    if callback is None:
        return
    try:
        callback(record)
    except Exception:
        logger.warning("LLM 用量采集回调执行异常 (operation=%s)", record.operation, exc_info=True)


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
    """结构化纪要生成、语义自检与流式对话 LLM 抽象提供器"""

    @abstractmethod
    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """调用大模型生成符合结构化契约的会议纪要"""

    @abstractmethod
    async def review_minutes_semantics(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> SemanticReviewPayload:
        """调用大模型基于会议原始资料对草稿纪要执行语义审阅"""

    @abstractmethod
    async def generate_minutes_revision_patch(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> MinutesRevisionPatchPayload:
        """调用大模型按稳定条目 ID 生成结构化纪要局部修订 Patch"""

    @abstractmethod
    def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """以流式方式调用大模型对话补全并逐片产出正文文本增量"""


class OpenAICompatibleLLMProvider(LLMProvider):
    """基于官方 OpenAI SDK 对接百炼或其他 OpenAI 兼容接口的 LLM 提供器"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "deepseek-v4.1-flash-1017",
        enable_thinking: bool | None = False,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._model = model.strip() or "deepseek-v4.1-flash-1017"
        self._enable_thinking = enable_thinking
        self._client = client

    async def _request_structured_json(
        self,
        *,
        operation: str,
        schema_name: str,
        json_schema: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        enable_thinking: bool | None,
    ) -> str:
        """通用 OpenAI Structured Outputs 调用辅助方法，返回去围栏后的 JSON 字符串"""
        if not self._api_key and self._client is None:
            raise LLMError("未配置 LLM_API_KEY 或 DASHSCOPE_API_KEY，无法调用大模型")

        request_kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }
        if enable_thinking is not None:
            request_kwargs["extra_body"] = {"enable_thinking": enable_thinking}

        track_usage = _LLM_USAGE_CALLBACK.get() is not None
        t0 = time.monotonic()
        try:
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
        except Exception as exc:
            if track_usage:
                _emit_llm_usage(
                    LLMCallUsage(
                        operation=operation,
                        model=self._model,
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        cached_tokens=0,
                        latency_ms=int((time.monotonic() - t0) * 1000),
                        success=False,
                        error=str(exc),
                    )
                )
            raise

        latency_ms = int((time.monotonic() - t0) * 1000)
        prompt_tokens, completion_tokens, total_tokens, cached_tokens = (
            _extract_usage_metrics(getattr(response, "usage", None))
            if track_usage
            else (0, 0, 0, 0)
        )

        if not response.choices:
            if track_usage:
                _emit_llm_usage(
                    LLMCallUsage(
                        operation=operation,
                        model=self._model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        cached_tokens=cached_tokens,
                        latency_ms=latency_ms,
                        success=False,
                        error="模型未返回有效候选结果",
                    )
                )
            raise LLMError("模型未返回有效候选结果")
        content = response.choices[0].message.content
        if not content or not content.strip():
            if track_usage:
                _emit_llm_usage(
                    LLMCallUsage(
                        operation=operation,
                        model=self._model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        cached_tokens=cached_tokens,
                        latency_ms=latency_ms,
                        success=False,
                        error="模型返回内容为空",
                    )
                )
            raise LLMError("模型返回内容为空")

        if track_usage:
            _emit_llm_usage(
                LLMCallUsage(
                    operation=operation,
                    model=self._model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    cached_tokens=cached_tokens,
                    latency_ms=latency_ms,
                    success=True,
                )
            )
        return _strip_json_code_fence(content)

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """使用严格 json_schema 调用 Chat Completions 并解析为纪要 Pydantic 模型"""
        raw_json = await self._request_structured_json(
            operation="generate_minutes",
            schema_name="meeting_minutes",
            json_schema=MINUTES_JSON_SCHEMA,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            enable_thinking=self._enable_thinking,
        )
        try:
            return GeneratedMinutesPayload.model_validate_json(raw_json)
        except Exception as exc:
            raise LLMError(f"模型输出未能通过结构化校验: {exc}") from exc

    async def review_minutes_semantics(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> SemanticReviewPayload:
        """显式关闭思考模式调用语义审阅并解析为结构化评审模型"""
        raw_json = await self._request_structured_json(
            operation="review_semantics",
            schema_name="minutes_semantic_review",
            json_schema=SEMANTIC_CRITIC_JSON_SCHEMA,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            enable_thinking=False,
        )
        try:
            return SemanticReviewPayload.model_validate_json(raw_json)
        except Exception as exc:
            raise LLMError(f"语义审阅输出未能通过结构化校验: {exc}") from exc

    async def generate_minutes_revision_patch(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> MinutesRevisionPatchPayload:
        """显式关闭思考模式调用局部修订 Patch 生成并解析为严格结构化模型"""
        raw_json = await self._request_structured_json(
            operation="revision_patch",
            schema_name="minutes_revision_patch",
            json_schema=MINUTES_REVISION_PATCH_JSON_SCHEMA,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            enable_thinking=False,
        )
        try:
            return MinutesRevisionPatchPayload.model_validate_json(raw_json)
        except Exception as exc:
            raise LLMError(f"局部修订 Patch 输出未能通过结构化校验: {exc}") from exc

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """使用 OpenAI 兼容 stream=True 接口逐片透出正文 delta.content"""
        if not self._api_key and self._client is None:
            raise LLMError("未配置 LLM_API_KEY 或 DASHSCOPE_API_KEY，无法调用大模型对话")

        track_usage = _LLM_USAGE_CALLBACK.get() is not None
        request_kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": True,
        }
        if track_usage:
            request_kwargs["stream_options"] = {"include_usage": True}
        if enable_thinking is not None:
            request_kwargs["extra_body"] = {"enable_thinking": enable_thinking}

        t0 = time.monotonic()
        ttft_ms: int | None = None
        last_usage: Any = None
        stream_success = False
        stream_error: str | None = None

        async def _consume_stream(sdk_client: AsyncOpenAI) -> AsyncIterator[str]:
            """消费底层异步流并确保退出或取消时安全关闭流资源"""
            nonlocal ttft_ms, last_usage, stream_success, stream_error
            try:
                stream = await sdk_client.chat.completions.create(**request_kwargs)
            except Exception as exc:
                stream_error = str(exc)
                raise

            try:
                async for chunk in stream:
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        last_usage = chunk_usage
                    choices = getattr(chunk, "choices", None)
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    piece = getattr(delta, "content", None) if delta is not None else None
                    if isinstance(piece, str) and piece:
                        if ttft_ms is None:
                            ttft_ms = int((time.monotonic() - t0) * 1000)
                        yield piece
                stream_success = True
            except Exception as exc:
                stream_error = str(exc)
                raise
            finally:
                close_fn = getattr(stream, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if inspect.isawaitable(res):
                        await res

        try:
            if self._client is not None:
                async for piece in _consume_stream(self._client):
                    yield piece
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
                    async for piece in _consume_stream(sdk_client):
                        yield piece
        finally:
            if track_usage:
                prompt_tokens, completion_tokens, total_tokens, cached_tokens = (
                    _extract_usage_metrics(last_usage)
                )
                _emit_llm_usage(
                    LLMCallUsage(
                        operation="chat_stream",
                        model=self._model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        cached_tokens=cached_tokens,
                        latency_ms=int((time.monotonic() - t0) * 1000),
                        ttft_ms=ttft_ms,
                        success=stream_success,
                        error=stream_error,
                    )
                )


class MockLLMProvider(LLMProvider):
    """离线测试与本地演示用确定性 Mock LLM 提供器"""

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """从输入上下文提取真实 [S{id}] 片段标识并生成结构完整的确定性模拟纪要"""
        _ = system_prompt
        title_line = "本次会议"
        for line in user_prompt.splitlines():
            if line.startswith("会议主题："):
                extracted = line.removeprefix("会议主题：").strip()
                if extracted:
                    title_line = extracted
                break

        seg_ids = list(dict.fromkeys(int(m) for m in _SEGMENT_TAG_RE.findall(user_prompt)))
        first_cite = seg_ids[:1]
        second_cite = seg_ids[1:2] or first_cite
        pair_cite = seg_ids[:2]

        snippet = user_prompt.strip().splitlines()[-1][:80] if user_prompt.strip() else ""
        return GeneratedMinutesPayload(
            overview=GeneratedMinutesOverview(
                summary=f"围绕「{title_line}」完成了核心议题同步，并明确了后续交付与协同安排。",
                key_decisions=[
                    GeneratedKeyDecision(
                        text=f"确认「{title_line}」优先交付核心闭环与原文溯源能力。",
                        citation_segment_ids=first_cite,
                    ),
                    GeneratedKeyDecision(
                        text="明确纪要归档后同步沉淀待办表与向量知识库。",
                        citation_segment_ids=second_cite,
                    ),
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
                    citation_segment_ids=pair_cite,
                ),
                GeneratedMinutesSection(
                    title="执行计划与协同分工",
                    overview="明确接口联调与验收责任人及时间节点。",
                    detail=(
                        "- 完成后端结构化接口与自动化测试。\n"
                        "- 完成前端工作台交互联调与回归检查。"
                    ),
                    citation_segment_ids=second_cite,
                ),
            ],
            action_items=[
                GeneratedActionItem(
                    title="完成接口联调与单元测试验证",
                    assignee="陈默",
                    due_date="2026-12-12",
                    citation_segment_ids=first_cite,
                ),
                GeneratedActionItem(
                    title="确认纪要归档效果并推进下一阶段评审",
                    assignee="林川",
                    due_date=None,
                    citation_segment_ids=second_cite,
                ),
            ],
        )

    async def review_minutes_semantics(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> SemanticReviewPayload:
        """离线测试与本地演示用确定性语义审阅结果（默认通过）"""
        _ = (system_prompt, user_prompt)
        return SemanticReviewPayload(passed=True, issues=[])

    async def generate_minutes_revision_patch(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> MinutesRevisionPatchPayload:
        """离线测试与本地演示用确定性局部修订 Patch 生成器（按上下文真实 ID 产出最小局部变更）"""
        _ = system_prompt
        seg_ids = list(dict.fromkeys(int(m) for m in _SEGMENT_TAG_RE.findall(user_prompt)))
        first_cite = seg_ids[:1]
        decision_ids = list(dict.fromkeys(_DECISION_ID_RE.findall(user_prompt)))
        section_ids = list(dict.fromkeys(_SECTION_ID_RE.findall(user_prompt)))
        action_ids = list(dict.fromkeys(_ACTION_ID_RE.findall(user_prompt)))

        instruction = ""
        lines = user_prompt.splitlines()
        for idx, line in enumerate(lines):
            if "用户修订指令" in line and idx + 1 < len(lines):
                instruction = lines[idx + 1].strip()
                break
        hint = instruction[:60] if instruction else "已按指令优化表述"

        decision_ops: list[KeyDecisionPatchOp] = []
        section_ops: list[SectionPatchOp] = []
        action_ops: list[ActionItemPatchOp] = []
        summary_update: str | None = None

        if "删除" in hint and len(action_ids) >= 2:
            action_ops.append(ActionItemPatchOp(op="delete", target_id=action_ids[-1]))
        elif "新增" in hint or "补充待办" in hint:
            action_ops.append(
                ActionItemPatchOp(
                    op="add",
                    target_id=None,
                    title=f"补充落实：{hint}",
                    assignee="林川",
                    due_date=None,
                    citation_segment_ids=first_cite,
                )
            )
        elif section_ids:
            section_ops.append(
                SectionPatchOp(
                    op="update",
                    target_id=section_ids[0],
                    title=None,
                    overview=f"已根据指令「{hint}」精炼该议题核心结论。",
                    detail=None,
                    citation_segment_ids=None,
                )
            )
        elif decision_ids:
            decision_ops.append(
                KeyDecisionPatchOp(
                    op="update",
                    target_id=decision_ids[0],
                    text=f"修订结论：{hint}",
                    citation_segment_ids=None,
                )
            )
        else:
            summary_update = f"已根据修订指令「{hint}」更新本次会议纪要总览。"

        return MinutesRevisionPatchPayload(
            change_summary=f"已按指令「{hint}」生成局部修订方案。",
            summary_update=summary_update,
            key_decisions_ops=decision_ops,
            sections_ops=section_ops,
            action_items_ops=action_ops,
        )

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """离线测试与演示用确定性分片流式对话输出"""
        _ = enable_thinking
        question = ""
        system_text = ""
        for msg in messages:
            role = msg.get("role")
            if role == "system" and not system_text:
                system_text = msg.get("content", "")
            elif role == "user":
                question = msg.get("content", "").strip()

        matched_meetings = list(
            dict.fromkeys(re.findall(r"\[会议:\s*([^|\]]+?)\s*(?:\||])", system_text))
        )
        meeting_hint = "、".join(matched_meetings[:3]) if matched_meetings else "已归档会议"
        chunks = [
            f"根据检索到的「{meeting_hint}」相关资料，关于「{question or '本次提问'}」的整理如下：\n\n",
            "- 已命中对应的归档纪要与原始资料切片，核心结论与执行安排均已同步。\n",
            "- 如需核对完整细节，可展开下方参考来源并跳转对应会议纪要查看。",
        ]
        for piece in chunks:
            await asyncio.sleep(0)
            yield piece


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
            enable_thinking=settings.minutes_llm_enable_thinking,
        )
    raise LLMError(f"不支持的 LLM_PROVIDER 配置: {settings.llm_provider}")
