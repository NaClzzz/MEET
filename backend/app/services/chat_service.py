import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError, get_current_request_id, sanitize_upstream_error
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.meeting import Meeting
from app.models.meeting_minutes import MeetingMinutes
from app.providers.embedding import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.rag.retriever import RetrievedChunk, retrieve_knowledge_chunks
from app.schemas.chat import (
    ChatHistoryMessage,
    ChatMeetingScopeItem,
    ChatSourceItem,
    ChatStreamRequest,
)

logger = logging.getLogger(__name__)

# 服务端保留的最近多轮历史消息上限（6 轮共 12 条）
MAX_HISTORY_MESSAGES = 12

# 参考来源卡片展示的切片摘要最大字符数
MAX_SNIPPET_CHARS = 240

# 当前范围无可用知识切片时的固定兜底提示
EMPTY_KNOWLEDGE_REPLY = "当前知识范围下未检索到相关会议资料，请确认目标会议已归档后重试。"

# 切片来源类型中文映射
_SOURCE_TYPE_LABELS: dict[str, str] = {
    "minutes": "会议纪要",
    "transcript": "音视频逐字稿",
    "markdown": "Markdown 资料",
}


def format_sse_event(event: str, payload: dict[str, Any]) -> str:
    """将事件类型与 JSON 负载编码为标准 SSE 文本帧"""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _format_ms(ms: int | None) -> str:
    """将毫秒时间戳格式化为 MM:SS"""
    if ms is None or ms < 0:
        return "00:00"
    total_seconds = ms // 1000
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _build_clean_snippet(content: str, max_chars: int = MAX_SNIPPET_CHARS) -> str:
    """去除切片首行元数据前缀并截取定长摘要用于前端参考来源预览"""
    cleaned = content.strip()
    if cleaned.startswith("[会议:"):
        newline_idx = cleaned.find("\n")
        if newline_idx != -1:
            body = cleaned[newline_idx + 1 :].strip()
            if body:
                cleaned = body
    if len(cleaned) <= max_chars:
        return cleaned
    return f"{cleaned[:max_chars].rstrip()}…"


def build_source_items(chunks: list[RetrievedChunk]) -> list[ChatSourceItem]:
    """将检索命中的切片列表转换为 SSE sources 事件元数据"""
    return [
        ChatSourceItem(
            chunk_id=chunk.chunk_id,
            meeting_id=chunk.meeting_id,
            meeting_title=chunk.meeting_title,
            source_type=chunk.source_type,
            heading=chunk.heading,
            speaker=chunk.speaker,
            start_ms=chunk.start_ms,
            end_ms=chunk.end_ms,
            snippet=_build_clean_snippet(chunk.content),
            score=chunk.score,
        )
        for chunk in chunks
    ]


