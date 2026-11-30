from app.rag.markdown_parser import ParsedMarkdownSegment, parse_markdown_segments


def test_parse_markdown_empty_or_whitespace() -> None:
    """验证空文件或仅空白字符返回空列表"""
    assert parse_markdown_segments("") == []
    assert parse_markdown_segments("   \n\n\t  ") == []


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
