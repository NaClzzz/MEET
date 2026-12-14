from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from app.agents.minutes_graph.state import MaterialSegmentContext
from app.schemas.minutes import MinutesOverview, MinutesSectionItem

# 切片粒度常量（平衡中文语义完整性与检索召回精度）
MINUTES_SECTION_MAX_CHARS = 800
MINUTES_SECTION_OVERLAP = 100
TRANSCRIPT_WINDOW_CHARS = 500
TRANSCRIPT_OVERLAP_SEGMENTS = 2
MARKDOWN_MAX_CHARS = 600
MARKDOWN_OVERLAP = 80


@dataclass(slots=True)
class ChunkDraft:
    """待向量化并写入 knowledge_chunks 表的语义切片草稿"""

    meeting_id: int
    material_id: int | None
    source_type: Literal["minutes", "transcript", "markdown"]
    chunk_index: int
    speaker: str | None
    start_ms: int | None
    end_ms: int | None
    heading: str | None
    content: str


def _format_ms(ms: int | None) -> str:
    """将毫秒时间戳格式化为 MM:SS"""
    if ms is None or ms < 0:
        return "00:00"
    total_seconds = ms // 1000
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _split_long_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """优先按段落切分超长文本，单段仍超限时按固定字符滑窗切分并保留重叠"""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    safe_overlap = max(0, min(overlap, max_chars // 2))
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            units.append(para)
        else:
            step = max(1, max_chars - safe_overlap)
            for start in range(0, len(para), step):
                part = para[start : start + max_chars].strip()
                if part:
                    units.append(part)
                if start + max_chars >= len(para):
                    break

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + 2 + len(unit) <= max_chars:
            current = f"{current}\n\n{unit}"
        else:
            chunks.append(current)
            tail = current[-safe_overlap:].strip() if safe_overlap > 0 else ""
            if tail and len(tail) + 1 + len(unit) <= max_chars:
                current = f"{tail}\n{unit}"
            else:
                current = unit
    if current:
        chunks.append(current)
    return chunks


def _aggregate_transcript_segments(
    meeting_id: int,
    meeting_title: str,
    material_id: int,
    filename: str,
    segments: list[MaterialSegmentContext],
    window_chars: int = TRANSCRIPT_WINDOW_CHARS,
    overlap_segments: int = TRANSCRIPT_OVERLAP_SEGMENTS,
) -> list[ChunkDraft]:
    """将句级逐字稿按字符窗口与重叠句数聚合为语义切片，保留首尾时间戳与说话人"""
    ordered = sorted(segments, key=lambda x: x["seq"])
    if not ordered:
        return []

    drafts: list[ChunkDraft] = []
    idx = 0
    total = len(ordered)
    while idx < total:
        end_idx = idx
        char_count = 0
        lines: list[str] = []
        speakers: list[str] = []

        while end_idx < total:
            seg = ordered[end_idx]
            speaker = (seg["speaker"] or "").strip() or "未知说话人"
            line = f"[{_format_ms(seg['start_ms'])}] {speaker}: {seg['text'].strip()}"
            if lines and char_count + 1 + len(line) > window_chars:
                break
            lines.append(line)
            char_count += (1 if char_count else 0) + len(line)
            if speaker not in speakers:
                speakers.append(speaker)
            end_idx += 1

        first_seg = ordered[idx]
        last_seg = ordered[end_idx - 1]
        speaker_label = "、".join(speakers)[:64] if speakers else None
        time_span = f"{_format_ms(first_seg['start_ms'])}-{_format_ms(last_seg['end_ms'])}"
        prefix = (
            f"[会议: {meeting_title} | 逐字稿: {filename} | {time_span}"
            f"{f' | 说话人: {speaker_label}' if speaker_label else ''}]"
        )
        drafts.append(
            ChunkDraft(
                meeting_id=meeting_id,
                material_id=material_id,
                source_type="transcript",
                chunk_index=0,
                speaker=speaker_label,
                start_ms=first_seg["start_ms"],
                end_ms=last_seg["end_ms"],
                heading=None,
                content=f"{prefix}\n" + "\n".join(lines),
            )
        )

        if end_idx >= total:
            break
        window_len = end_idx - idx
        backtrack = min(overlap_segments, max(0, window_len - 1))
        idx = max(idx + 1, end_idx - backtrack)

    return drafts


def build_meeting_knowledge_chunks(
    meeting_id: int,
    meeting_title: str,
    overview: MinutesOverview,
    sections: list[MinutesSectionItem],
    segments: list[MaterialSegmentContext],
) -> list[ChunkDraft]:
    """构建归档入库的 3 类语义知识切片（纪要总览块、分块详情块、原始资料切片；不含待办）"""
    drafts: list[ChunkDraft] = []

    # 1. 纪要总览块（summary + key_decisions + 各分块 title/overview 速览）
    overview_parts: list[str] = []
    if overview.summary.strip():
        overview_parts.append(f"主题摘要：{overview.summary.strip()}")
    if overview.key_decisions:
        decisions_text = "\n".join(
            f"- {d.text.strip()}" for d in overview.key_decisions if d.text.strip()
        )
        if decisions_text:
            overview_parts.append(f"核心结论：\n{decisions_text}")
    if sections:
        sec_lines = [
            f"- {sec.title.strip()}：{sec.overview.strip()}"
            if sec.overview.strip()
            else f"- {sec.title.strip()}"
            for sec in sections
            if sec.title.strip()
        ]
        if sec_lines:
            overview_parts.append("分块概述：\n" + "\n".join(sec_lines))

    if overview_parts:
        overview_body = "\n\n".join(overview_parts)
        for piece in _split_long_text(
            overview_body,
            max_chars=MINUTES_SECTION_MAX_CHARS,
            overlap=MINUTES_SECTION_OVERLAP,
        ):
            drafts.append(
                ChunkDraft(
                    meeting_id=meeting_id,
                    material_id=None,
                    source_type="minutes",
                    chunk_index=0,
                    speaker=None,
                    start_ms=None,
                    end_ms=None,
                    heading="纪要总览",
                    content=f"[会议: {meeting_title} | 纪要总览]\n{piece}",
                )
            )

    # 2. 分块纪要详情块（每个 section 独立成块，超长再滑窗切分）
    for sec in sections:
        title = sec.title.strip()
        detail = sec.detail.strip()
        if not title and not detail:
            continue
        body_lines = [title] if title else []
        if sec.overview.strip():
            body_lines.append(f"概述：{sec.overview.strip()}")
        if detail:
            body_lines.append(detail)
        sec_body = "\n".join(body_lines)
        for piece in _split_long_text(
            sec_body,
            max_chars=MINUTES_SECTION_MAX_CHARS,
            overlap=MINUTES_SECTION_OVERLAP,
        ):
            drafts.append(
                ChunkDraft(
                    meeting_id=meeting_id,
                    material_id=None,
                    source_type="minutes",
                    chunk_index=0,
                    speaker=None,
                    start_ms=None,
                    end_ms=None,
                    heading=title[:255] if title else None,
                    content=f"[会议: {meeting_title} | 纪要分块: {title or '正文'}]\n{piece}",
                )
            )

    # 3. 原始资料切片（仅来自传入的所选资料 segments）
    grouped: dict[tuple[int, str, Literal["transcript", "markdown"]], list[MaterialSegmentContext]] = (
        defaultdict(list)
    )
    for seg in segments:
        grouped[(seg["material_id"], seg["filename"], seg["source_type"])].append(seg)

    for (material_id, filename, source_type), items in grouped.items():
        if source_type == "transcript":
            drafts.extend(
                _aggregate_transcript_segments(
                    meeting_id=meeting_id,
                    meeting_title=meeting_title,
                    material_id=material_id,
                    filename=filename,
                    segments=items,
                )
            )
        else:
            for seg in sorted(items, key=lambda x: x["seq"]):
                heading = (seg["heading"] or "").strip() or None
                for piece in _split_long_text(
                    seg["text"],
                    max_chars=MARKDOWN_MAX_CHARS,
                    overlap=MARKDOWN_OVERLAP,
                ):
                    prefix = f"[会议: {meeting_title} | 资料: {filename} | {heading or '正文'}]"
                    drafts.append(
                        ChunkDraft(
                            meeting_id=meeting_id,
                            material_id=material_id,
                            source_type="markdown",
                            chunk_index=0,
                            speaker=None,
                            start_ms=None,
                            end_ms=None,
                            heading=heading[:255] if heading else None,
                            content=f"{prefix}\n{piece}",
                        )
                    )

    for idx, chunk in enumerate(drafts):
        chunk.chunk_index = idx
    return drafts
