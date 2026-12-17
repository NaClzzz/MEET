from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.agents.minutes_graph import (
    MaterialSegmentContext,
    MeetingMeta,
    invoke_minutes_graph,
)
from app.providers.llm import LLMProvider, MockLLMProvider, OpenAICompatibleLLMProvider
from app.schemas.minutes import (
    GeneratedActionItem,
    GeneratedKeyDecision,
    GeneratedMinutesOverview,
    GeneratedMinutesPayload,
    GeneratedMinutesSection,
    MinutesCitation,
    MinutesGenerationStage,
    MinutesRevisionPatchPayload,
    MinutesUpdateRequest,
    SemanticReviewIssue,
    SemanticReviewPayload,
    normalize_stored_key_decisions,
)


def _sample_meta() -> MeetingMeta:
    """构造带议程的测试用会议元信息"""
    return MeetingMeta(
        title="发布评审会",
        start_time="2026-12-14T10:00:00+08:00",
        end_time="2026-12-14T11:00:00+08:00",
        host="林川",
        participants="林川, 陈默",
        agenda="1. 灰度发布方案 2. 历史未讨论的预算审批议题",
    )


def _sample_segments() -> list[MaterialSegmentContext]:
    """构造含音视频逐字稿与 Markdown 的真实片段上下文列表"""
    return [
        MaterialSegmentContext(
            segment_id=101,
            material_id=11,
            filename="review.mp3",
            source_type="transcript",
            seq=1,
            speaker="林川",
            start_ms=12000,
            end_ms=25000,
            heading=None,
            text="今天结论是下周二先切 10% 灰度流量观察稳定性。",
        ),
        MaterialSegmentContext(
            segment_id=102,
            material_id=11,
            filename="review.mp3",
            source_type="transcript",
            seq=2,
            speaker="陈默",
            start_ms=30000,
            end_ms=42000,
            heading=None,
            text="我负责在本周五前补齐压测报告和回滚演练脚本。",
        ),
        MaterialSegmentContext(
            segment_id=201,
            material_id=12,
            filename="notes.md",
            source_type="markdown",
            seq=1,
            speaker=None,
            start_ms=None,
            end_ms=None,
            heading="发布检查清单",
            text="上线前需核对数据库连接池与告警阈值配置。",
        ),
    ]


def _make_payload(
    *,
    summary: str = "会议对齐了灰度发布节奏与上线前验证分工。",
    decision_cites: list[int] | None = None,
    section_cites: list[int] | None = None,
    action_cites: list[int] | None = None,
    decision_text: str = "下周二先切 10% 灰度流量观察稳定性。",
) -> GeneratedMinutesPayload:
    """构造可定制引用 ID 的测试用生成载荷"""
    return GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary=summary,
            key_decisions=[
                GeneratedKeyDecision(
                    text=decision_text,
                    citation_segment_ids=[101] if decision_cites is None else decision_cites,
                )
            ],
        ),
        sections=[
            GeneratedMinutesSection(
                title="灰度发布与上线检查",
                overview="确认 10% 灰度策略及上线检查项。",
                detail="讨论确认采用渐进灰度策略，并完成上线前配置核对。",
                citation_segment_ids=[101, 201] if section_cites is None else section_cites,
            )
        ],
        action_items=[
            GeneratedActionItem(
                title="补齐压测报告与回滚演练脚本",
                assignee="陈默",
                due_date="2026-12-18",
                citation_segment_ids=[102] if action_cites is None else action_cites,
            )
        ],
    )


