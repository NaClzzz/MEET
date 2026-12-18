from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# 允许测试导入 backend/evals/run_eval.py
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.providers.llm import (  # noqa: E402
    LLMCallUsage,
    OpenAICompatibleLLMProvider,
    _extract_usage_metrics,
    capture_llm_usage,
)
from app.rag.chunker import build_meeting_knowledge_chunks  # noqa: E402
from app.schemas.minutes import (  # noqa: E402
    GeneratedActionItem,
    GeneratedKeyDecision,
    GeneratedMinutesOverview,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    MinutesKeyDecisionItem,
    MinutesOverview,
    MinutesSectionItem,
)
from evals.run_eval import (  # noqa: E402
    CATEGORY_LABELS,
    DEFAULT_CASES_PATH,
    build_offline_segments_for_meeting,
    compute_untouched_drift,
    load_eval_dataset,
    match_synonym_groups,
    render_comparison_markdown,
    render_review_markdown,
    score_rag_case,
)


class _FakeAsyncStream:
    """模拟 OpenAI 流式响应迭代器，支持末尾 usage 块与异步关闭"""

    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = list(chunks)
        self._idx = 0
        self.closed = False

    def __aiter__(self) -> _FakeAsyncStream:
        return self

    async def __anext__(self) -> Any:
        if self._idx >= len(self._chunks):
            raise StopAsyncIteration
        item = self._chunks[self._idx]
        self._idx += 1
        return item

    async def close(self) -> None:
        """记录流已安全关闭"""
        self.closed = True


class _FakeOpenAIClient:
    """捕获调用参数并返回预置响应或流的离线 Fake AsyncOpenAI 客户端"""

    def __init__(self, response: Any) -> None:
        self.last_kwargs: dict[str, Any] = {}
        self._response = response
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create),
        )

    async def _create(self, **kwargs: Any) -> Any:
        self.last_kwargs = kwargs
        return self._response


def test_extract_usage_metrics_supports_openai_and_deepseek_cache_fields() -> None:
    """验证 OpenAI prompt_tokens_details 与顶层 prompt_cache_hit_tokens 两种缓存字段提取"""
    openai_usage = SimpleNamespace(
        prompt_tokens=1200,
        completion_tokens=300,
        total_tokens=1500,
        prompt_tokens_details=SimpleNamespace(cached_tokens=960),
    )
    assert _extract_usage_metrics(openai_usage) == (1200, 300, 1500, 960)

    deepseek_usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 200,
        "prompt_cache_hit_tokens": 800,
    }
    assert _extract_usage_metrics(deepseek_usage) == (1000, 200, 1200, 800)


@pytest.mark.asyncio
async def test_capture_llm_usage_for_structured_and_streaming_calls() -> None:
    """验证结构化调用与流式调用在挂载回调时准确采集 usage/ttft，未挂载时不注入 stream_options"""
    fake_payload = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary="核心摘要",
            key_decisions=[GeneratedKeyDecision(text="拍板结论", citation_segment_ids=[1])],
        ),
        sections=[
            GeneratedMinutesSection(
                title="主题一",
                overview="概述",
                detail="详情",
                citation_segment_ids=[1],
            )
        ],
        action_items=[
            GeneratedActionItem(
                title="任务一",
                assignee="陈默",
                due_date="2026-12-20",
                citation_segment_ids=[1],
            )
        ],
    )
    structured_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=fake_payload.model_dump_json()))],
        usage=SimpleNamespace(
            prompt_tokens=2048,
            completion_tokens=420,
            total_tokens=2468,
            prompt_tokens_details=SimpleNamespace(cached_tokens=1536),
        ),
    )
    fake_client = _FakeOpenAIClient(structured_resp)
    provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/v1",
        model="test-model",
        client=fake_client,  # type: ignore[arg-type]
    )

    records: list[LLMCallUsage] = []
    with capture_llm_usage(records.append):
        parsed = await provider.generate_structured_minutes("sys", "user")

    assert parsed.overview.summary == "核心摘要"
    assert len(records) == 1
    assert records[0].operation == "generate_minutes"
    assert records[0].prompt_tokens == 2048
    assert records[0].completion_tokens == 420
    assert records[0].cached_tokens == 1536
    assert records[0].success is True

    # 回调抛错不应影响主流程
    def _broken_callback(_: LLMCallUsage) -> None:
        raise RuntimeError("observer failed")

    with capture_llm_usage(_broken_callback):
        parsed_again = await provider.generate_structured_minutes("sys", "user")
    assert parsed_again.overview.summary == "核心摘要"

    # 流式调用：挂载回调时开启 include_usage 并采集 ttft 与 usage
    stream_with_usage = _FakeAsyncStream(
        [
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="你好"))],
                usage=None,
            ),
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="，世界"))],
                usage=None,
            ),
            SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(
                    prompt_tokens=500,
                    completion_tokens=40,
                    total_tokens=540,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=0),
                ),
            ),
        ]
    )
    stream_client = _FakeOpenAIClient(stream_with_usage)
    stream_provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/v1",
        model="test-model",
        client=stream_client,  # type: ignore[arg-type]
    )

    stream_records: list[LLMCallUsage] = []
    chunks_out: list[str] = []
    with capture_llm_usage(stream_records.append):
        async for piece in stream_provider.stream_chat_completion([{"role": "user", "content": "hi"}]):
            chunks_out.append(piece)

    assert "".join(chunks_out) == "你好，世界"
    assert stream_client.last_kwargs["stream_options"] == {"include_usage": True}
    assert stream_with_usage.closed is True
    assert len(stream_records) == 1
    assert stream_records[0].operation == "chat_stream"
    assert stream_records[0].ttft_ms is not None
    assert stream_records[0].prompt_tokens == 500
    assert stream_records[0].completion_tokens == 40

    # 未挂载回调时不得向底层请求注入 stream_options
    plain_stream = _FakeAsyncStream(
        [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))])]
    )
    plain_client = _FakeOpenAIClient(plain_stream)
    plain_provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/v1",
        model="test-model",
        client=plain_client,  # type: ignore[arg-type]
    )
    plain_out = [
        p async for p in plain_provider.stream_chat_completion([{"role": "user", "content": "hi"}])
    ]
    assert plain_out == ["ok"]
    assert "stream_options" not in plain_client.last_kwargs


