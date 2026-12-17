import asyncio
from datetime import datetime, timezone

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.core.checkpointer import MinutesCheckpointerManager, to_psycopg_conninfo
from app.core.config import Settings
from app.providers.llm import MockLLMProvider
from app.schemas.minutes import (
    MAX_REVISION_INSTRUCTION_LENGTH,
    MINUTES_REVISION_PATCH_JSON_SCHEMA,
    MeetingMinutesResponse,
    MinutesOverview,
    MinutesRevisionCreateRequest,
    MinutesRevisionPatchPayload,
)


def test_settings_checkpointer_backend_validation() -> None:
    """验证 MINUTES_CHECKPOINTER_BACKEND 配置归一化与非法值拦截"""
    default_cfg = Settings(_env_file=None)
    assert default_cfg.minutes_checkpointer_backend == "postgres"

    mem_cfg = Settings(_env_file=None, minutes_checkpointer_backend=" MEMORY ")
    assert mem_cfg.minutes_checkpointer_backend == "memory"

    with pytest.raises(ValidationError):
        Settings(_env_file=None, minutes_checkpointer_backend="sqlite")


def test_to_psycopg_conninfo_normalization() -> None:
    """验证 SQLAlchemy 异步连接串转换为 psycopg3 标准连接串"""
    assert (
        to_psycopg_conninfo("postgresql+asyncpg://meet:pwd@127.0.0.1:5432/meet")
        == "postgresql://meet:pwd@127.0.0.1:5432/meet"
    )
    assert (
        to_psycopg_conninfo("postgresql+psycopg://meet:pwd@127.0.0.1:5432/meet")
        == "postgresql://meet:pwd@127.0.0.1:5432/meet"
    )
    assert (
        to_psycopg_conninfo("postgres://meet:pwd@127.0.0.1:5432/meet")
        == "postgresql://meet:pwd@127.0.0.1:5432/meet"
    )


async def test_checkpointer_manager_memory_lifecycle_and_windows_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Checkpointer 内存模式生命周期与 Windows ProactorEventLoop 显式报错保护"""
    mem_manager = MinutesCheckpointerManager(backend="memory")
    # 内存模式支持测试场景未走 lifespan 时的惰性获取
    lazy_saver = mem_manager.get_checkpointer()
    assert isinstance(lazy_saver, InMemorySaver)
    started_saver = await mem_manager.startup()
    assert started_saver is lazy_saver
    await mem_manager.shutdown()

    pg_manager = MinutesCheckpointerManager(backend="postgres")
    with pytest.raises(RuntimeError, match="尚未初始化"):
        pg_manager.get_checkpointer()

    # 模拟 Windows ProactorEventLoop 检测
    class _FakeProactorLoop:
        """用于模拟 Windows ProactorEventLoop 的占位类"""

    monkeypatch.setattr(asyncio, "ProactorEventLoop", _FakeProactorLoop, raising=False)
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: _FakeProactorLoop())
    with pytest.raises(RuntimeError, match="ProactorEventLoop"):
        await pg_manager.startup()


def test_revision_schemas_strict_contract_and_backward_compat() -> None:
    """验证局部修订请求校验、strict JSON Schema 完整性及响应向后兼容"""
    req = MinutesRevisionCreateRequest(instruction="  精简第一分块  ")
    assert req.instruction == "精简第一分块"

    with pytest.raises(ValidationError):
        MinutesRevisionCreateRequest(instruction="   ")
    with pytest.raises(ValidationError):
        MinutesRevisionCreateRequest(instruction="a" * (MAX_REVISION_INSTRUCTION_LENGTH + 1))

    # 校验 strict JSON Schema 的顶层与所有子对象均关闭 additionalProperties 且全字段 required
    assert MINUTES_REVISION_PATCH_JSON_SCHEMA["additionalProperties"] is False
    assert set(MINUTES_REVISION_PATCH_JSON_SCHEMA["required"]) == set(
        MINUTES_REVISION_PATCH_JSON_SCHEMA["properties"].keys()
    )
    for field_name in ("key_decisions_ops", "sections_ops", "action_items_ops"):
        item_schema = MINUTES_REVISION_PATCH_JSON_SCHEMA["properties"][field_name]["items"]
        assert item_schema["additionalProperties"] is False
        assert set(item_schema["required"]) == set(item_schema["properties"].keys())

    now = datetime.now(timezone.utc)
    resp = MeetingMinutesResponse(
        id=1,
        meeting_id=2,
        status="draft",
        source_material_ids=[],
        overview=MinutesOverview(summary="摘要", key_decisions=[]),
        sections=[],
        action_items=[],
        created_at=now,
        updated_at=now,
    )
    assert resp.active_revision is None


async def test_mock_llm_provider_generate_minutes_revision_patch() -> None:
    """验证 MockLLMProvider 按上下文 ID 生成确定性局部修订 Patch"""
    provider = MockLLMProvider()
    prompt = (
        "=== 当前纪要草稿 ===\n"
        '{"sections": [{"id": "sec_11112222"}], "action_items": [{"id": "act_aaaa1111"}, {"id": "act_bbbb2222"}]}\n'
        "=== 会议原始资料 ===\n"
        "[S101 | 00:05 | 林川] 需要补充上线前回归检查。\n"
        "=== 用户修订指令 ===\n"
        "新增一条上线前回归检查待办"
    )
    patch = await provider.generate_minutes_revision_patch("sys", prompt)
    assert isinstance(patch, MinutesRevisionPatchPayload)
    assert len(patch.action_items_ops) == 1
    assert patch.action_items_ops[0].op == "add"
    assert patch.action_items_ops[0].citation_segment_ids == [101]

    patch_del = await provider.generate_minutes_revision_patch(
        "sys",
        prompt.replace("新增一条上线前回归检查待办", "删除最后一条待办"),
    )
    assert len(patch_del.action_items_ops) == 1
    assert patch_del.action_items_ops[0].op == "delete"
    assert patch_del.action_items_ops[0].target_id == "act_bbbb2222"


def test_alembic_env_excludes_langgraph_checkpointer_tables() -> None:
    """验证 P1-05：Alembic include_name 明确排除 LangGraph 自主管理的 4 张检查点表"""
    from pathlib import Path

    env_path = Path(__file__).resolve().parents[1] / "alembic" / "env.py"
    source = env_path.read_text(encoding="utf-8")
    assert "include_name" in source
    for table_name in (
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    ):
        assert table_name in source
