import re
from dataclasses import dataclass

# 匹配 Markdown ATX 标题（# 到 ######）
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# 匹配围栏代码块起止标记（``` 或 ~~~）
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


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


def _split_paragraphs(content: str) -> list[ParsedMarkdownSegment]:
    """当全文无任何标题时，按空行切分段落（跳过围栏代码块内部空行）"""
    segments: list[ParsedMarkdownSegment] = []
    buffer: list[str] = []
    in_fence = False
    fence_char = ""

    for line in content.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
            elif marker[0] == fence_char:
                in_fence = False
                fence_char = ""

        if not in_fence and not line.strip():
            body = "\n".join(buffer).strip()
            if body:
                segments.append(ParsedMarkdownSegment(heading=None, text=body))
            buffer.clear()
        else:
            buffer.append(line)

    tail = "\n".join(buffer).strip()
    if tail:
        segments.append(ParsedMarkdownSegment(heading=None, text=tail))
    return segments


def parse_markdown_segments(content: str) -> list[ParsedMarkdownSegment]:
    """按 Markdown 标题层级切分原子片段；无标题时按空行分段，空文本返回空列表"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return []

    segments: list[ParsedMarkdownSegment] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    saw_heading = False
    in_fence = False
    fence_char = ""
    current_heading_title: str | None = None

    def flush_section() -> None:
        """提交当前缓冲章节正文，仅有标题无正文时保留标题文本"""
        body = "\n".join(buffer).strip()
        heading_path = _join_heading_stack(heading_stack)
        if body:
            segments.append(ParsedMarkdownSegment(heading=heading_path, text=body))
        elif current_heading_title:
            segments.append(ParsedMarkdownSegment(heading=heading_path, text=current_heading_title))
        buffer.clear()

    for line in normalized.split("\n"):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
            elif marker[0] == fence_char:
                in_fence = False
                fence_char = ""
            buffer.append(line)
            continue

        if not in_fence:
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
        return _split_paragraphs(normalized)

    flush_section()
    return segments