def test_eval_cases_dataset_integrity_and_distribution() -> None:
    """校验 cases.json 的 6 场会议、24 道 6 类 RAG 题、跨段窗口边界与 3 组重试草稿完全自洽"""
    dataset = load_eval_dataset(DEFAULT_CASES_PATH)
    meetings = dataset["meetings"]
    assert len(meetings) == 6
    graph_meetings = [m for m in meetings if m.get("include_in_graph_eval", True)]
    assert len(graph_meetings) == 3

    meeting_keys = {m["key"] for m in meetings}
    meeting_seg_keys: dict[str, set[str]] = {}
    graph_meeting_chars: list[int] = []
    chunks_by_meeting: dict[str, list[Any]] = {}
    total_chunks = 0

    for m in meetings:
        seg_keys: set[str] = set()
        total_chars = 0
        for mat in m["materials"]:
            for seg in mat["segments"]:
                assert seg["key"] not in seg_keys
                seg_keys.add(seg["key"])
                total_chars += len(seg["text"])
        meeting_seg_keys[m["key"]] = seg_keys
        if m.get("include_in_graph_eval", True):
            graph_meeting_chars.append(total_chars)

        # 校验归档纪要里的全部引用键均真实存在
        am = m["archived_minutes"]
        for item in am["key_decisions"] + am["sections"] + am["action_items"]:
            assert item["segment_keys"], f"{m['key']} 存在空引用"
            for sk in item["segment_keys"]:
                assert sk in seg_keys, f"{m['key']} 引用了不存在的片段键 {sk}"

        # 确认复用真实 chunker 可正常切出知识块
        segments, _ = build_offline_segments_for_meeting(m)
        drafts = build_meeting_knowledge_chunks(
            meeting_id=1,
            meeting_title=m["title"],
            overview=MinutesOverview(
                summary=am["summary"],
                key_decisions=[
                    MinutesKeyDecisionItem(id=d["id"], text=d["text"], citations=[])
                    for d in am["key_decisions"]
                ],
            ),
            sections=[
                MinutesSectionItem(
                    id=s["id"],
                    title=s["title"],
                    overview=s["overview"],
                    detail=s["detail"],
                    citations=[],
                )
                for s in am["sections"]
            ],
            segments=segments,
        )
        assert len(drafts) >= 5
        chunks_by_meeting[m["key"]] = drafts
        total_chunks += len(drafts)

    # 确认总知识切片达到足够干扰规模，且 3 场核心 Graph 会议短 < 中 < 长规模递增
    assert total_chunks >= 50
    assert graph_meeting_chars[0] < graph_meeting_chars[1] < graph_meeting_chars[2]
    assert graph_meeting_chars[2] >= 3500

    # 校验 24 道 RAG 题：6 类 × 4 题
    rag_cases = dataset["rag_cases"]
    assert len(rag_cases) == 24
    counts_by_cat: dict[str, int] = {}
    for case in rag_cases:
        cat = case["category"]
        assert cat in CATEGORY_LABELS
        counts_by_cat[cat] = counts_by_cat.get(cat, 0) + 1
        for mk in case.get("meeting_keys", []):
            assert mk in meeting_keys
        assert case["must_contain"], f"{case['id']} 缺少 must_contain"

        # 程序化校验跨切片邻域题：单块不包含全部答案，且锚点块与其相邻块合并可 100% 补齐答案
        if cat == "window_expansion":
            wc = case["window_check"]
            drafts = chunks_by_meeting[wc["meeting_key"]]
            anchor = wc["anchor"]
            anchor_indices = [i for i, d in enumerate(drafts) if anchor in d.content]
            assert anchor_indices, f"{case['id']} 未在任何切片中找到锚点 {anchor}"

            # 没有任何单个切片同时包含锚点与全部答案事实
            for d in drafts:
                all_hit, _, _ = match_synonym_groups(d.content, case["must_contain"])
                assert not (anchor in d.content and all_hit), (
                    f"{case['id']} 锚点与答案落入同一切片，未能有效考验邻域扩展"
                )

            # 锚点切片向前后扩展 ±1 个同资料切片后必能命中全部答案事实
            expanded_hit = False
            for idx in anchor_indices:
                base_d = drafts[idx]
                window_texts = [
                    d.content
                    for j, d in enumerate(drafts)
                    if abs(j - idx) <= 1
                    and d.source_type == base_d.source_type
                    and d.material_id == base_d.material_id
                ]
                ok_window, _, _ = match_synonym_groups("\n".join(window_texts), case["must_contain"])
                if ok_window:
                    expanded_hit = True
                    break
            assert expanded_hit, f"{case['id']} 锚点切片向前后扩展 ±1 仍未补齐全部答案事实"

    assert all(counts_by_cat.get(cat) == 4 for cat in CATEGORY_LABELS)

    # 校验 3 组 Graph 强制重试草稿及其 untouched_targets 合法性
    retry_cases = dataset["graph_retry_cases"]
    assert len(retry_cases) == 3
    for rc in retry_cases:
        mk = rc["meeting_key"]
        assert mk in meeting_keys
        seg_keys = meeting_seg_keys[mk]
        draft = rc["draft_payload"]
        for item in draft["overview"]["key_decisions"] + draft["sections"] + draft["action_items"]:
            for sk in item.get("segment_keys", []):
                assert sk in seg_keys

        error_coords = {(iss["target_type"], iss["target_index"]) for iss in rc["feedback_issues"]}
        untouched = rc["untouched_targets"]
        for idx in untouched["key_decisions"]:
            assert 0 <= idx < len(draft["overview"]["key_decisions"])
            assert ("key_decision", idx) not in error_coords
        for idx in untouched["sections"]:
            assert 0 <= idx < len(draft["sections"])
            assert ("section", idx) not in error_coords
        for idx in untouched["action_items"]:
            assert 0 <= idx < len(draft["action_items"])
            assert ("action_item", idx) not in error_coords


