import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.minutes_graph.state import MaterialSegmentContext, MeetingMeta
from app.agents.minutes_revision_graph import (
    apply_revision_patch,
    evaluate_revision_patch,
    has_pending_revision_interrupt,
    resume_minutes_revision_graph,
    start_minutes_revision_graph,
)
from app.core.checkpointer import MinutesCheckpointerManager
from app.providers.llm import LLMProvider
from app.schemas.minutes import (
    ActionItemPatchOp,
    GeneratedMinutesPayload,
    KeyDecisionPatchOp,
    MinutesRevisionPatchPayload,
    MinutesRevisionStage,
    SectionPatchOp,
    SemanticReviewPayload,
)


def _sample_meta() -> MeetingMeta:
    """构造测试用会议元信息"""
    return MeetingMeta(
        title="架构评审会",
        start_time="2026-12-16T10:00:00+08:00",
        end_time="2026-12-16T11:00:00+08:00",
        host="林川",
        participants="林川, 陈默",
        agenda="确认局部修订方案",
    )


def _sample_segments() -> list[MaterialSegmentContext]:
    """构造测试用原始资料原子片段列表"""
    return [
        MaterialSegmentContext(
            segment_id=101,
            material_id=10,
            filename="review.md",
            source_type="markdown",
            seq=1,
            speaker=None,
            start_ms=None,
            end_ms=None,
            heading="架构方案",
            text="采用独立修订图并挂载 Postgres Checkpointer，保持 meeting_minutes 为唯一真值源。",
        ),
        MaterialSegmentContext(
            segment_id=102,
            material_id=11,
            filename="recording.mp3",
            source_type="transcript",
            seq=1,
            speaker="陈默",
            start_ms=12000,
            end_ms=25000,
            heading=None,
            text="陈默负责在周五前补齐前端原地 Diff 视图与单测验收。",
        ),
    ]


def _sample_base_draft() -> dict:
    """构造带稳定 ID 与历史引用快照（含已删资料片段 999）的测试草稿"""
    return {
        "overview": {
            "summary": "本次会议同步了架构演进方向与交付排期。",
            "key_decisions": [
                {
                    "id": "dec_11111111",
                    "text": "采用独立局部修订工作流。",
                    "citations": [
                        {
                            "segment_id": 999,
                            "material_id": 99,
                            "filename": "deleted-notes.md",
                            "source_type": "markdown",
                            "speaker": None,
                            "start_ms": None,
                            "end_ms": None,
                            "heading": "历史记录",
                            "quote": "原资料已删除的历史快照",
                        }
                    ],
                },
                {
                    "id": "dec_22222222",
                    "text": "暂不做多轮版本树回溯。",
                    "citations": [
                        {
                            "segment_id": 101,
                            "material_id": 10,
                            "filename": "review.md",
                            "source_type": "markdown",
                            "speaker": None,
                            "start_ms": None,
                            "end_ms": None,
                            "heading": "架构方案",
                            "quote": "采用独立修订图并挂载 Postgres Checkpointer",
                        }
                    ],
                },
            ],
        },
        "sections": [
            {
                "id": "sec_11111111",
                "title": "架构边界",
                "overview": "明确草稿真值源归属。",
                "detail": "- 维持单真值源。",
                "citations": [
                    {
                        "segment_id": 101,
                        "material_id": 10,
                        "filename": "review.md",
                        "source_type": "markdown",
                        "speaker": None,
                        "start_ms": None,
                        "end_ms": None,
                        "heading": "架构方案",
                        "quote": "采用独立修订图",
                    }
                ],
            }
        ],
        "action_items": [
            {
                "id": "act_11111111",
                "title": "完成前端原地 Diff 视图",
                "assignee": "林川",
                "due_date": "2026-12-18",
                "citations": [
                    {
                        "segment_id": 102,
                        "material_id": 11,
                        "filename": "recording.mp3",
                        "source_type": "transcript",
                        "speaker": "陈默",
                        "start_ms": 12000,
                        "end_ms": 25000,
                        "heading": None,
                        "quote": "陈默负责在周五前补齐前端原地 Diff 视图",
                    }
                ],
            }
        ],
    }