def build_rag_chat_messages(
    query: str,
    chunks: list[RetrievedChunk],
    history: list[ChatHistoryMessage],
) -> list[dict[str, str]]:
    """构造严格基于检索片段防幻觉的 RAG 对话消息列表（截断最近 12 条历史）"""
    context_blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        source_label = _SOURCE_TYPE_LABELS.get(chunk.source_type, chunk.source_type)
        meta_parts = [f"会议：{chunk.meeting_title}", f"来源：{source_label}"]
        if chunk.heading:
            meta_parts.append(f"小节：{chunk.heading}")
        if chunk.speaker:
            meta_parts.append(f"说话人：{chunk.speaker}")
        if chunk.start_ms is not None and chunk.end_ms is not None:
            meta_parts.append(f"时间：{_format_ms(chunk.start_ms)}-{_format_ms(chunk.end_ms)}")
        header = " | ".join(meta_parts)
        context_blocks.append(f"--- 片段 {idx}（{header}）---\n{chunk.content.strip()}")

    system_prompt = (
        "你是 MEET Agent 智能会议助手，负责根据已归档的会议资料准确、简洁地回答用户问题。\n"
        "请严格遵守以下规则：\n"
        "1. 仅依据下方提供的「参考会议资料片段」作答，严禁凭空编造未在片段中出现的人物、数字、结论或日期。\n"
        "2. 如果参考片段中没有与问题相关的信息，请明确告知「在当前所选会议资料中未找到相关信息」，不要强行猜测。\n"
        "3. 回答请使用清晰简洁的中文 Markdown 排版，涉及多场会议时明确区分会议主题。\n\n"
        "【参考会议资料片段】\n"
        + "\n\n".join(context_blocks)
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for item in history[-MAX_HISTORY_MESSAGES:]:
        messages.append({"role": item.role, "content": item.content})
    messages.append({"role": "user", "content": query})
    return messages


async def list_archived_chat_meetings(
    db: AsyncSession,
    user_id: int,
) -> list[ChatMeetingScopeItem]:
    """查询当前用户已归档且具备至少一条知识切片的会议范围列表"""
    order_time = func.coalesce(MeetingMinutes.archived_at, Meeting.updated_at)
    stmt = (
        select(
            Meeting.id,
            Meeting.title,
            Meeting.start_time,
            Meeting.end_time,
            Meeting.host,
            MeetingMinutes.archived_at,
            func.count(KnowledgeChunk.id).label("chunk_count"),
        )
        .join(MeetingMinutes, MeetingMinutes.meeting_id == Meeting.id)
        .join(KnowledgeChunk, KnowledgeChunk.meeting_id == Meeting.id)
        .where(
            Meeting.created_by == user_id,
            MeetingMinutes.status == "archived",
        )
        .group_by(
            Meeting.id,
            Meeting.title,
            Meeting.start_time,
            Meeting.end_time,
            Meeting.host,
            Meeting.updated_at,
            MeetingMinutes.archived_at,
        )
        .having(func.count(KnowledgeChunk.id) > 0)
        .order_by(order_time.desc(), Meeting.id.desc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        ChatMeetingScopeItem(
            id=row.id,
            title=row.title,
            start_time=row.start_time,
            end_time=row.end_time,
            host=row.host,
            chunk_count=int(row.chunk_count),
            archived_at=row.archived_at,
        )
        for row in rows
    ]


async def verify_meeting_scope_ownership(
    db: AsyncSession,
    user_id: int,
    meeting_ids: list[int] | None,
) -> None:
    """校验请求指定的 meeting_ids 均存在且归属当前用户，否则抛出 404"""
    if not meeting_ids:
        return
    stmt = select(Meeting.id).where(
        Meeting.id.in_(meeting_ids),
        Meeting.created_by == user_id,
    )
    owned_ids = set((await db.execute(stmt)).scalars().all())
    if len(owned_ids) != len(meeting_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="所选会议不存在或无权访问",
        )


async def _has_any_chunks_in_scope(
    db: AsyncSession,
    user_id: int,
    meeting_ids: list[int] | None,
) -> bool:
    """快速判断当前用户目标知识范围内是否存在至少一条知识切片"""
    stmt = (
        select(KnowledgeChunk.id)
        .join(Meeting, KnowledgeChunk.meeting_id == Meeting.id)
        .where(Meeting.created_by == user_id)
    )
    if meeting_ids:
        stmt = stmt.where(KnowledgeChunk.meeting_id.in_(meeting_ids))
    stmt = stmt.limit(1)
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def prepare_chat_context(
    db: AsyncSession,
    user_id: int,
    payload: ChatStreamRequest,
    embedding_provider: EmbeddingProvider,
) -> tuple[list[RetrievedChunk], list[ChatSourceItem]]:
    """流式输出前完成会议归属校验、空知识库短路判断、释放读事务后向量化与 pgvector Top-K 检索"""
    await verify_meeting_scope_ownership(db, user_id, payload.meeting_ids)

    has_chunks = await _has_any_chunks_in_scope(db, user_id, payload.meeting_ids)
    # 无论是否短路，均先结束只读事务并归还连接，避免等待外部 Embedding 期间占用连接池
    await db.rollback()
    if not has_chunks:
        return [], []

    try:
        vectors = await asyncio.wait_for(
            embedding_provider.embed_texts([payload.query]),
            timeout=settings.chat_embedding_timeout_seconds,
        )
    except TimeoutError as exc:
        logger.warning(
            "提问向量化超时 (user_id=%s, timeout=%.1fs)",
            user_id,
            settings.chat_embedding_timeout_seconds,
        )
        raise AppError(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            code="GATEWAY_TIMEOUT",
            message="提问向量化超时，请稍后重试",
        ) from exc
    except Exception as exc:
        logger.exception("提问向量化失败 (user_id=%s)", user_id)
        raise AppError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            code="BAD_GATEWAY",
            message=sanitize_upstream_error(
                exc,
                fallback="提问向量化失败，请稍后重试",
                timeout_message="提问向量化超时，请稍后重试",
            ),
        ) from exc

    if not vectors:
        return [], []

    chunks = await retrieve_knowledge_chunks(
        db=db,
        user_id=user_id,
        query_embedding=vectors[0],
        meeting_ids=payload.meeting_ids,
        top_k=settings.chat_rag_top_k,
    )
    # 检索完成后立即结束读事务归还连接
    await db.rollback()
    return chunks, build_source_items(chunks)


async def stream_rag_chat_events(
    query: str,
    history: list[ChatHistoryMessage],
    chunks: list[RetrievedChunk],
    sources: list[ChatSourceItem],
    llm_provider: LLMProvider,
    enable_thinking: bool | None = None,
    request_id: str | None = None,
) -> AsyncIterator[str]:
    """按 sources -> delta -> done / error 协议产出标准 SSE 事件流，error 与 done 严格互斥"""
    rid = request_id or get_current_request_id()
    try:
        yield format_sse_event(
            "sources",
            {"items": [item.model_dump(mode="json") for item in sources]},
        )

        if not chunks:
            yield format_sse_event("delta", {"content": EMPTY_KNOWLEDGE_REPLY})
            yield format_sse_event("done", {})
            return

        messages = build_rag_chat_messages(query=query, chunks=chunks, history=history)
        async for delta in llm_provider.stream_chat_completion(
            messages=messages,
            enable_thinking=enable_thinking,
        ):
            if delta:
                yield format_sse_event("delta", {"content": delta})
        yield format_sse_event("done", {})
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.exception("AI 对话流式生成失败 (request_id=%s)", rid)
        safe_message = sanitize_upstream_error(
            exc,
            fallback="大模型流式生成失败，请稍后重试",
            timeout_message="大模型响应超时，请稍后重试",
        )
        yield format_sse_event(
            "error",
            {
                "code": "LLM_STREAM_ERROR",
                "message": safe_message,
                "request_id": rid,
            },
        )
