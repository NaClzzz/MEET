import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.core.seed import seed_demo_users
from app.main import app
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.meeting_minutes import MeetingMinutes
from app.providers.asr import MockASRProvider, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import LLMError, LLMProvider, MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider
from app.schemas.minutes import (
    GeneratedMinutesPayload,
    MinutesRevisionPatchPayload,
    SemanticReviewPayload,
)
from app.services.minutes_service import recover_interrupted_minutes


class _FailingLLMProvider(LLMProvider):
    """始终抛出可读异常的测试用 LLM 提供器"""

    async def generate_structured_minutes(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> GeneratedMinutesPayload:
        """抛出模拟超时异常"""
        _ = (system_prompt, user_prompt)
        raise LLMError("模拟百炼 LLM 调用超时")

    async def review_minutes_semantics(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> SemanticReviewPayload:
        """语义审阅接口同样抛出模拟超时异常"""
        _ = (system_prompt, user_prompt)
        raise LLMError("模拟百炼 LLM 调用超时")

    async def generate_minutes_revision_patch(
        self,
        system_prompt: str,
        user_prompt: str,
    ) -> MinutesRevisionPatchPayload:
        """局部修订接口同样抛出模拟超时异常"""
        _ = (system_prompt, user_prompt)
        raise LLMError("模拟百炼 LLM 调用超时")

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """流式对话接口同样抛出模拟超时异常"""
        _ = (messages, enable_thinking)
        raise LLMError("模拟百炼 LLM 调用超时")
        yield ""


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_minutes_full_lifecycle_archive_set_null_and_isolation(tmp_path: Path) -> None:
    """验证纪要空态、生成、编辑校验、分离归档、删资料置空保留、解除归档与跨用户 404 隔离"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            chen_headers = await _login_headers(client, "chenmo")

            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "纪要归档全链路测试", "host": "林川", "participants": "林川, 陈默"},
            )
            assert meeting_res.status_code == 201
            meeting_id = meeting_res.json()["id"]

            try:
                # 1. 空态查询返回 200 null；无已就绪资料发起生成返回 422
                empty_res = await client.get(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                )
                assert empty_res.status_code == 200
                assert empty_res.json() is None

                no_mat_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                )
                assert no_mat_res.status_code == 422

                # 上传一份未转写音频与一份 Markdown
                up_audio = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("voice.mp3", b"audio-bytes", "audio/mpeg")},
                )
                audio_id = up_audio.json()["id"]

                md_content = "# 架构决策\n采用分离式待办与向量知识库设计。\n\n# 后续排期\n陈默本周五完成联调。\n"
                up_md = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("notes.md", md_content.encode("utf-8"), "text/markdown")},
                )
                md_id = up_md.json()["id"]

                # 选择未转写音频发起生成 -> 422
                unready_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                    json={"material_ids": [audio_id]},
                )
                assert unready_res.status_code == 422

                # 完成音视频转写，让两份资料均就绪
                trans_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert trans_res.status_code == 202

                # 2. 默认汇总全部已就绪资料生成纪要 -> 202，后台执行完成后为 draft
                gen_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                    json={},
                )
                assert gen_res.status_code == 202

                draft_res = await client.get(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                )
                assert draft_res.status_code == 200
                draft = draft_res.json()
                assert draft["status"] == "draft"
                assert draft["generation_stage"] == "COMPLETED"
                assert draft["quality_report"]["outcome"] == "COMPLETED_PASSED"
                assert draft["quality_report"]["critic_passed"] is True
                assert set(draft["source_material_ids"]) == {audio_id, md_id}
                assert draft["overview"]["summary"]
                assert len(draft["overview"]["key_decisions"]) >= 1
                assert all(
                    d["id"].startswith("dec_") and len(d["citations"]) >= 1
                    for d in draft["overview"]["key_decisions"]
                )
                assert len(draft["sections"]) >= 1
                assert all(
                    s["id"].startswith("sec_") and len(s["citations"]) >= 1
                    for s in draft["sections"]
                )
                assert all(
                    a["id"].startswith("act_") and len(a["citations"]) >= 1
                    for a in draft["action_items"]
                )

                # 3. 草稿编辑校验与保存（过滤空白结论、增删待办、非法输入 422）
                bad_put = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": {"summary": "   ", "key_decisions": []},
                        "sections": [],
                        "action_items": [],
                    },
                )
                assert bad_put.status_code == 422

                edited_res = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": {
                            "summary": "人工润色后的会议摘要",
                            "key_decisions": ["保留结论一", "   ", ""],
                        },
                        "sections": [
                            {
                                "id": draft["sections"][0]["id"],
                                "title": "修订后议题标题",
                                "overview": "修订后速览",
                                "detail": "修订后的详细讨论内容。",
                            }
                        ],
                        "action_items": [
                            {"title": "新增待办：核对归档向量", "assignee": "林川", "due_date": "2026-12-15"},
                        ],
                    },
                )
                assert edited_res.status_code == 200
                edited = edited_res.json()
                assert edited["overview"]["summary"] == "人工润色后的会议摘要"
                assert [d["text"] for d in edited["overview"]["key_decisions"]] == ["保留结论一"]
                assert len(edited["action_items"]) == 1
                assert edited["action_items"][0]["id"].startswith("act_")

                # 4. 同步一键归档 -> 200，验证待办表与向量库分离入库
                arch_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert arch_res.status_code == 200
                archived = arch_res.json()
                assert archived["status"] == "archived"
                assert archived["archived_at"] is not None

                async with async_session_factory() as session:
                    action_rows = (
                        await session.scalars(
                            select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                        )
                    ).all()
                    chunk_rows = (
                        await session.scalars(
                            select(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id)
                        )
                    ).all()
                    assert len(action_rows) == 1
                    assert action_rows[0].title == "新增待办：核对归档向量"
                    assert action_rows[0].status == "pending"
                    assert len(chunk_rows) >= 4
                    source_types = {c.source_type for c in chunk_rows}
                    assert source_types == {"minutes", "transcript", "markdown"}
                    # 待办绝不写入向量库
                    assert all("新增待办：核对归档向量" not in c.content for c in chunk_rows)
                    assert all(len(c.embedding) == 1024 for c in chunk_rows)

                # 已归档状态下直接编辑或重复归档均返回 409
                assert (
                    await client.put(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=lin_headers,
                        json={
                            "overview": {"summary": "尝试改已归档", "key_decisions": []},
                            "sections": [],
                            "action_items": [],
                        },
                    )
                ).status_code == 409
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/archive",
                        headers=lin_headers,
                    )
                ).status_code == 409

                # 5. 删除已参与归档的 Markdown 原资料 -> knowledge_chunks 保留且 material_id 置空
                del_md = await client.delete(
                    f"/api/v1/meetings/{meeting_id}/materials/{md_id}",
                    headers=lin_headers,
                )
                assert del_md.status_code == 204

                async with async_session_factory() as session:
                    md_chunks = (
                        await session.scalars(
                            select(KnowledgeChunk).where(
                                KnowledgeChunk.meeting_id == meeting_id,
                                KnowledgeChunk.source_type == "markdown",
                            )
                        )
                    ).all()
                    assert len(md_chunks) >= 1
                    assert all(c.material_id is None for c in md_chunks)

                # 6. 解除归档 -> 清空 action_items 与 knowledge_chunks 并退回 draft
                unarch_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/unarchive",
                    headers=lin_headers,
                )
                assert unarch_res.status_code == 200
                assert unarch_res.json()["status"] == "draft"
                assert unarch_res.json()["archived_at"] is None

                async with async_session_factory() as session:
                    assert (
                        await session.scalars(
                            select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                        )
                    ).all() == []
                    assert (
                        await session.scalars(
                            select(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id)
                        )
                    ).all() == []

                # 7. 草稿再次归档时原 Markdown 已被删除 -> 自动跳过缺失资料并平滑归档成功
                rearch_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert rearch_res.status_code == 200
                assert rearch_res.json()["status"] == "archived"

                # 8. 跨用户所有纪要接口统一返回 404
                assert (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=chen_headers)
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/generate",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.put(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=chen_headers,
                        json={
                            "overview": {"summary": "越权修改", "key_decisions": []},
                            "sections": [],
                            "action_items": [],
                        },
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/archive",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/unarchive",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.delete(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=chen_headers,
                    )
                ).status_code == 404

                # 9. 删除纪要清理待办与知识切片
                del_min = await client.delete(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                )
                assert del_min.status_code == 204
                assert (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json() is None

                async with async_session_factory() as session:
                    assert (
                        await session.scalars(
                            select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                        )
                    ).all() == []
                    assert (
                        await session.scalars(
                            select(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id)
                        )
                    ).all() == []
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_asr_provider, None)
        app.dependency_overrides.pop(get_llm_provider, None)
        app.dependency_overrides.pop(get_embedding_provider, None)


async def test_regenerate_clears_archive_immediately_and_recovers_interrupted(
    tmp_path: Path,
) -> None:
    """验证覆盖重生成已归档纪要时受理即清旧归档、失败可读落库、并发 409 与重启收敛"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "重生成与中断恢复测试"},
            )
            meeting_id = meeting_res.json()["id"]

            try:
                up_md = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("doc.md", b"# Topic\nSome discussion points.", "text/markdown")},
                )
                md_id = up_md.json()["id"]

                # 先生成并归档
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/generate",
                        headers=lin_headers,
                        json={"material_ids": [md_id]},
                    )
                ).status_code == 202
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/archive",
                        headers=lin_headers,
                    )
                ).status_code == 200

                # 切换失败 LLM 后触发覆盖重生成 -> 受理即清空旧归档，后台失败置为 failed
                app.dependency_overrides[get_llm_provider] = lambda: _FailingLLMProvider()
                regen_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                    json={"material_ids": [md_id]},
                )
                assert regen_res.status_code == 202

                failed_data = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json()
                assert failed_data["status"] == "failed"
                assert failed_data["generation_stage"] == "FAILED"
                assert failed_data["quality_report"] is None
                assert "超时" in (failed_data["error_message"] or "")
                assert failed_data["archived_at"] is None

                # 旧归档待办与向量切片已被清空（严格维护不变量）
                async with async_session_factory() as session:
                    assert (
                        await session.scalars(
                            select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                        )
                    ).all() == []
                    assert (
                        await session.scalars(
                            select(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id)
                        )
                    ).all() == []

                # 模拟遗留 generating 状态 -> 并发生成/编辑/删除均 409，随后重启收敛为 failed
                async with async_session_factory() as session:
                    row = await session.scalar(
                        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
                    )
                    assert row is not None
                    row.status = "generating"
                    await session.commit()

                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/generate",
                        headers=lin_headers,
                    )
                ).status_code == 409
                assert (
                    await client.delete(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=lin_headers,
                    )
                ).status_code == 409

                async with async_session_factory() as session:
                    recovered = await recover_interrupted_minutes(session)
                    assert recovered >= 1

                after_recover = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json()
                assert after_recover["status"] == "failed"
                assert after_recover["generation_stage"] == "FAILED"
                assert "重启" in (after_recover["error_message"] or "")
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_llm_provider, None)
        app.dependency_overrides.pop(get_embedding_provider, None)