def _sample_existing_snapshots() -> dict[int, dict]:
    """提取测试草稿中已落库的引用快照（含已删资料片段 999）"""
    draft = _sample_base_draft()
    snapshots: dict[int, dict] = {}
    for dec in draft["overview"]["key_decisions"]:
        for cite in dec["citations"]:
            snapshots[cite["segment_id"]] = cite
    for sec in draft["sections"]:
        for cite in sec["citations"]:
            snapshots[cite["segment_id"]] = cite
    for item in draft["action_items"]:
        for cite in item["citations"]:
            snapshots[cite["segment_id"]] = cite
    return snapshots


class _ScriptedPatchLLMProvider(LLMProvider):
    """按预设序列返回局部 Patch 并记录调用 Prompt 的测试 LLM 提供器"""

    def __init__(self, patches: list[MinutesRevisionPatchPayload]) -> None:
        self._patches = list(patches)
        self.calls: list[tuple[str, str]] = []

    async def generate_structured_minutes(
        self, system_prompt: str, user_prompt: str
    ) -> GeneratedMinutesPayload:
        """占位未用方法"""
        raise NotImplementedError

    async def review_minutes_semantics(
        self, system_prompt: str, user_prompt: str
    ) -> SemanticReviewPayload:
        """占位未用方法"""
        raise NotImplementedError

    async def stream_chat_completion(
        self, messages: list[dict[str, str]], enable_thinking: bool | None = None
    ) -> AsyncIterator[str]:
        """占位未用方法"""
        _ = (messages, enable_thinking)
        yield ""

    async def generate_minutes_revision_patch(
        self, system_prompt: str, user_prompt: str
    ) -> MinutesRevisionPatchPayload:
        """按调用顺序返回预设 Patch"""
        self.calls.append((system_prompt, user_prompt))
        idx = min(len(self.calls) - 1, len(self._patches) - 1)
        return self._patches[idx]


def test_patch_engine_add_update_delete_and_preserves_deleted_material_snapshot() -> None:
    """验证增/改/删合并引擎准确生效、保留已删资料快照并截断超长待办元信息"""
    base = _sample_base_draft()
    seg_map = {str(seg["segment_id"]): seg for seg in _sample_segments()}
    snapshots = {str(k): v for k, v in _sample_existing_snapshots().items()}

    patch = MinutesRevisionPatchPayload(
        change_summary="更新摘要与结论、新增分块并调整待办负责人",
        summary_update="本次会议敲定了独立局部修订方案与交付分工。",
        key_decisions_ops=[
            KeyDecisionPatchOp(
                op="update",
                target_id="dec_11111111",
                text="明确采用独立局部修订 HITL 工作流。",
                citation_segment_ids=None,  # 沿用已删资料快照 999
            ),
            KeyDecisionPatchOp(op="delete", target_id="dec_22222222"),
            KeyDecisionPatchOp(
                op="add",
                target_id=None,
                text="确认仅执行确定性引用硬校验。",
                citation_segment_ids=[101],
            ),
        ],
        sections_ops=[
            SectionPatchOp(
                op="update",
                target_id="sec_11111111",
                title=None,
                overview="",
                detail="- 维持单一草稿真值源。\n- 挂起态持久化至 Postgres。",
                citation_segment_ids=None,
            ),
            SectionPatchOp(
                op="add",
                target_id=None,
                title="前端原地 Diff 方案",
                overview="左栏原地 Diff + 右栏修订槽位。",
                detail="- 左栏高亮展示增删改对比。",
                citation_segment_ids=[102],
            ),
        ],
        action_items_ops=[
            ActionItemPatchOp(
                op="update",
                target_id="act_11111111",
                title="完成前端原地 Diff 视图与单测",
                assignee="陈默" * 40,  # 故意超长以验证 64 字符截断
                due_date=None,  # 显式清空截止时间
                citation_segment_ids=None,
            )
        ],
    )

    passed, has_struct_err, issues, score = evaluate_revision_patch(base, patch, seg_map, snapshots)
    assert passed is True
    assert has_struct_err is False
    assert issues == []
    assert score == 0

    preview, invalid_cnt, warnings = apply_revision_patch(base, patch, seg_map, snapshots)
    assert invalid_cnt == 0
    assert warnings == []
    assert preview["overview"]["summary"] == "本次会议敲定了独立局部修订方案与交付分工。"

    decisions = preview["overview"]["key_decisions"]
    assert len(decisions) == 2
    assert decisions[0]["id"] == "dec_11111111"
    assert decisions[0]["citations"][0]["segment_id"] == 999  # 已删资料历史快照完整保留
    assert decisions[1]["id"].startswith("dec_")
    assert decisions[1]["citations"][0]["filename"] == "review.md"

    sections = preview["sections"]
    assert len(sections) == 2
    assert sections[0]["title"] == "架构边界"  # null 保留原值
    assert sections[0]["overview"] == ""  # "" 清空原值
    assert sections[1]["id"].startswith("sec_")
    assert sections[1]["citations"][0]["start_ms"] == 12000

    actions = preview["action_items"]
    assert len(actions) == 1
    assert actions[0]["due_date"] is None
    assert actions[0]["assignee"] is not None
    assert len(actions[0]["assignee"]) == 64


