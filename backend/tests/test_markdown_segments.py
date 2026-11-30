from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.providers.storage import LocalStorageProvider, get_storage_provider


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_markdown_upload_auto_parses_segments_and_rejects_transcribe(
    tmp_path: Path,
) -> None:
    """验证上传 Markdown 自动同步切分写入片段，且不允许对其发起音视频转写"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "Markdown 自动解析测试"},
            )
            meeting_id = meeting_res.json()["id"]

            try:
                md_bytes = (
                    "# 议程概览\n确认 Q4 上线节点\n\n## 风险清单\n支付联调需提前锁定\n"
                ).encode("utf-8")
                up_md = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("notes.md", md_bytes, "text/markdown")},
                )
                assert up_md.status_code == 201
                md_item = up_md.json()
                assert md_item["segment_count"] == 2
                assert md_item["transcription_status"] == "none"

                # 列表中也反映 segment_count
                mat_list = (
                    await client.get(f"/api/v1/meetings/{meeting_id}/materials", headers=lin_headers)
                ).json()
                assert mat_list[0]["segment_count"] == 2

                # 片段接口返回解析结果
                segs = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/materials/{md_item['id']}/segments",
                        headers=lin_headers,
                    )
                ).json()
                assert len(segs) == 2
                assert segs[0]["source_type"] == "markdown"
                assert segs[0]["heading"] == "议程概览"
                assert segs[0]["text"] == "确认 Q4 上线节点"
                assert segs[1]["heading"] == "议程概览 > 风险清单"
                assert segs[1]["text"] == "支付联调需提前锁定"

                # 对 Markdown 发起转写返回 422
                bad_trans = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{md_item['id']}/transcribe",
                    headers=lin_headers,
                )
                assert bad_trans.status_code == 422
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
