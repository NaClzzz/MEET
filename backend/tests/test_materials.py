from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.providers.storage import LocalStorageProvider, get_storage_provider


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
async def client_with_tmp_storage(tmp_path: Path):
    """提供使用临时存储目录的异步测试客户端"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as async_client:
            yield async_client, tmp_path
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)


async def test_materials_upload_list_preview_download_delete(
    client_with_tmp_storage: tuple[AsyncClient, Path],
) -> None:
    """验证资料上传、列表展示、短效票据 Range 预览、下载、删除与级联清理"""
    client, tmp_path = client_with_tmp_storage
    lin_headers = await _login_headers(client, "linchuan")
    chen_headers = await _login_headers(client, "chenmo")

    meeting_res = await client.post(
        "/api/v1/meetings",
        headers=lin_headers,
        json={"title": "资料测试会议"},
    )
    assert meeting_res.status_code == 201
    meeting_id = meeting_res.json()["id"]

    try:
        # 1. 上传音频与 Markdown 成功
        audio_bytes = b"0123456789abcdef"
        up_audio = await client.post(
            f"/api/v1/meetings/{meeting_id}/materials",
            headers=lin_headers,
            files={"file": ("录音.mp3", audio_bytes, "audio/mpeg")},
        )
        assert up_audio.status_code == 201
        audio_item = up_audio.json()
        assert audio_item["material_type"] == "audio"
        assert audio_item["uploader_name"] == "林川"

        up_md = await client.post(
            f"/api/v1/meetings/{meeting_id}/materials",
            headers=lin_headers,
            files={"file": ("议程.md", b"# Meeting\n\n- item 1", "text/markdown")},
        )
        assert up_md.status_code == 201
        md_item = up_md.json()
        assert md_item["material_type"] == "markdown"

        # 2. 上传不支持的扩展名返回 422
        bad_ext = await client.post(
            f"/api/v1/meetings/{meeting_id}/materials",
            headers=lin_headers,
            files={"file": ("payload.exe", b"mz", "application/octet-stream")},
        )
        assert bad_ext.status_code == 422

        # 3. 列表包含两份资料
        list_res = await client.get(f"/api/v1/meetings/{meeting_id}/materials", headers=lin_headers)
        assert list_res.status_code == 200
        assert len(list_res.json()) == 2

        # 4. 签发短效访问票据并测试 Range 与附件下载
        token_res = await client.post(
            f"/api/v1/materials/{audio_item['id']}/access-token",
            headers=lin_headers,
        )
        assert token_res.status_code == 200
        token_data = token_res.json()
        assert token_data["expires_in"] > 0

        range_res = await client.get(
            token_data["content_url"],
            headers={"Range": "bytes=0-4"},
        )
        assert range_res.status_code == 206
        assert range_res.content == b"01234"

        dl_res = await client.get(f"{token_data['content_url']}&download=true")
        assert dl_res.status_code == 200
        assert "attachment; filename*=UTF-8''" in dl_res.headers.get("content-disposition", "")
        assert dl_res.content == audio_bytes

        # 5. 短效票据跨资料访问被拒（403）且不能用于 /auth/me（401）
        cross_material_res = await client.get(
            f"/api/v1/materials/{md_item['id']}/content",
            params={"token": token_data["token"]},
        )
        assert cross_material_res.status_code == 403

        auth_me_res = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token_data['token']}"},
        )
        assert auth_me_res.status_code == 401

        # 6. 跨用户（陈默）访问/上传/签发/删除全部返回 404
        assert (
            await client.get(f"/api/v1/meetings/{meeting_id}/materials", headers=chen_headers)
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=chen_headers,
                files={"file": ("hack.md", b"# hack", "text/markdown")},
            )
        ).status_code == 404
        assert (
            await client.post(
                f"/api/v1/materials/{md_item['id']}/access-token",
                headers=chen_headers,
            )
        ).status_code == 404
        assert (
            await client.delete(
                f"/api/v1/meetings/{meeting_id}/materials/{md_item['id']}",
                headers=chen_headers,
            )
        ).status_code == 404

        # 7. 删除单个资料（md_item）后磁盘文件数由 2 降为 1
        files_before = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert len(files_before) == 2

        del_md = await client.delete(
            f"/api/v1/meetings/{meeting_id}/materials/{md_item['id']}",
            headers=lin_headers,
        )
        assert del_md.status_code == 204
        files_after_one = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert len(files_after_one) == 1
    finally:
        # 8. 删除会议时级联删除剩余资料并清理底层磁盘文件
        await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)

    files_after_meeting_del = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files_after_meeting_del == []


async def test_material_upload_oversize_returns_413(
    client_with_tmp_storage: tuple[AsyncClient, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证上传超出体积上限时返回 413 且不残留磁盘文件"""
    client, tmp_path = client_with_tmp_storage
    monkeypatch.setattr(settings, "max_markdown_upload_bytes", 16)

    lin_headers = await _login_headers(client, "linchuan")
    meeting_res = await client.post(
        "/api/v1/meetings",
        headers=lin_headers,
        json={"title": "超限测试会议"},
    )
    assert meeting_res.status_code == 201
    meeting_id = meeting_res.json()["id"]

    try:
        res = await client.post(
            f"/api/v1/meetings/{meeting_id}/materials",
            headers=lin_headers,
            files={"file": ("oversize.md", b"a" * 32, "text/markdown")},
        )
        assert res.status_code == 413
        assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    finally:
        await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
