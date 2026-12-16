import re
from dataclasses import dataclass

# 单个 Markdown 原子片段的默认最大字符数（与 RAG Markdown 切片粒度对齐）
DEFAULT_MAX_SEGMENT_CHARS = 600

# 匹配 Markdown ATX 标题（# 到 ######）
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# 匹配围栏代码块起止标记（``` 或 ~~~）
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_FENCE_CLOSE_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
# 匹配句末标点（保留紧随其后的右引号/右括号）
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])(?:[”’\"')）\]】]*\s*)")
# 匹配次级子句标点或空白分隔符
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，、：,:])\s*|\s+")


@dataclass(frozen=True)
class ParsedMarkdownSegment:
    """解析后的单个 Markdown 章节/段落片段"""

    heading: str | None
    text: str


def _join_heading_stack(stack: list[tuple[int, str]]) -> str | None:
    """将标题层级栈拼接为不超过 255 字符的标题路径"""
    if not stack:
        return None
    joined = " > ".join(title for _, title in stack)
    return joined[:255]


def _update_fence_state(
    line: str,
    in_fence: bool,
    fence_char: str,
    fence_len: int,
) -> tuple[bool, str, int]:
    """根据当前行更新围栏代码块开关状态"""
    if not in_fence:
        open_match = _FENCE_OPEN_RE.match(line)
        if open_match:
            marker = open_match.group(1)
            return True, marker[0], len(marker)
        return False, "", 0

    close_match = _FENCE_CLOSE_RE.match(line)
    if close_match:
        marker = close_match.group(1)
        if marker[0] == fence_char and len(marker) >= fence_len:
            return False, "", 0
    return True, fence_char, fence_len


def _split_into_paragraph_blocks(content: str) -> list[str]:
    """按空行将正文切分为独立段落块（跳过围栏代码块内部空行）"""
    blocks: list[str] = []
    buffer: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in content.split("\n"):
        was_in_fence = in_fence
        in_fence, fence_char, fence_len = _update_fence_state(
            line,
            in_fence,
            fence_char,
            fence_len,
        )

        if not was_in_fence and not in_fence and not line.strip():
            body = "\n".join(buffer).strip()
            if body:
                blocks.append(body)
            buffer.clear()
        else:
            buffer.append(line)

    tail = "\n".join(buffer).strip()
    if tail:
        blocks.append(tail)
    return blocks


def _hard_split_text(text: str, max_chars: int) -> list[str]:
    """按固定字符上限执行最后一级无重叠硬切分"""
    pieces: list[str] = []
    for start in range(0, len(text), max_chars):
        part = text[start : start + max_chars].strip()
        if part:
            pieces.append(part)
    return pieces


def _split_by_pattern(text: str, pattern: re.Pattern[str]) -> list[str]:
    """按正则边界拆分文本并保留分隔标点，过滤纯空白片段"""
    parts: list[str] = []
    last_idx = 0
    for match in pattern.finditer(text):
        end_idx = match.end()
        if end_idx > last_idx:
            piece = text[last_idx:end_idx]
            if piece.strip():
                parts.append(piece)
            last_idx = end_idx
    if last_idx < len(text):
        tail = text[last_idx:]
        if tail.strip():
            parts.append(tail)
    return parts


def _pack_pieces(pieces: list[str], max_chars: int, *, separator: str) -> list[str]:
    """将相邻短片段按指定分隔符贪心打包，确保每个结果均不超过字数上限"""
    packed: list[str] = []
    current = ""
    for raw_piece in pieces:
        piece = raw_piece.strip()
        if not piece:
            continue
        if not current:
            current = piece
        elif len(current) + len(separator) + len(piece) <= max_chars:
            current = f"{current}{separator}{piece}"
        else:
            packed.append(current)
            current = piece
    if current:
        packed.append(current)
    return packed