class _PoolInspectingEmbeddingProvider(MockEmbeddingProvider):
    """在向量化调用期间检查连接池占用并可模拟慢响应或并发修改的测试提供器"""

    def __init__(
        self,
        *,
        delay_seconds: float = 0.0,
        on_embed=None,
    ) -> None:
        super().__init__(dimensions=1024)
        self.delay_seconds = delay_seconds
        self.on_embed = on_embed
        self.checkedout_during_embed: list[int] = []

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """记录外部 Embedding 等待时的连接池借出数并按配置延迟或执行回调"""
        self.checkedout_during_embed.append(engine.pool.checkedout())
        if self.on_embed is not None:
            await self.on_embed()
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        return await super().embed_texts(texts)


async def test_archive_releases_db_connection_and_enforces_timeout_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证归档调用 Embedding 前释放数据库连接、超时返回 504 不提交、并发编辑返回 409"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    spy_embedding = _PoolInspectingEmbeddingProvider()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: spy_embedding

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "归档事务与超时测试"},
            )
            assert meeting_res.status_code == 201
            meeting_id = meeting_res.json()["id"]

            try:
                up_md = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("doc.md", b"# Topic\nSome points.", "text/markdown")},
                )
                assert up_md.status_code == 201

                gen_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                )
                assert gen_res.status_code == 202

                # 1. 向量化超时返回 504，且不落库归档，后续重试可正常归档（不会 409）
                spy_embedding.delay_seconds = 0.25
                monkeypatch.setattr(settings, "archive_embedding_timeout_seconds", 0.05)
                timeout_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert timeout_res.status_code == 504
                assert spy_embedding.checkedout_during_embed == [0]

                after_timeout = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json()
                assert after_timeout["status"] == "draft"

                # 2. 归档向量化期间若草稿被并发修改，最终提交检测版本冲突并返回 409
                spy_embedding.delay_seconds = 0.0
                monkeypatch.setattr(settings, "archive_embedding_timeout_seconds", 5.0)

                async def _concurrent_edit() -> None:
                    edit_res = await client.put(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=lin_headers,
                        json={
                            "overview": {"summary": "并发修订后的摘要", "key_decisions": []},
                            "sections": after_timeout["sections"],
                            "action_items": after_timeout["action_items"],
                        },
                    )
                    assert edit_res.status_code == 200

                spy_embedding.on_embed = _concurrent_edit
                conflict_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert conflict_res.status_code == 409
                conflict_body = conflict_res.json()
                assert "detail" not in conflict_body
                assert conflict_body["code"] == "CONFLICT"
                assert "已变更" in conflict_body["message"]
                assert conflict_body["request_id"] == conflict_res.headers["X-Request-Id"]

                # 3. 无并发冲突时正常归档成功，且等待 Embedding 期间连接池借出数始终为 0
                spy_embedding.on_embed = None
                spy_embedding.checkedout_during_embed.clear()
                ok_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert ok_res.status_code == 200
                assert ok_res.json()["status"] == "archived"
                assert spy_embedding.checkedout_during_embed == [0]
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_llm_provider, None)
        app.dependency_overrides.pop(get_embedding_provider, None)