async def test_revision_graph_retries_invalid_id_and_resumes_accept_and_reject() -> None:
    """验证确定性校验拦截非法 ID/引用并触发定向重试，随后挂起 interrupt() 并经 Command(resume) 恢复"""
    bad_patch = MinutesRevisionPatchPayload(
        change_summary="错误尝试",
        summary_update=None,
        key_decisions_ops=[
            KeyDecisionPatchOp(
                op="update",
                target_id="dec_not_exist",
                text="不存在的目标",
                citation_segment_ids=[8888],
            )
        ],
    )
    good_patch = MinutesRevisionPatchPayload(
        change_summary="修正待办负责人为陈默",
        action_items_ops=[
            ActionItemPatchOp(
                op="update",
                target_id="act_11111111",
                title="完成前端原地 Diff 视图",
                assignee="陈默",
                due_date="2026-12-18",
                citation_segment_ids=None,
            )
        ],
    )

    stages: list[MinutesRevisionStage] = []
    checkpointer = InMemorySaver()
    llm = _ScriptedPatchLLMProvider([bad_patch, good_patch])
    thread_id = f"test-rev-{uuid4().hex}"

    paused = await start_minutes_revision_graph(
        llm_provider=llm,
        checkpointer=checkpointer,
        thread_id=thread_id,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        base_draft=_sample_base_draft(),
        existing_snapshots=_sample_existing_snapshots(),
        instruction="把待办负责人改为陈默",
        on_stage_change=lambda s: _record_stage(stages, s),
    )

    assert len(llm.calls) == 2
    assert "dec_not_exist" in llm.calls[1][1]
    assert paused.retry_count == 1
    assert paused.validation_warnings == []
    assert paused.preview.action_items[0].assignee == "陈默"
    assert stages[:4] == [
        "PREPARING_REVISION",
        "GENERATING_PATCH",
        "DETERMINISTIC_CHECKING",
        "GENERATING_PATCH",
    ]
    assert await has_pending_revision_interrupt(checkpointer=checkpointer, thread_id=thread_id)

    # 验证 accept 恢复（不再触发任何 LLM 调用）
    resumed = await resume_minutes_revision_graph(
        checkpointer=checkpointer,
        thread_id=thread_id,
        decision="accept",
    )
    assert len(llm.calls) == 2
    assert resumed.applied is True
    assert resumed.final_draft is not None
    assert resumed.final_draft.action_items[0].assignee == "陈默"

    # 验证 reject 分支
    reject_thread = f"test-rev-reject-{uuid4().hex}"
    llm2 = _ScriptedPatchLLMProvider([good_patch])
    await start_minutes_revision_graph(
        llm_provider=llm2,
        checkpointer=checkpointer,
        thread_id=reject_thread,
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        base_draft=_sample_base_draft(),
        existing_snapshots=_sample_existing_snapshots(),
        instruction="把待办负责人改为陈默",
    )
    rejected = await resume_minutes_revision_graph(
        checkpointer=checkpointer,
        thread_id=reject_thread,
        decision="reject",
    )
    assert rejected.applied is False
    assert rejected.final_draft is None