def _split_long_line(line: str, max_chars: int) -> list[str]:
    """将超长单行按句末标点 -> 次级标点/空白 -> 硬字数上限逐级切分并贪心合并"""
    cleaned = line.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    # 先按句末标点拆分
    sentence_units = _split_by_pattern(cleaned, _SENTENCE_SPLIT_RE) or [cleaned]
    refined_units: list[str] = []
    for unit in sentence_units:
        if len(unit.strip()) <= max_chars:
            refined_units.append(unit)
            continue
        # 单句仍超限时按子句标点或空白拆分
        clause_units = _split_by_pattern(unit, _CLAUSE_SPLIT_RE) or [unit]
        for clause in clause_units:
            if len(clause.strip()) <= max_chars:
                refined_units.append(clause)
            else:
                refined_units.extend(_hard_split_text(clause.strip(), max_chars))

    # 无损拼接相邻短句/短子句，超限时起新块
    chunks: list[str] = []
    current = ""
    for unit in refined_units:
        if not current:
            current = unit.lstrip()
            continue
        candidate = f"{current}{unit}"
        if len(candidate.rstrip()) <= max_chars:
            current = candidate
        else:
            finalized = current.strip()
            if finalized:
                chunks.append(finalized)
            current = unit.lstrip()

    tail = current.strip()
    if tail:
        chunks.append(tail)
    return chunks


def _split_block_by_limit(block: str, max_chars: int) -> list[str]:
    """将单个超长段落块按单换行 -> 句末标点 -> 次级标点/空白 -> 硬字数逐级兜底切分"""
    cleaned = block.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    line_units: list[str] = []
    for raw_line in cleaned.split("\n"):
        stripped_line = raw_line.strip()
        if not stripped_line:
            continue
        if len(raw_line) <= max_chars:
            line_units.append(raw_line)
        else:
            line_units.extend(_split_long_line(raw_line, max_chars))

    packed: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    for unit in line_units:
        added_len = len(unit) if not current_lines else len(unit) + 1
        if current_lines and current_len + added_len > max_chars:
            chunk = "\n".join(current_lines).strip()
            if chunk:
                packed.append(chunk)
            current_lines = [unit]
            current_len = len(unit)
        else:
            current_lines.append(unit)
            current_len += added_len

    if current_lines:
        chunk = "\n".join(current_lines).strip()
        if chunk:
            packed.append(chunk)
    return packed


def _split_section_body(body: str, max_chars: int) -> list[str]:
    """拆分超长章节正文：先按空行分段并兜底切分超长块，再把相邻短块贪心打包到上限内"""
    cleaned = body.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    blocks = _split_into_paragraph_blocks(cleaned)
    normalized_pieces: list[str] = []
    for block in blocks:
        normalized_pieces.extend(_split_block_by_limit(block, max_chars))
    return _pack_pieces(normalized_pieces, max_chars, separator="\n\n")


def _split_paragraphs(content: str, max_chars: int) -> list[ParsedMarkdownSegment]:
    """当全文无任何标题时，按空行切分段落（跳过代码块空行），并对超长段落执行字数上限兜底"""
    segments: list[ParsedMarkdownSegment] = []
    for block in _split_into_paragraph_blocks(content):
        for piece in _split_block_by_limit(block, max_chars):
            segments.append(ParsedMarkdownSegment(heading=None, text=piece))
    return segments


def parse_markdown_segments(
    content: str,
    *,
    max_chars: int = DEFAULT_MAX_SEGMENT_CHARS,
) -> list[ParsedMarkdownSegment]:
    """按 Markdown 标题层级切分原子片段；无标题时按空行分段，所有情况均按字数上限无重叠兜底切分"""
    if max_chars <= 0:
        raise ValueError("max_chars 必须大于 0")

    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return []

    segments: list[ParsedMarkdownSegment] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    saw_heading = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    current_heading_title: str | None = None

    def flush_section() -> None:
        """提交当前缓冲章节正文（超长按字数上限逐级切分），仅有标题无正文时保留标题文本"""
        body = "\n".join(buffer).strip()
        heading_path = _join_heading_stack(heading_stack)
        if body:
            for piece in _split_section_body(body, max_chars):
                segments.append(ParsedMarkdownSegment(heading=heading_path, text=piece))
        elif current_heading_title:
            for piece in _split_block_by_limit(current_heading_title, max_chars):
                segments.append(ParsedMarkdownSegment(heading=heading_path, text=piece))
        buffer.clear()

    for line in normalized.split("\n"):
        was_in_fence = in_fence
        in_fence, fence_char, fence_len = _update_fence_state(
            line,
            in_fence,
            fence_char,
            fence_len,
        )
        if was_in_fence or in_fence:
            buffer.append(line)
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            if saw_heading or any(item.strip() for item in buffer):
                flush_section()
            else:
                buffer.clear()

            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            current_heading_title = title
            saw_heading = True
            continue

        buffer.append(line)

    if not saw_heading:
        return _split_paragraphs(normalized, max_chars)

    flush_section()
    return segments