async def test_minutes_citations_edit_filtering_deleted_snapshot_and_legacy_compat(
    tmp_path: Path,
) -> None:
    """验证草稿编辑移除引用、过滤伪造引用、删资料保留引用快照以及历史 list[str] 兼容读取归档"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "引用快照与历史兼容测试", "host": "林川"},
            )
            assert meeting_res.status_code == 201
            meeting_id = meeting_res.json()["id"]

            try:
                up_md = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={
                        "file": (
                            "spec.md",
                            b"# One\nFirst paragraph.\n\n# Two\nSecond paragraph.\n",
                            "text/markdown",
                        )
                    },
                )
                assert up_md.status_code == 201
                md_id = up_md.json()["id"]

                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/generate",
                        headers=lin_headers,
                    )
                ).status_code == 202

                draft = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json()
                assert draft["generation_stage"] == "COMPLETED"
                orig_cite = draft["overview"]["key_decisions"][0]["citations"][0]
                assert orig_cite["filename"] == "spec.md"

                # 1. 编辑：保留合法引用、移除分块引用、夹带伪造 segment_id=999999 -> 伪造被服务端过滤
                fake_cite = {
                    **orig_cite,
                    "segment_id": 999999,
                    "filename": "fake.md",
                    "quote": "伪造片段",
                }
                put_res = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": {
                            "summary": draft["overview"]["summary"],
                            "key_decisions": [
                                {
                                    "id": draft["overview"]["key_decisions"][0]["id"],
                                    "text": "保留并过滤伪造引用",
                                    "citations": [orig_cite, fake_cite],
                                }
                            ],
                        },
                        "sections": [
                            {
                                **{k: v for k, v in draft["sections"][0].items() if k != "citations"},
                                "citations": [],
                            }
                        ],
                        "action_items": draft["action_items"],
                    },
                )
                assert put_res.status_code == 200
                edited = put_res.json()
                assert [
                    c["segment_id"] for c in edited["overview"]["key_decisions"][0]["citations"]
                ] == [orig_cite["segment_id"]]
                assert edited["sections"][0]["citations"] == []
                assert draft["quality_report"]["stale_after_edit"] is False
                assert edited["quality_report"]["stale_after_edit"] is True

                # 2. 删除原 Markdown 资料后查询与再次编辑 -> 原引用快照保留不报错
                assert (
                    await client.delete(
                        f"/api/v1/meetings/{meeting_id}/materials/{md_id}",
                        headers=lin_headers,
                    )
                ).status_code == 204

                after_del = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers)
                ).json()
                kept_cite = after_del["overview"]["key_decisions"][0]["citations"][0]
                assert kept_cite["segment_id"] == orig_cite["segment_id"]
                assert kept_cite["filename"] == "spec.md"

                re_put = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": after_del["overview"],
                        "sections": after_del["sections"],
                        "action_items": after_del["action_items"],
                    },
                )
                assert re_put.status_code == 200
                assert (
                    re_put.json()["overview"]["key_decisions"][0]["citations"][0]["segment_id"]
                    == orig_cite["segment_id"]
                )

                # 3. 直接在数据库中构造旧版 list[str] key_decisions & 无 citations & NULL 新列 -> 读取与归档兼容
                async with async_session_factory() as session:
                    row = await session.scalar(
                        select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
                    )
                    assert row is not None
                    row.key_decisions = ["历史纯字符串结论一", "历史纯字符串结论二"]
                    row.sections = [
                        {"id": "sec_old", "title": "旧分块", "overview": "旧速览", "detail": "旧详情"}
                    ]
                    row.action_items_draft = [
                        {"id": "act_old", "title": "旧待办", "assignee": None, "due_date": None}
                    ]
                    row.generation_stage = None
                    row.quality_report = None
                    await session.commit()

                legacy_get = await client.get(
                    f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers
                )
                assert legacy_get.status_code == 200
                legacy_data = legacy_get.json()
                assert [d["text"] for d in legacy_data["overview"]["key_decisions"]] == [
                    "历史纯字符串结论一",
                    "历史纯字符串结论二",
                ]
                assert all(d["citations"] == [] for d in legacy_data["overview"]["key_decisions"])
                assert legacy_data["sections"][0]["citations"] == []
                assert legacy_data["action_items"][0]["citations"] == []
                assert legacy_data["generation_stage"] is None
                assert legacy_data["quality_report"] is None

                legacy_archive = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert legacy_archive.status_code == 200
                assert legacy_archive.json()["status"] == "archived"
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_llm_provider, None)
        app.dependency_overrides.pop(get_embedding_provider, None)