async def test_revision_graph_exhausted_sanitizes_citation_or_fails_on_structural_floor() -> None:
    """验证重试耗尽后：仅残留非法引用则硬清洗带提示挂起；结构底线不合法则抛出受控失败"""
    only_bad_cite_patch = MinutesRevisionPatchPayload(
        change_summary="新增一条待办（含伪造引用）",
        action_items_ops=[
            ActionItemPatchOp(
                op="add",
                target_id=None,
                title="补充压测报告",
                assignee="林川",
                due_date=None,
                citation_segment_ids=[101, 7777],
            )
        ],
    )
    checkpointer = InMemorySaver()
    llm_cite = _ScriptedPatchLLMProvider([only_bad_cite_patch])
    paused = await start_minutes_revision_graph(
        llm_provider=llm_cite,
        checkpointer=checkpointer,
        thread_id=f"test-rev-sanitize-{uuid4().hex}",
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        base_draft=_sample_base_draft(),
        existing_snapshots=_sample_existing_snapshots(),
        instruction="新增压测报告待办",
        max_retries=2,
    )
    assert len(llm_cite.calls) == 3  # 首轮 + 2 轮重试
    assert paused.retry_count == 2
    assert len(paused.preview.action_items) == 2
    assert [c.segment_id for c in paused.preview.action_items[1].citations] == [101]
    assert any("已自动清理 1 条无效原文引用" in msg for msg in paused.validation_warnings)

    # 始终返回空 Patch -> 无任何满足结构底线的候选 -> 抛出受控错误
    empty_patch = MinutesRevisionPatchPayload(change_summary="无改动")
    llm_empty = _ScriptedPatchLLMProvider([empty_patch])
    with pytest.raises(RuntimeError, match="局部修订未能生成符合结构要求的变更方案"):
        await start_minutes_revision_graph(
            llm_provider=llm_empty,
            checkpointer=checkpointer,
            thread_id=f"test-rev-fail-{uuid4().hex}",
            meeting_meta=_sample_meta(),
            segments=_sample_segments(),
            base_draft=_sample_base_draft(),
            existing_snapshots=_sample_existing_snapshots(),
            instruction="随便改一下",
            max_retries=2,
        )