def test_rag_scoring_and_drift_and_markdown_rendering() -> None:
    """验证 RAG 同义词/禁词判分、未报错章节漂移率计算与 Markdown 报告渲染"""
    case = {
        "id": "rag_test",
        "expected_behavior": "answer",
        "must_contain": [["ERR-5048"], ["50万", "50 万"]],
        "must_not_contain": ["胡编内容"],
    }
    ok = score_rag_case(
        case,
        retrieved_context="网关返回 err-5048，超过 50 万行自动拆分。",
        answer="错误码为 ERR-5048，单次超过50万行会自动分片。",
        retrieved_chunk_count=3,
    )
    assert ok["context_hit"] is True
    assert ok["answer_pass"] is True
    assert ok["zero_retrieval"] is False

    bad = score_rag_case(
        case,
        retrieved_context="无关片段",
        answer="错误码为 ERR-5048，单次超过50万行，胡编内容。",
        retrieved_chunk_count=1,
    )
    assert bad["context_hit"] is False
    assert bad["answer_pass"] is False
    assert bad["forbidden_hits"] == ["胡编内容"]

    base_payload = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary="摘要",
            key_decisions=[
                GeneratedKeyDecision(text="结论 A", citation_segment_ids=[1, 2]),
                GeneratedKeyDecision(text="结论 B", citation_segment_ids=[3]),
            ],
        ),
        sections=[
            GeneratedMinutesSection(
                title="章节 1",
                overview="概述 1",
                detail="详情 1",
                citation_segment_ids=[1],
            ),
            GeneratedMinutesSection(
                title="章节 2",
                overview="概述 2",
                detail="详情 2",
                citation_segment_ids=[2],
            ),
        ],
        action_items=[
            GeneratedActionItem(
                title="待办 1",
                assignee="林岚",
                due_date="2026-11-12",
                citation_segment_ids=[1],
            )
        ],
    )
    untouched = {"key_decisions": [0], "sections": [0, 1], "action_items": [0]}

    # 零漂移场景（即使引用顺序不同也不算漂移）
    same_payload = base_payload.model_copy(deep=True)
    same_payload.overview.key_decisions[0].citation_segment_ids = [2, 1]
    drift_zero = compute_untouched_drift(base_payload, same_payload, untouched)
    assert drift_zero["drift_rate"] == 0.0
    assert drift_zero["drifted_count"] == 0

    # 发生 1 处未报错章节漂移（1 / 4 = 0.25）
    drifted_payload = base_payload.model_copy(deep=True)
    drifted_payload.sections[1].detail = "被整篇重写顺手改写了措辞"
    drift_one = compute_untouched_drift(base_payload, drifted_payload, untouched)
    assert drift_one["drifted_count"] == 1
    assert drift_one["drift_rate"] == 0.25
    assert drift_one["drifted_items"] == ["sections[1]"]

    # 验证复核报告与对比报告可正常生成
    sample_base = {
        "tag": "baseline",
        "mode": "all",
        "created_at": "2026-12-18T00:00:00+00:00",
        "model": "test-llm",
        "embedding_model": "test-emb",
        "rag": {
            "summary": {
                "total_cases": 20,
                "answer_passed": 11,
                "answer_accuracy": 0.55,
                "knowledge_cases_count": 16,
                "context_hit_count": 9,
                "context_hit_rate": 0.5625,
                "refusal_accuracy": 0.5,
                "chitchat_zero_retrieval_rate": 0.0,
                "median_ttft_ms": 620.0,
                "median_latency_ms": 2400.0,
                "avg_total_tokens": 1800.0,
                "by_category": {
                    "exact_lexical": {
                        "label": CATEGORY_LABELS["exact_lexical"],
                        "total": 4,
                        "answer_passed": 2,
                        "answer_accuracy": 0.5,
                        "context_hit_rate": 0.5,
                    }
                },
            },
            "cases": [
                {
                    "id": "rag_05",
                    "category": "exact_lexical",
                    "query": "错误码是什么？",
                    "answer": "ERR-5048",
                    "answer_pass": True,
                    "context_hit": True,
                    "retrieved_chunk_count": 6,
                    "answer_missing_groups": [],
                }
            ],
        },
        "graph": {
            "e2e_summary": {
                "avg_median_latency_ms": 18000.0,
                "avg_median_prompt_tokens": 6000.0,
                "avg_median_completion_tokens": 2200.0,
                "avg_cache_hit_rate": 0.0,
                "deterministic_pass_rate": 1.0,
            },
            "e2e_meetings": [
                {
                    "title": "测试会议",
                    "size_tier": "short",
                    "input_chars": 1500,
                    "median_latency_ms": 18000.0,
                    "median_prompt_tokens": 6000.0,
                    "median_completion_tokens": 2200.0,
                    "median_cache_hit_rate": 0.0,
                    "deterministic_pass_rate": 1.0,
                }
            ],
            "retry_summary": {
                "strategy": "full_rewrite",
                "avg_median_latency_ms": 9500.0,
                "avg_median_completion_tokens": 1900.0,
                "avg_drift_rate": 0.45,
                "deterministic_pass_rate": 1.0,
            },
            "retry_cases": [
                {
                    "id": "retry_short",
                    "median_latency_ms": 9500.0,
                    "median_completion_tokens": 1900.0,
                    "avg_drift_rate": 0.45,
                    "deterministic_pass_rate": 1.0,
                }
            ],
        },
    }
    sample_opt = json.loads(json.dumps(sample_base))
    sample_opt["tag"] = "optimized"
    sample_opt["rag"]["summary"]["answer_accuracy"] = 0.9
    sample_opt["graph"]["retry_summary"]["avg_median_completion_tokens"] = 420.0
    sample_opt["graph"]["retry_summary"]["avg_drift_rate"] = 0.0

    review_md = render_review_markdown(sample_base)
    assert "MEET Agent Eval 复核报告" in review_md
    assert "retry_short" in review_md

    compare_md = render_comparison_markdown(sample_base, sample_opt)
    assert "Eval 前后对比报告" in compare_md
    assert "+35.0pp" in compare_md
    assert "-77.9%" in compare_md
