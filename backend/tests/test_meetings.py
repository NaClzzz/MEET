import pytest
from httpx import ASGITransport, AsyncClient

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def client():
    """提供带演示账号初始化的异步测试客户端"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client


async def test_meetings_requires_auth(client: AsyncClient) -> None:
    """验证未认证请求访问会议接口返回 401"""
    res = await client.get("/api/v1/meetings")
    assert res.status_code == 401


async def test_meetings_crud_and_search(client: AsyncClient) -> None:
    """验证会议创建、关键词筛选、详情编辑与删除闭环"""
    headers = await _login_headers(client, "linchuan")

    create_res = await client.post(
        "/api/v1/meetings",
        headers=headers,
        json={
            "title": "Q4 Launch Sync",
            "host": "林川",
            "participants": "林川、陈默",
            "agenda": "对齐上线清单",
        },
    )
    assert create_res.status_code == 201
    meeting = create_res.json()
    meeting_id = meeting["id"]
    assert meeting["title"] == "Q4 Launch Sync"
    assert meeting["material_count"] == 0

    try:
        list_res = await client.get("/api/v1/meetings", headers=headers, params={"q": "launch"})
        assert list_res.status_code == 200
        ids = [item["id"] for item in list_res.json()]
        assert meeting_id in ids

        patch_res = await client.patch(
            f"/api/v1/meetings/{meeting_id}",
            headers=headers,
            json={
                "title": "Q4 发布评审会",
                "start_time": "2026-12-01T10:00:00Z",
                "end_time": "2026-12-01T11:00:00Z",
            },
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["title"] == "Q4 发布评审会"

        detail_res = await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)
        assert detail_res.status_code == 200
        assert detail_res.json()["agenda"] == "对齐上线清单"
    finally:
        del_res = await client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        assert del_res.status_code == 204

    after_del = await client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)
    assert after_del.status_code == 404


async def test_meetings_validation_and_user_isolation(client: AsyncClient) -> None:
    """验证主题非空/时间顺序校验 422 及跨用户隔离返回 404"""
    lin_headers = await _login_headers(client, "linchuan")
    chen_headers = await _login_headers(client, "chenmo")

    blank_res = await client.post(
        "/api/v1/meetings",
        headers=lin_headers,
        json={"title": "   "},
    )
    assert blank_res.status_code == 422

    bad_time_res = await client.post(
        "/api/v1/meetings",
        headers=lin_headers,
        json={
            "title": "时间倒挂会议",
            "start_time": "2026-12-01T12:00:00Z",
            "end_time": "2026-12-01T11:00:00Z",
        },
    )
    assert bad_time_res.status_code == 422

    created = await client.post(
        "/api/v1/meetings",
        headers=lin_headers,
        json={
            "title": "林川私有会议",
            "start_time": "2026-12-01T10:00:00Z",
            "end_time": "2026-12-01T11:00:00Z",
        },
    )
    assert created.status_code == 201
    meeting_id = created.json()["id"]

    try:
        bad_patch = await client.patch(
            f"/api/v1/meetings/{meeting_id}",
            headers=lin_headers,
            json={"end_time": "2026-12-01T09:00:00Z"},
        )
        assert bad_patch.status_code == 422

        chen_list = await client.get("/api/v1/meetings", headers=chen_headers)
        assert chen_list.status_code == 200
        assert all(item["id"] != meeting_id for item in chen_list.json())

        assert (await client.get(f"/api/v1/meetings/{meeting_id}", headers=chen_headers)).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/meetings/{meeting_id}",
                headers=chen_headers,
                json={"title": "越权修改"},
            )
        ).status_code == 404
        assert (await client.delete(f"/api/v1/meetings/{meeting_id}", headers=chen_headers)).status_code == 404
    finally:
        await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
