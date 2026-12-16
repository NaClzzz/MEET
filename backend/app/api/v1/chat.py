from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.errors import get_current_request_id
from app.core.security import get_current_user
from app.models.user import User
from app.providers.embedding import EmbeddingProvider, get_embedding_provider
from app.providers.llm import LLMProvider, get_llm_provider
from app.schemas.chat import ChatMeetingScopeItem, ChatStreamRequest
from app.services.chat_service import (
    list_archived_chat_meetings,
    prepare_chat_context,
    stream_rag_chat_events,
)

# AI 助手 RAG 问答路由
router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("/meetings", response_model=list[ChatMeetingScopeItem])
async def get_chat_meetings(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChatMeetingScopeItem]:
    """获取当前用户已归档且具备知识切片的会议范围列表"""
    return await list_archived_chat_meetings(db=db, user_id=current_user.id)


@router.post("/stream")
async def stream_chat(
    payload: ChatStreamRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    embedding_provider: EmbeddingProvider = Depends(get_embedding_provider),
    llm_provider: LLMProvider = Depends(get_llm_provider),
) -> StreamingResponse:
    """基于 pgvector 语义检索并以 FastAPI SSE 流式输出 AI 回答与轻量参考来源"""
    request_id = get_current_request_id(request)
    chunks, sources = await prepare_chat_context(
        db=db,
        user_id=current_user.id,
        payload=payload,
        embedding_provider=embedding_provider,
    )
    # 在开启长生命周期 SSE 流之前主动归还数据库连接，避免占用连接池
    await db.close()

    return StreamingResponse(
        stream_rag_chat_events(
            query=payload.query,
            history=payload.history,
            chunks=chunks,
            sources=sources,
            llm_provider=llm_provider,
            enable_thinking=settings.chat_llm_enable_thinking,
            request_id=request_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