class _ScriptedLLMProvider(LLMProvider):
    """按预设序列返回生成与语义审阅响应并记录每次调用 Prompt 的测试提供器"""

    def __init__(
        self,
        generate_outputs: list[GeneratedMinutesPayload],
        review_outputs: list[SemanticReviewPayload] | None = None,
    ) -> None:
        self._generate_outputs = list(generate_outputs)
        self._review_outputs = list(review_outputs or [])
        self.generate_prompts: list[tuple[str, str]] = []
        self.review_prompts: list[tuple[str, str]] = []

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """按顺序返回预设的纪要生成结果"""
        self.generate_prompts.append((system_prompt, user_prompt))
        idx = min(len(self.generate_prompts) - 1, len(self._generate_outputs) - 1)
        return self._generate_outputs[idx]

    async def review_minutes_semantics(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> SemanticReviewPayload:
        """按顺序返回预设的语义审阅结果"""
        self.review_prompts.append((system_prompt, user_prompt))
        if not self._review_outputs:
            return SemanticReviewPayload(passed=True, issues=[])
        idx = min(len(self.review_prompts) - 1, len(self._review_outputs) - 1)
        return self._review_outputs[idx]

    async def generate_minutes_revision_patch(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> MinutesRevisionPatchPayload:
        """占位局部修订接口"""
        _ = (system_prompt, user_prompt)
        return MinutesRevisionPatchPayload(change_summary="测试占位")

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """占位流式接口"""
        _ = (messages, enable_thinking)
        yield ""


def test_minutes_schemas_legacy_normalization_and_validation() -> None:
    """验证旧版 string[] 关键结论兼容、编辑缺失 id 补齐与必填字段校验"""
    legacy = normalize_stored_key_decisions(["旧版结论一", "  ", {"text": "半结构结论"}])
    assert len(legacy) == 2
    assert legacy[0].id.startswith("dec_")
    assert legacy[0].text == "旧版结论一"
    assert legacy[0].citations == []
    assert legacy[1].text == "半结构结论"

    update_req = MinutesUpdateRequest.model_validate(
        {
            "overview": {
                "summary": "  已更新摘要  ",
                "key_decisions": [
                    "字符串结论",
                    "   ",
                    {
                        "text": "带引用结论",
                        "citations": [
                            MinutesCitation(
                                segment_id=101,
                                material_id=11,
                                filename="review.mp3",
                                source_type="transcript",
                                start_ms=12000,
                                quote="原话",
                            ).model_dump()
                        ],
                    },
                ],
            },
            "sections": [{"title": "分块一", "overview": "", "detail": "详情内容"}],
            "action_items": [{"title": "待办一", "assignee": "  ", "due_date": None}],
        }
    )
    assert update_req.overview.summary == "已更新摘要"
    assert len(update_req.overview.key_decisions) == 2
    assert update_req.overview.key_decisions[0].id.startswith("dec_")
    assert update_req.overview.key_decisions[1].citations[0].segment_id == 101
    assert update_req.sections[0].id.startswith("sec_")
    assert update_req.action_items[0].id.startswith("act_")
    assert update_req.action_items[0].assignee is None

    with pytest.raises(ValidationError):
        MinutesUpdateRequest.model_validate(
            {
                "overview": {"summary": "   ", "key_decisions": []},
                "sections": [],
                "action_items": [],
            }
        )


async def test_openai_provider_review_disables_thinking_and_mock_extracts_ids() -> None:
    """验证 OpenAI 兼容 Provider 语义审阅显式关闭思考模式且 MockProvider 提取真实片段 ID"""
    captured_kwargs: dict[str, Any] = {}

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content='{"passed": true, "issues": []}')
                    )
                ]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/v1",
        enable_thinking=True,
        client=fake_client,  # type: ignore[arg-type]
    )
    review = await provider.review_minutes_semantics("sys", "user")
    assert review.passed is True
    assert captured_kwargs["extra_body"] == {"enable_thinking": False}
    assert captured_kwargs["response_format"]["json_schema"]["name"] == "minutes_semantic_review"

    default_provider = OpenAICompatibleLLMProvider(
        api_key="test-key",
        base_url="https://example.com/v1",
        client=fake_client,  # type: ignore[arg-type]
    )
    assert default_provider._enable_thinking is False

    mock_provider = MockLLMProvider()
    generated = await mock_provider.generate_structured_minutes(
        "sys",
        "会议主题：测试\n[S101 | 00:12 | 林川] 文本A\n[S201 | 标题] 文本B",
    )
    assert generated.overview.key_decisions[0].citation_segment_ids == [101]
    assert generated.sections[0].citation_segment_ids == [101, 201]
    mock_review = await mock_provider.review_minutes_semantics("sys", "user")
    assert mock_review.passed is True


