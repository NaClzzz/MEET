import pytest

from app.rag.markdown_parser import (
    DEFAULT_MAX_SEGMENT_CHARS,
    ParsedMarkdownSegment,
    parse_markdown_segments,
)


def test_parse_markdown_empty_or_whitespace() -> None:
    """验证空文件或仅空白字符返回空列表"""
    assert parse_markdown_segments("") == []
    assert parse_markdown_segments("   \n\n\t  ") == []


def test_parse_markdown_invalid_max_chars_raises() -> None:
    """验证非正数 max_chars 立即抛出 ValueError"""
    with pytest.raises(ValueError):
        parse_markdown_segments("有效内容", max_chars=0)
    with pytest.raises(ValueError):
        parse_markdown_segments("有效内容", max_chars=-10)


def test_parse_markdown_heading_hierarchy_and_code_fence() -> None:
    """验证多级标题路径维护与围栏代码块内 # 豁免"""
    md = (
        "前置说明段落\n\n"
        "# 一级标题\n"
        "第一段内容\n\n"
        "## 二级子标题\n"
        "```python\n"
        "# 这是代码注释，不应作为标题\n"
        "print('hello')\n"
        "```\n\n"
        "### 三级标题\n"
        "详细要点\n"
        "## 另一个二级标题\n"
        "收尾结论\n"
    )
    segments = parse_markdown_segments(md)
    assert [s.heading for s in segments] == [
        None,
        "一级标题",
        "一级标题 > 二级子标题",
        "一级标题 > 二级子标题 > 三级标题",
        "一级标题 > 另一个二级标题",
    ]
    assert segments[0] == ParsedMarkdownSegment(heading=None, text="前置说明段落")
    assert "# 这是代码注释，不应作为标题" in segments[2].text
    assert segments[3].text == "详细要点"
    assert segments[4].text == "收尾结论"


def test_parse_markdown_without_headings_splits_by_blank_lines() -> None:
    """验证无标题文档按空行切分段落且保留代码块"""
    md = "第一段文字。\n第二行同一段。\n\n```bash\necho 1\n\necho 2\n```\n\n最后一段。"
    segments = parse_markdown_segments(md)
    assert len(segments) == 3
    assert all(s.heading is None for s in segments)
    assert "echo 1\n\necho 2" in segments[1].text
    assert segments[2].text == "最后一段。"


def test_parse_markdown_long_headed_section_splits_and_packs_by_limit() -> None:
    """验证有标题的超长章节按空行拆分并贪心合并，保留同标题路径且不超上限"""
    para1 = "第一段核心方案讨论。" * 5  # 50 chars
    para2 = "第二段补充细节说明。" * 5  # 50 chars
    para3 = "第三段风险评估结论。" * 5  # 50 chars
    md = f"# 架构设计\n## 数据库\n{para1}\n\n{para2}\n\n{para3}\n"

    segments = parse_markdown_segments(md, max_chars=110)
    assert len(segments) == 3
    assert segments[0] == ParsedMarkdownSegment(heading="架构设计", text="架构设计")
    db_segments = segments[1:]
    assert all(s.heading == "架构设计 > 数据库" for s in db_segments)
    assert all(len(s.text) <= 110 for s in db_segments)
    assert db_segments[0].text == f"{para1}\n\n{para2}"
    assert db_segments[1].text == para3


def test_parse_markdown_without_headings_or_blank_lines_splits_by_sentences() -> None:
    """验证无标题且无空行的长纯文本按句末标点与字数上限无重叠切分"""
    sentences = [f"第{i}句讨论了核心交付节点与验收标准。" for i in range(1, 15)]
    md = "".join(sentences)

    segments = parse_markdown_segments(md, max_chars=60)
    assert len(segments) > 1
    assert all(s.heading is None for s in segments)
    assert all(0 < len(s.text) <= 60 for s in segments)
    # 零重叠无损还原全文
    assert "".join(s.text for s in segments) == md


def test_parse_markdown_unpunctuated_long_string_hard_splits() -> None:
    """验证无标点、无空白的超长连续字符串触发最后一级硬字数切分"""
    raw = "A" * (DEFAULT_MAX_SEGMENT_CHARS * 2 + 123)
    segments = parse_markdown_segments(raw)

    assert len(segments) == 3
    assert [len(s.text) for s in segments] == [
        DEFAULT_MAX_SEGMENT_CHARS,
        DEFAULT_MAX_SEGMENT_CHARS,
        123,
    ]
    assert "".join(s.text for s in segments) == raw


def test_parse_markdown_preamble_long_code_fence_and_long_heading_only() -> None:
    """验证前置长段落、超长代码块与超长空章节标题均满足字数上限兜底"""
    preamble = "前置背景介绍内容。" * 12  # 108 chars
    code_lines = [f"print('line_{i:02d}_value')" for i in range(10)]
    long_title = "超长标题" * 30  # 120 chars
    md = (
        f"{preamble}\n\n"
        "# 代码章节\n"
        "```python\n"
        + "\n".join(code_lines)
        + "\n```\n\n"
        f"# {long_title}\n"
    )

    segments = parse_markdown_segments(md, max_chars=80)
    assert all(0 < len(s.text) <= 80 for s in segments)
    # 前置段落被拆分且 heading 为 None
    preamble_segs = [s for s in segments if s.heading is None]
    assert len(preamble_segs) == 2
    assert "".join(s.text for s in preamble_segs) == preamble
    # 代码章节按行拆分且全部保留 heading
    code_segs = [s for s in segments if s.heading == "代码章节"]
    assert len(code_segs) >= 2
    assert "print('line_00_value')" in code_segs[0].text
    assert "print('line_09_value')" in code_segs[-1].text
    # 仅标题无正文且标题超长时同样受上限约束
    title_only_segs = [s for s in segments if s.heading == long_title[:255]]
    assert len(title_only_segs) == 2
    assert "".join(s.text for s in title_only_segs) == long_title
