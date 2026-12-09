from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_chunk import KnowledgeChunk
from app.models.meeting import Meeting


@dataclass(slots=True)
class RetrievedChunk:
    """pgvector 语义检索命中的知识切片及相似度元信息"""

    chunk_id: int
    meeting_id: int
    meeting_title: str
    source_type: str
    heading: str | None
    speaker: str | None
    start_ms: int | None
    end_ms: int | None
    content: str
    score: float


async def retrieve_knowledge_chunks(
    db: AsyncSession,
    user_id: int,
    query_embedding: list[float],
    meeting_ids: list[int] | None = None,
    top_k: int = 6,
) -> list[RetrievedChunk]:
    """按用户隔离与可选会议范围在 pgvector knowledge_chunks 中执行余弦距离 Top-K 检索"""
    distance_expr = KnowledgeChunk.embedding.cosine_distance(query_embedding).label("distance")
    stmt = (
        select(
            KnowledgeChunk,
            Meeting.title.label("meeting_title"),
            distance_expr,
        )
        .join(Meeting, KnowledgeChunk.meeting_id == Meeting.id)
        .where(Meeting.created_by == user_id)
    )
    if meeting_ids:
        stmt = stmt.where(KnowledgeChunk.meeting_id.in_(meeting_ids))

    stmt = stmt.order_by(distance_expr.asc(), KnowledgeChunk.id.asc()).limit(max(1, top_k))
    result = await db.execute(stmt)

    items: list[RetrievedChunk] = []
    for chunk, meeting_title, distance in result.all():
        raw_distance = float(distance) if distance is not None else 1.0
        score = round(max(0.0, min(1.0, 1.0 - raw_distance)), 4)
        items.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                meeting_id=chunk.meeting_id,
                meeting_title=meeting_title,
                source_type=chunk.source_type,
                heading=chunk.heading,
                speaker=chunk.speaker,
                start_ms=chunk.start_ms,
                end_ms=chunk.end_ms,
                content=chunk.content,
                score=score,
            )
        )
    return items