async def test_add_cannot_reuse_deleted_snapshot_and_update_scoped_to_own_snapshot() -> None:
    """验证 P1-02：新增条目耗尽重试后严禁借用已删资料快照 999，且 update 不可跨条目借用快照"""
    # 1. 新增待办带 [101, 999]（999 属于另一条结论的已删资料快照）-> 耗尽重试后必须剥离 999 并提示
    add_with_deleted_snap = MinutesRevisionPatchPayload(
        change_summary="新增含历史快照引用的待办",
        action_items_ops=[
            ActionItemPatchOp(
                op="add",
                target_id=None,
                title="补齐灰度发布清单",
                assignee="林川",
                due_date=None,
                citation_segment_ids=[101, 999],
            )
        ],
    )
    checkpointer = InMemorySaver()
    llm = _ScriptedPatchLLMProvider([add_with_deleted_snap])
    paused = await start_minutes_revision_graph(
        llm_provider=llm,
        checkpointer=checkpointer,
        thread_id=f"test-rev-no-snap-leak-{uuid4().hex}",
        meeting_meta=_sample_meta(),
        segments=_sample_segments(),
        base_draft=_sample_base_draft(),
        existing_snapshots=_sample_existing_snapshots(),
        instruction="新增灰度发布清单待办",
        max_retries=2,
    )
    assert len(llm.calls) == 3
    assert [c.segment_id for c in paused.preview.action_items[-1].citations] == [101]
    assert any("已自动清理 1 条无效原文引用" in msg for msg in paused.validation_warnings)

    # 2. update 另一条原本不含 999 的结论 dec_22222222 显式引用 999 -> 校验器拦截且合并阶段同样剥离
    cross_borrow_patch = MinutesRevisionPatchPayload(
        change_summary="尝试跨条目借用 999",
        key_decisions_ops=[
            KeyDecisionPatchOp(
                op="update",
                target_id="dec_22222222",
                text="更新结论二",
                citation_segment_ids=[101, 999],
            )
        ],
    )
    base = _sample_base_draft()
    seg_map = {str(seg["segment_id"]): seg for seg in _sample_segments()}
    snapshots = {str(k): v for k, v in _sample_existing_snapshots().items()}
    passed, has_struct_err, issues, _ = evaluate_revision_patch(
        base, cross_borrow_patch, seg_map, snapshots
    )
    assert passed is False
    assert has_struct_err is False
    assert any(item["code"] == "invalid_segment_id" for item in issues)
    preview, invalid_cnt, _ = apply_revision_patch(base, cross_borrow_patch, seg_map, snapshots)
    assert invalid_cnt == 1
    assert [c["segment_id"] for c in preview["overview"]["key_decisions"][1]["citations"]] == [101]


def test_async_postgres_saver_cross_restart_interrupt_recovery() -> None:
    """在独立 SelectorEventLoop 下验证真实 AsyncPostgresSaver 跨实例重启后按 thread_id 恢复 accept"""
    thread_id = f"test-pg-hitl-{uuid4().hex}"
    good_patch = MinutesRevisionPatchPayload(
        change_summary="更新总览摘要",
        summary_update="重启恢复验证后的最新会议摘要。",
    )

    async def _run_cross_restart_flow() -> None:
        # 模拟进程 1：启动 AsyncPostgresSaver 并执行至 interrupt() 挂起后关闭连接池
        mgr1 = MinutesCheckpointerManager(backend="postgres")
        cp1 = await mgr1.startup()
        try:
            paused = await start_minutes_revision_graph(
                llm_provider=_ScriptedPatchLLMProvider([good_patch]),
                checkpointer=cp1,
                thread_id=thread_id,
                meeting_meta=_sample_meta(),
                segments=_sample_segments(),
                base_draft=_sample_base_draft(),
                existing_snapshots=_sample_existing_snapshots(),
                instruction="更新摘要",
            )
            assert paused.preview.overview.summary == "重启恢复验证后的最新会议摘要。"
        finally:
            await mgr1.shutdown()

        # 模拟进程 2（重启后全新连接池与全新 Graph 实例）：按原 thread_id 恢复 Command(resume)
        mgr2 = MinutesCheckpointerManager(backend="postgres")
        cp2 = await mgr2.startup()
        try:
            assert await has_pending_revision_interrupt(checkpointer=cp2, thread_id=thread_id)
            resumed = await resume_minutes_revision_graph(
                checkpointer=cp2,
                thread_id=thread_id,
                decision="accept",
            )
            assert resumed.applied is True
            assert resumed.final_draft is not None
            assert resumed.final_draft.overview.summary == "重启恢复验证后的最新会议摘要。"
        finally:
            await cp2.adelete_thread(thread_id)
            await mgr2.shutdown()

    selector_loop_cls = getattr(asyncio, "SelectorEventLoop", None)
    if selector_loop_cls is not None:
        loop = selector_loop_cls()
        try:
            loop.run_until_complete(_run_cross_restart_flow())
        finally:
            loop.close()
    else:
        asyncio.run(_run_cross_restart_flow())


async def _record_stage(stages: list[MinutesRevisionStage], stage: MinutesRevisionStage) -> None:
    """记录阶段变更回调序列"""
    stages.append(stage)