async def test_minutes_graph_first_pass_hydrates_truth_and_excludes_agenda_from_critic() -> None:
    """验证首轮直通 COMPLETED_PASSED、真值元数据回填、阶段回调顺序及语义审阅不包含议程"""
    provider = _ScriptedLLMProvider(
        generate_outputs=[_make_payload()],
        review_outputs=[SemanticReviewPayload(passed=True, issues=[])],
    )
    stages: list[MinutesGenerationStage] = []

    async def _on_stage(stage: MinutesGenerationStage) -> None:
        stages.append(stage)

    output = await invoke_minutes_graph(
        llm_provider=provider,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        on_stage_change=_on_stage,
    )

    assert output.final_stage == "COMPLETED"
    assert output.quality_report.outcome == "COMPLETED_PASSED"
    assert output.quality_report.critic_rounds == 1
    assert output.quality_report.retry_count == 0
    assert output.quality_report.critic_passed is True
    assert output.quality_report.deterministic_passed is True
    assert output.quality_report.semantic_passed is True
    assert output.quality_report.exhausted is False
    assert output.quality_report.selected_attempt == 0

    # 验证真值回填字段与原始片段一致
    dec_cite = output.overview.key_decisions[0].citations[0]
    assert dec_cite.segment_id == 101
    assert dec_cite.material_id == 11
    assert dec_cite.filename == "review.mp3"
    assert dec_cite.speaker == "林川"
    assert dec_cite.start_ms == 12000
    assert "灰度流量" in dec_cite.quote

    sec_cites = output.sections[0].citations
    assert [c.segment_id for c in sec_cites] == [101, 201]
    assert sec_cites[1].source_type == "markdown"
    assert sec_cites[1].heading == "发布检查清单"

    # 验证 llm_critic 提示词含会议基础元信息（标题/时间）但不包含会议议程
    assert len(provider.review_prompts) == 1
    assert "会议主题：发布评审会" in provider.review_prompts[0][1]
    assert "历史未讨论的预算审批议题" not in provider.review_prompts[0][1]
    assert "[S101" in provider.review_prompts[0][1]

    assert stages == [
        "PREPARING_INPUT",
        "GENERATING_DRAFT",
        "DETERMINISTIC_CHECKING",
        "SEMANTIC_REVIEWING",
        "FINALIZING",
    ]


async def test_minutes_graph_deterministic_intercepts_fake_id_and_rewrites() -> None:
    """验证确定性校验拦截伪造 segment_id、跳过语义审阅并在定向重写修复后返回 COMPLETED_AFTER_RETRY"""
    bad_payload = _make_payload(decision_cites=[99999])
    fixed_payload = _make_payload(decision_cites=[101])
    provider = _ScriptedLLMProvider(
        generate_outputs=[bad_payload, fixed_payload],
        review_outputs=[SemanticReviewPayload(passed=True, issues=[])],
    )
    stages: list[MinutesGenerationStage] = []

    output = await invoke_minutes_graph(
        llm_provider=provider,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        on_stage_change=lambda s: _append_stage(stages, s),
    )

    assert len(provider.generate_prompts) == 2
    assert len(provider.review_prompts) == 1
    assert "99999" in provider.generate_prompts[1][1]
    assert "REWRITING_DRAFT" in stages
    assert output.final_stage == "COMPLETED"
    assert output.quality_report.outcome == "COMPLETED_AFTER_RETRY"
    assert output.quality_report.retry_count == 1
    assert output.quality_report.critic_rounds == 2
    assert output.quality_report.critic_passed is True
    assert output.quality_report.selected_attempt == 1


async def _append_stage(
    stages: list[MinutesGenerationStage],
    stage: MinutesGenerationStage,
) -> None:
    """测试辅助：记录阶段回调序列"""
    stages.append(stage)


