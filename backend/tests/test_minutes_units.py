import json
import math
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.agents.minutes_graph import (
    MaterialSegmentContext,
    MeetingMeta,
    build_minutes_user_prompt,
    invoke_minutes_graph,
)
from app.providers.embedding import (
    EmbeddingError,
    MockEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
)
from app.providers.llm import LLMError, MockLLMProvider, OpenAICompatibleLLMProvider
from app.rag.chunker import build_meeting_knowledge_chunks
from app.schemas.minutes import (
    GeneratedActionItem,
    GeneratedKeyDecision,
    GeneratedMinutesOverview,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    MinutesKeyDecisionItem,
    MinutesOverview,
    MinutesSectionItem,
    MinutesUpdateRequest,
    attach_stable_ids,
)


def test_minutes_update_schema_validation_and_normalization() -> None:
    """验证草稿编辑校验规则：空白结论自动剔除、空数组允许、缺 id 自动补齐与必填项阻断"""
    valid = MinutesUpdateRequest.model_validate(
        {
            "overview": {
                "summary": "  会议明确了发布节奏  ",
                "key_decisions": ["  结论一 ", "", "   ", "结论二"],
            },
            "sections": [
                {"title": " 议题一 ", "overview": "", "detail": " 详细内容 "},
                {"id": "sec_keep", "title": "议题二", "overview": "速览", "detail": "详情"},
            ],
            "action_items": [
                {"title": " 完成联调 ", "assignee": "  ", "due_date": " 2026-12-10 "},
                {"id": "act_keep", "title": "同步评审", "assignee": "林川", "due_date": None},
            ],
        }
    )
    assert valid.overview.summary == "会议明确了发布节奏"
    assert [d.text for d in valid.overview.key_decisions] == ["结论一", "结论二"]
    assert all(d.id.startswith("dec_") for d in valid.overview.key_decisions)
    assert valid.sections[0].id and valid.sections[0].id.startswith("sec_")
    assert valid.sections[1].id == "sec_keep"
    assert valid.action_items[0].id and valid.action_items[0].id.startswith("act_")
    assert valid.action_items[0].assignee is None
    assert valid.action_items[0].due_date == "2026-12-10"
    assert valid.action_items[1].id == "act_keep"

    # 允许结论、分块、待办整体为空数组
    empty_lists = MinutesUpdateRequest.model_validate(
        {"overview": {"summary": "简短同步", "key_decisions": []}, "sections": [], "action_items": []}
    )
    assert empty_lists.sections == []
    assert empty_lists.action_items == []

    # 空 summary、空分块标题/详情、空待办标题均被拒绝
    with pytest.raises(ValidationError):
        MinutesUpdateRequest.model_validate({"overview": {"summary": "   "}})
    with pytest.raises(ValidationError):
        MinutesUpdateRequest.model_validate(
            {
                "overview": {"summary": "ok"},
                "sections": [{"title": "  ", "overview": "", "detail": "有详情"}],
            }
        )
    with pytest.raises(ValidationError):
        MinutesUpdateRequest.model_validate(
            {
                "overview": {"summary": "ok"},
                "sections": [{"title": "有标题", "overview": "", "detail": "   "}],
            }
        )
    with pytest.raises(ValidationError):
        MinutesUpdateRequest.model_validate(
            {
                "overview": {"summary": "ok"},
                "action_items": [{"title": "   "}],
            }
        )


def test_attach_stable_ids_populates_prefixes() -> None:
    """验证 attach_stable_ids 为结论、分块与待办生成稳定短标识并清洗空白项"""
    generated = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary=" 摘要 ",
            key_decisions=[
                GeneratedKeyDecision(text=" 结论A ", citation_segment_ids=[]),
                GeneratedKeyDecision(text="   ", citation_segment_ids=[]),
            ],
        ),
        sections=[
            GeneratedMinutesSection(
                title="议题A", overview="速览A", detail="详情A", citation_segment_ids=[]
            ),
        ],
        action_items=[
            GeneratedActionItem(
                title="任务A", assignee=" 陈默 ", due_date="  ", citation_segment_ids=[]
            ),
        ],
    )
    overview, sections, items, invalid_count = attach_stable_ids(generated)
    assert overview.summary == "摘要"
    assert [d.text for d in overview.key_decisions] == ["结论A"]
    assert overview.key_decisions[0].id.startswith("dec_")
    assert len(sections) == 1 and sections[0].id.startswith("sec_")
    assert len(items) == 1 and items[0].id.startswith("act_")
    assert items[0].assignee == "陈默"
    assert items[0].due_date is None
    assert invalid_count == 0


