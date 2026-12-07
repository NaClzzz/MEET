from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.providers.asr import MockASRProvider, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _create_and_archive_meeting(
    client: AsyncClient,
    headers: dict[str, str],
    title: str,
    host: str,
    markdown_body: str,
) -> int:
    """辅助创建会议、上传 Markdown、生成并归档纪要，返回会议 ID"""
    meeting_res = await client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": title, "host": host},
    )
    assert meeting_res.status_code == 201
    meeting_id = meeting_res.json()["id"]

    upload_res = await client.post(
        f"/api/v1/meetings/{meeting_id}/materials",
        headers=headers,
        files={"file": ("notes.md", markdown_body.encode("utf-8"), "text/markdown")},
    )
    assert upload_res.status_code == 201

    gen_res = await client.post(
        f"/api/v1/meetings/{meeting_id}/minutes/generate",
        headers=headers,
    )
    assert gen_res.status_code == 202

    archive_res = await client.post(
        f"/api/v1/meetings/{meeting_id}/minutes/archive",
        headers=headers,
    )
    assert archive_res.status_code == 200
    return meeting_id


async def test_action_items_grouped_overview_toggle_and_isolation(tmp_path: Path) -> None:
    """验证跨会议待办分组查询、状态勾选切换、非法状态校验、取消归档同步与用户隔离"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)

    created_meeting_ids: list[tuple[dict[str, str], int]] = []
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            chen_headers = await _login_headers(client, "chenmo")

            # 创建并归档两场属于 linchuan 的会议
            m1_id = await _create_and_archive_meeting(
                client,
                lin_headers,
                title="待办总览测试会议 A",
                host="林川",
                markdown_body="# 议题 A\n完成接口联调与评审。",
            )
            created_meeting_ids.append((lin_headers, m1_id))

            m2_id = await _create_and_archive_meeting(
                client,
                lin_headers,
                title="待办总览测试会议 B",
                host="林川",
                markdown_body="# 议题 B\n梳理上线检查清单。",
            )
            created_meeting_ids.append((lin_headers, m2_id))

            # 1. 按会议分组查询，两场会议均在结果中且各含归档待办
            list_res = await client.get("/api/v1/action-items", headers=lin_headers)
            assert list_res.status_code == 200
            groups = list_res.json()
            group_map = {g["meeting_id"]: g for g in groups}
            assert m1_id in group_map
            assert m2_id in group_map
            assert group_map[m1_id]["meeting_title"] == "待办总览测试会议 A"
            assert group_map[m1_id]["meeting_host"] == "林川"
            assert len(group_map[m1_id]["items"]) >= 1
            first_item = group_map[m1_id]["items"][0]
            assert first_item["status"] == "pending"

            # 2. 切换待办为 completed 并验证持久化，再切回 pending
            toggle_res = await client.patch(
                f"/api/v1/action-items/{first_item['id']}",
                headers=lin_headers,
                json={"status": "completed"},
            )
            assert toggle_res.status_code == 200
            assert toggle_res.json()["status"] == "completed"

            after_res = await client.get("/api/v1/action-items", headers=lin_headers)
            assert after_res.status_code == 200
            updated_group = {g["meeting_id"]: g for g in after_res.json()}[m1_id]
            updated_item = next(i for i in updated_group["items"] if i["id"] == first_item["id"])
            assert updated_item["status"] == "completed"

            revert_res = await client.patch(
                f"/api/v1/action-items/{first_item['id']}",
                headers=lin_headers,
                json={"status": "pending"},
            )
            assert revert_res.status_code == 200
            assert revert_res.json()["status"] == "pending"

            # 3. 非法状态返回 422；不存在 ID 返回 404
            bad_status_res = await client.patch(
                f"/api/v1/action-items/{first_item['id']}",
                headers=lin_headers,
                json={"status": "invalid"},
            )
            assert bad_status_res.status_code == 422

            not_found_res = await client.patch(
                "/api/v1/action-items/99999999",
                headers=lin_headers,
                json={"status": "completed"},
            )
            assert not_found_res.status_code == 404

            # 4. 新增待办并同步到会议纪要，支持跨用户隔离与空白校验
            create_res = await client.post(
                "/api/v1/action-items",
                headers=lin_headers,
                json={
                    "meeting_id": m1_id,
                    "title": "补充压测报告",
                    "assignee": "陈默",
                    "due_date": "本周五",
                },
            )
            assert create_res.status_code == 201
            created_item = create_res.json()
            assert created_item["title"] == "补充压测报告"
            assert created_item["assignee"] == "陈默"
            assert created_item["due_date"] == "本周五"
            assert created_item["status"] == "pending"
            assert created_item["client_item_id"].startswith("act_")

            # 会议纪要接口应同步包含新增待办
            minutes_after_create = await client.get(
                f"/api/v1/meetings/{m1_id}/minutes",
                headers=lin_headers,
            )
            assert minutes_after_create.status_code == 200
            minutes_item_ids = {
                item["id"] for item in minutes_after_create.json()["action_items"]
            }
            assert created_item["client_item_id"] in minutes_item_ids

            # 空白标题返回 422
            blank_create_res = await client.post(
                "/api/v1/action-items",
                headers=lin_headers,
                json={"meeting_id": m1_id, "title": "   "},
            )
            assert blank_create_res.status_code == 422

            # 5. 跨用户隔离：chenmo 看不到 linchuan 的待办，新增/修改/删除均返回 404
            chen_list_res = await client.get("/api/v1/action-items", headers=chen_headers)
            assert chen_list_res.status_code == 200
            chen_meeting_ids = {g["meeting_id"] for g in chen_list_res.json()}
            assert m1_id not in chen_meeting_ids
            assert m2_id not in chen_meeting_ids

            cross_create_res = await client.post(
                "/api/v1/action-items",
                headers=chen_headers,
                json={"meeting_id": m1_id, "title": "越权新增"},
            )
            assert cross_create_res.status_code == 404

            cross_patch_res = await client.patch(
                f"/api/v1/action-items/{first_item['id']}",
                headers=chen_headers,
                json={"status": "completed"},
            )
            assert cross_patch_res.status_code == 404

            cross_delete_res = await client.delete(
                f"/api/v1/action-items/{created_item['id']}",
                headers=chen_headers,
            )
            assert cross_delete_res.status_code == 404

            # 6. 删除新增待办并同步从总览和会议纪要移除
            delete_res = await client.delete(
                f"/api/v1/action-items/{created_item['id']}",
                headers=lin_headers,
            )
            assert delete_res.status_code == 204

            minutes_after_delete = await client.get(
                f"/api/v1/meetings/{m1_id}/minutes",
                headers=lin_headers,
            )
            assert minutes_after_delete.status_code == 200
            minutes_item_ids_after_delete = {
                item["id"] for item in minutes_after_delete.json()["action_items"]
            }
            assert created_item["client_item_id"] not in minutes_item_ids_after_delete

            # 7. 解除归档后，该会议待办从总览中消失，且非归档会议不允许直接新增待办
            unarchive_res = await client.post(
                f"/api/v1/meetings/{m1_id}/minutes/unarchive",
                headers=lin_headers,
            )
            assert unarchive_res.status_code == 200
            after_unarchive_res = await client.get("/api/v1/action-items", headers=lin_headers)
            assert after_unarchive_res.status_code == 200
            remaining_ids = {g["meeting_id"] for g in after_unarchive_res.json()}
            assert m1_id not in remaining_ids
            assert m2_id in remaining_ids

            draft_create_res = await client.post(
                "/api/v1/action-items",
                headers=lin_headers,
                json={"meeting_id": m1_id, "title": "草稿态新增"},
            )
            assert draft_create_res.status_code == 409
    finally:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as cleanup_client:
            for headers, meeting_id in created_meeting_ids:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()
