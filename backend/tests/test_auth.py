import pytest
from httpx import ASGITransport, AsyncClient

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app


@pytest.fixture
async def client():
    """提供带演示账号初始化的异步 FastAPI 测试客户端"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client


async def test_health_check(client: AsyncClient) -> None:
    """验证 /health 接口与数据库连通性"""
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_list_demo_users(client: AsyncClient) -> None:
    """验证内置演示账号列表接口"""
    response = await client.get("/api/v1/auth/demo-users")
    assert response.status_code == 200
    usernames = {item["username"] for item in response.json()}
    assert {"linchuan", "chenmo"}.issubset(usernames)


async def test_login_and_me_flow(client: AsyncClient) -> None:
    """验证登录签发 JWT、携带令牌访问 /me 与错误密码拦截"""
    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "linchuan", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"username": "linchuan", "password": "demo1234"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    assert login_res.json()["user"]["display_name"] == "林川"

    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["username"] == "linchuan"


async def test_me_requires_token(client: AsyncClient) -> None:
    """验证未携带认证令牌时访问 /me 返回 401"""
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401


async def test_demo_switch(client: AsyncClient) -> None:
    """验证演示账号快速切换接口"""
    switch_res = await client.post(
        "/api/v1/auth/demo-switch",
        json={"username": "chenmo"},
    )
    assert switch_res.status_code == 200
    data = switch_res.json()
    assert data["user"]["username"] == "chenmo"
    assert data["user"]["display_name"] == "陈默"

    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["display_name"] == "陈默"