async def test_openai_compatible_llm_provider_passes_strict_schema_and_thinking() -> None:
    """验证 OpenAICompatibleLLMProvider 透传严格 json_schema 与 enable_thinking 并解析围栏 JSON"""
    captured: list[dict[str, Any]] = []

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            payload = {
                "overview": {
                    "summary": "总结内容",
                    "key_decisions": [{"text": "决策1", "citation_segment_ids": [1]}],
                },
                "sections": [
                    {
                        "title": "议题1",
                        "overview": "概述1",
                        "detail": "详情1",
                        "citation_segment_ids": [1],
                    }
                ],
                "action_items": [
                    {
                        "title": "待办1",
                        "assignee": "林川",
                        "due_date": None,
                        "citation_segment_ids": [1],
                    }
                ],
            }
            content = f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```"
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/compatible-mode/v1",
        model="deepseek-v4.1-flash-1017",
        enable_thinking=True,
        client=fake_client,  # type: ignore[arg-type]
    )

    result = await provider.generate_structured_minutes("sys", "user")
    assert result.overview.summary == "总结内容"
    assert len(captured) == 1
    assert captured[0]["model"] == "deepseek-v4.1-flash-1017"
    assert captured[0]["extra_body"] == {"enable_thinking": True}
    assert captured[0]["response_format"]["type"] == "json_schema"
    assert captured[0]["response_format"]["json_schema"]["strict"] is True

    # 未配置 API Key 且无注入客户端时报错
    missing_key_provider = OpenAICompatibleLLMProvider(api_key="", base_url="https://example.com")
    with pytest.raises(LLMError):
        await missing_key_provider.generate_structured_minutes("sys", "user")


async def test_openai_compatible_embedding_provider_batches_and_mock_embedding() -> None:
    """验证 EmbeddingProvider 按批大小分批请求、按 index 排序，及 MockEmbeddingProvider 输出单位向量"""
    batches: list[list[str]] = []

    class _FakeEmbeddings:
        async def create(self, **kwargs: Any) -> Any:
            inp = list(kwargs["input"])
            batches.append(inp)
            dim = int(kwargs["dimensions"])
            # 故意倒序返回以验证按 index 稳定重排
            data = [
                SimpleNamespace(index=i, embedding=[float(i + 1)] * dim)
                for i in reversed(range(len(inp)))
            ]
            return SimpleNamespace(data=data)

    fake_client = SimpleNamespace(embeddings=_FakeEmbeddings())
    provider = OpenAICompatibleEmbeddingProvider(
        api_key="test-key",
        base_url="https://example.com/compatible-mode/v1",
        model="qwen3.7-text-embedding-flash",
        dimensions=8,
        batch_size=2,
        client=fake_client,  # type: ignore[arg-type]
    )

    assert await provider.embed_texts([]) == []
    vectors = await provider.embed_texts(["a", "b", "c", "d", "e"])
    assert batches == [["a", "b"], ["c", "d"], ["e"]]
    assert len(vectors) == 5
    assert vectors[0] == [1.0] * 8
    assert vectors[1] == [2.0] * 8

    # 空密钥报错
    no_key = OpenAICompatibleEmbeddingProvider(api_key="", base_url="https://example.com")
    with pytest.raises(EmbeddingError):
        await no_key.embed_texts(["hello"])

    # MockEmbeddingProvider 输出确定性 1024 维单位向量
    mock_emb = MockEmbeddingProvider(dimensions=1024)
    v1, v2 = await mock_emb.embed_texts(["同一段文本", "同一段文本"])
    assert len(v1) == 1024
    assert v1 == v2
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-6)


async def test_minutes_graph_prompt_and_execution() -> None:
    """验证单节点 LangGraph 组装会议上下文、执行生成并补齐稳定条目 ID"""
    meta: MeetingMeta = {
        "title": "Q4 架构评审",
        "start_time": "2026-12-06T10:00:00+08:00",
        "end_time": "2026-12-06T11:00:00+08:00",
        "host": "林川",
        "participants": "林川, 陈默",
        "agenda": "讨论纪要生成与归档方案",
    }
    segments: list[MaterialSegmentContext] = [
        {
            "segment_id": 101,
            "material_id": 1,
            "filename": "rec.mp3",
            "source_type": "transcript",
            "seq": 0,
            "speaker": "林川",
            "start_ms": 65000,
            "end_ms": 72000,
            "heading": None,
            "text": "我们决定采用先总览后详述的纪要结构。",
        },
        {
            "segment_id": 202,
            "material_id": 2,
            "filename": "notes.md",
            "source_type": "markdown",
            "seq": 0,
            "speaker": None,
            "start_ms": None,
            "end_ms": None,
            "heading": "风险与排期",
            "text": "周五前完成接口联调。",
        },
    ]

    prompt = build_minutes_user_prompt(meta, segments)
    assert "会议主题：Q4 架构评审" in prompt
    assert "[S101 | 01:05 | 林川] 我们决定采用先总览后详述的纪要结构。" in prompt
    assert "[S202 | 风险与排期] 周五前完成接口联调。" in prompt

    output = await invoke_minutes_graph(MockLLMProvider(), meta, segments)
    assert "Q4 架构评审" in output.overview.summary
    assert output.quality_report.outcome == "COMPLETED_PASSED"
    assert len(output.sections) >= 1
    assert all(sec.id.startswith("sec_") for sec in output.sections)
    assert all(len(sec.citations) >= 1 for sec in output.sections)
    assert len(output.action_items) >= 1
    assert all(item.id.startswith("act_") for item in output.action_items)


def test_chunker_builds_three_semantic_groups_without_action_items() -> None:
    """验证归档切片包含总览块、分块详情块与原始片段聚合块，且不包含待办块"""
    overview = MinutesOverview(
        summary="对齐了纪要生成与向量归档方案。",
        key_decisions=[MinutesKeyDecisionItem(id="dec_1", text="待办仅入关系表，不入向量库。")],
    )
    sections = [
        MinutesSectionItem(
            id="sec_1",
            title="向量入库策略",
            overview="只切纪要正文与所选资料。",
            detail="详细说明：" + ("分段内容描述。" * 140),  # > 800 字符触发二次滑窗
        )
    ]
    transcript_segs: list[MaterialSegmentContext] = [
        {
            "segment_id": 1000 + i,
            "material_id": 10,
            "filename": "call.mp4",
            "source_type": "transcript",
            "seq": i,
            "speaker": "林川" if i % 2 == 0 else "陈默",
            "start_ms": i * 10000,
            "end_ms": (i + 1) * 10000,
            "heading": None,
            "text": f"第 {i} 句讨论内容：" + ("技术方案细节说明。" * 12),
        }
        for i in range(8)
    ]
    md_segs: list[MaterialSegmentContext] = [
        {
            "segment_id": 2000,
            "material_id": 11,
            "filename": "spec.md",
            "source_type": "markdown",
            "seq": 0,
            "speaker": None,
            "start_ms": None,
            "end_ms": None,
            "heading": "接口设计",
            "text": "Markdown 章节正文。" * 60,  # > 600 字符触发二次滑窗
        }
    ]

    chunks = build_meeting_knowledge_chunks(
        meeting_id=7,
        meeting_title="设计评审",
        overview=overview,
        sections=sections,
        segments=[*transcript_segs, *md_segs],
    )

    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    overview_chunks = [c for c in chunks if c.source_type == "minutes" and c.heading == "纪要总览"]
    section_chunks = [c for c in chunks if c.source_type == "minutes" and c.heading == "向量入库策略"]
    transcript_chunks = [c for c in chunks if c.source_type == "transcript"]
    markdown_chunks = [c for c in chunks if c.source_type == "markdown"]

    assert len(overview_chunks) == 1
    assert len(section_chunks) >= 2
    assert len(transcript_chunks) >= 2
    assert len(markdown_chunks) >= 2
    # 验证逐字稿窗口重叠与时间戳保留
    assert transcript_chunks[0].start_ms == 0
    assert transcript_chunks[0].end_ms is not None and transcript_chunks[0].end_ms > 0
    assert transcript_chunks[1].start_ms is not None
    assert transcript_chunks[1].start_ms < transcript_chunks[0].end_ms
    assert "林川" in (transcript_chunks[0].speaker or "")
    # 验证不包含待办切片
    assert all(c.heading != "待办事项" for c in chunks)
