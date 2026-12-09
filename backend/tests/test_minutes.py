from collections.abc import AsyncIterator
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.meeting_minutes import MeetingMinutes
from app.providers.asr import MockASRProvider, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import LLMError, LLMProvider, MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider
from app.schemas.minutes import GeneratedMinutesPayload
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
                assert set(draft["source_material_ids"]) == {audio_id, md_id}
                assert draft["overview"]["summary"]
                assert len(draft["sections"]) >= 1
                assert all(s["id"].startswith("sec_") for s in draft["sections"])
                assert all(a["id"].startswith("act_") for a in draft["action_items"])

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
                assert edited["overview"]["key_decisions"] == ["保留结论一"]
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
                assert "重启" in (after_recover["error_message"] or "")
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_llm_provider, None)
        app.dependency_overrides.pop(get_embedding_provider, None)