async def test_minutes_graph_self_consistency_fix_both_directions() -> None:
    """验证语义审阅 passed=true 含 error 时强制打回重写，以及 passed=false 无 error 时不盲目重写"""
    # 正向强修：passed=True 但带 error -> 强制改 False 触发重写
    provider_pos = _ScriptedLLMProvider(
        generate_outputs=[_make_payload(), _make_payload()],
        review_outputs=[
            SemanticReviewPayload(
                passed=True,
                issues=[
                    SemanticReviewIssue(
                        severity="error",
                        code="citation_mismatch",
                        target_type="action_item",
                        target_index=0,
                        message="待办引用片段未提及截止日期",
                        suggestion="请确认日期或改引 [S102]",
                    )
                ],
            ),
            SemanticReviewPayload(passed=True, issues=[]),
        ],
    )
    out_pos = await invoke_minutes_graph(
        llm_provider=provider_pos,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert out_pos.quality_report.self_consistency_corrected is True
    assert out_pos.quality_report.retry_count == 1
    assert out_pos.quality_report.outcome == "COMPLETED_AFTER_RETRY"

    # 反向兜底：passed=False 但仅有 warning -> 归一化为通过，不触发无目标重写，落 COMPLETED_WITH_WARNINGS
    provider_neg = _ScriptedLLMProvider(
        generate_outputs=[_make_payload()],
        review_outputs=[
            SemanticReviewPayload(
                passed=False,
                issues=[
                    SemanticReviewIssue(
                        severity="warning",
                        code="material_omission",
                        target_type="overview",
                        target_index=None,
                        message="可补充一句告警阈值细节",
                        suggestion="",
                    )
                ],
            )
        ],
    )
    out_neg = await invoke_minutes_graph(
        llm_provider=provider_neg,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert len(provider_neg.generate_prompts) == 1
    assert out_neg.quality_report.self_consistency_corrected is True
    assert out_neg.quality_report.retry_count == 0
    assert out_neg.quality_report.critic_passed is True
    assert out_neg.quality_report.outcome == "COMPLETED_WITH_WARNINGS"
    assert out_neg.final_stage == "COMPLETED_WITH_WARNINGS"


async def test_minutes_graph_anti_degradation_rollback_and_hard_sanitization() -> None:
    """验证重试耗尽时防劣化回退采纳最优候选，以及残留非法引用被硬清洗"""
    # 场景 1：第 0 轮通过硬校验仅 1 个语义 error（分=3），第 1/2 轮劣化出现伪造 ID（分>=110） -> 回退第 0 轮
    attempt0 = _make_payload(decision_text="第0轮较优结论")
    attempt1_worse = _make_payload(decision_text="第1轮劣化结论", decision_cites=[88888])
    attempt2_worse = _make_payload(decision_text="第2轮劣化结论", decision_cites=[77777])
    provider = _ScriptedLLMProvider(
        generate_outputs=[attempt0, attempt1_worse, attempt2_worse],
        review_outputs=[
            SemanticReviewPayload(
                passed=False,
                issues=[
                    SemanticReviewIssue(
                        severity="error",
                        code="unsupported_claim",
                        target_type="key_decision",
                        target_index=0,
                        message="表述略宽泛，请核对原文",
                        suggestion="收紧措辞",
                    )
                ],
            )
        ],
    )
    out = await invoke_minutes_graph(
        llm_provider=provider,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert out.overview.key_decisions[0].text == "第0轮较优结论"
    assert out.quality_report.exhausted is True
    assert out.quality_report.selected_attempt == 0
    assert out.quality_report.deterministic_passed is True
    assert out.quality_report.semantic_passed is False
    assert out.quality_report.critic_passed is False
    assert out.quality_report.outcome == "COMPLETED_WITH_WARNINGS"
    assert out.quality_report.issues[0].target_id == out.overview.key_decisions[0].id

    # 场景 2：全部尝试均带非法 ID 但满足结构底线 -> 耗尽后硬清洗非法 ID，落库零无效引用
    always_invalid = _make_payload(decision_cites=[101, 99999])
    provider_sanitize = _ScriptedLLMProvider(
        generate_outputs=[always_invalid, always_invalid, always_invalid]
    )
    out_san = await invoke_minutes_graph(
        llm_provider=provider_sanitize,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert [c.segment_id for c in out_san.overview.key_decisions[0].citations] == [101]
    assert out_san.quality_report.sanitized_invalid_citations == 1
    assert out_san.quality_report.deterministic_passed is False
    assert out_san.quality_report.critic_passed is False
    assert out_san.quality_report.outcome == "COMPLETED_WITH_WARNINGS"


async def test_minutes_graph_fatal_floor_raises() -> None:
    """验证全部尝试均违反结构底线（空摘要）时抛出异常以便上层置为 failed"""
    broken = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(summary="   ", key_decisions=[]),
        sections=[],
        action_items=[],
    )
    provider = _ScriptedLLMProvider(generate_outputs=[broken, broken, broken])
    with pytest.raises(RuntimeError, match="未满足基础结构要求"):
        await invoke_minutes_graph(
            llm_provider=provider,
            meeting_meta=_sample_meta(),
            segments=_sample_segments(),
        )


async def test_minutes_graph_target_id_mapping_after_blank_strip_and_tiered_ranking() -> None:
    """验证空条目清洗后 target_id 不错位（P1-02），以及大量语义错误下硬校验仍严格优先（P1-04）"""
    # P1-02：第 0 条分块为空（清洗删除），第 1 条含非法引用，第 2 条正常
    mixed_payload = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(
            summary="会议完成了灰度发布方案对齐。",
            key_decisions=[
                GeneratedKeyDecision(text="   ", citation_segment_ids=[]),
                GeneratedKeyDecision(text="有效结论", citation_segment_ids=[101]),
            ],
        ),
        sections=[
            GeneratedMinutesSection(title="   ", overview="", detail="   ", citation_segment_ids=[]),
            GeneratedMinutesSection(
                title="带非法引用的分块",
                overview="速览",
                detail="详情A",
                citation_segment_ids=[99999],
            ),
            GeneratedMinutesSection(
                title="正常分块",
                overview="速览",
                detail="详情B",
                citation_segment_ids=[101],
            ),
        ],
        action_items=[
            GeneratedActionItem(
                title="压测验证",
                assignee="陈默",
                due_date=None,
                citation_segment_ids=[102],
            )
        ],
    )
    provider_map = _ScriptedLLMProvider(
        generate_outputs=[mixed_payload, mixed_payload, mixed_payload]
    )
    out_map = await invoke_minutes_graph(
        llm_provider=provider_map,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert len(out_map.sections) == 2
    bad_sec_id = out_map.sections[0].id
    good_sec_id = out_map.sections[1].id
    blank_sec_issue = next(
        i for i in out_map.quality_report.issues if i.code == "invalid_section_fields"
    )
    invalid_cite_issue = next(
        i for i in out_map.quality_report.issues if i.code == "invalid_segment_id"
    )
    # 被清洗掉的空分块错误应映射为 None；原下标 1 的错误应准确映射到保留后的第 0 个分块而非第 1 个
    assert blank_sec_issue.target_id is None
    assert invalid_cite_issue.target_id == bad_sec_id
    assert invalid_cite_issue.target_id != good_sec_id

    # P1-04：第 0 轮硬校验通过但有 40 个语义 error（惩罚分 120 > 110），第 1/2 轮硬校验失败（分 110）
    # 分层排序必须保证第 0 轮（deterministic_passed=True）严格优于未通过硬校验的版本
    many_sem_errors = [
        SemanticReviewIssue(
            severity="error",
            code="unsupported_claim",
            target_type="section",
            target_index=0,
            message=f"语义问题 #{idx}",
            suggestion="修正",
        )
        for idx in range(40)
    ]
    attempt0_det_pass = _make_payload(decision_text="第0轮过硬校验结论")
    attempt1_det_fail = _make_payload(decision_text="第1轮硬校验失败", decision_cites=[101, 88888])
    provider_rank = _ScriptedLLMProvider(
        generate_outputs=[attempt0_det_pass, attempt1_det_fail, attempt1_det_fail],
        review_outputs=[SemanticReviewPayload(passed=False, issues=many_sem_errors)],
    )
    out_rank = await invoke_minutes_graph(
        llm_provider=provider_rank,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
    )
    assert out_rank.overview.key_decisions[0].text == "第0轮过硬校验结论"
    assert out_rank.quality_report.selected_attempt == 0
    assert out_rank.quality_report.deterministic_passed is True
    assert out_rank.quality_report.semantic_passed is False
