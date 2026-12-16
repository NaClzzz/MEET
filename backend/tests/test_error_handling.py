from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.errors import AppError
from app.core.seed import seed_demo_users
from app.main import app, fastapi_app
from app.providers.embedding import EmbeddingProvider, get_embedding_provider


async def _login_headers(client: AsyncClient, username: str = "linchuan") -> dict[str, str]:
    """登录演示账号并返回 Bearer 鉴权请求头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _assert_error_envelope(
    res,
    *,
    expected_status: int,
    expected_code: str,
    expect_fields: bool = False,
) -> dict:
    """断言响应严格符合纯净错误信封 {code, message, fields, request_id} 且无 detail"""
    assert res.status_code == expected_status
    body = res.json()
    assert set(body.keys()) == {"code", "message", "fields", "request_id"}
    assert "detail" not in body
    assert body["code"] == expected_code
    assert isinstance(body["message"], str) and body["message"].strip()
    assert isinstance(body["request_id"], str) and body["request_id"].strip()
    assert res.headers.get("X-Request-Id") == body["request_id"]
    if expect_fields:
        assert isinstance(body["fields"], list) and len(body["fields"]) >= 1
        for item in body["fields"]:
            assert set(item.keys()) == {"field", "message"}
            assert isinstance(item["field"], str) and item["field"]
            assert isinstance(item["message"], str) and item["message"]
    else:
        assert body["fields"] is None
    return body


class _RawSecretFailingEmbeddingProvider:
    """模拟抛出包含敏感密钥与内部堆栈文本的 Embedding 提供器"""

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """抛出含敏感信息的底层 SDK 异常用于验证脱敏"""
        raise RuntimeError("Upstream SDK error: api_key=sk-secret-leak-9999 at internal://10.0.0.8")


async def test_unified_error_envelope_across_status_codes_and_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """覆盖 400/401/403/404/405/413/422/502 标准错误信封、协议头保留与 X-Request-Id 透传"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    origin = settings.cors_origins[0]

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        # 1. 合法入站 X-Request-Id 透传，非法入站被重新生成
        res_401 = await client.get(
            "/api/v1/meetings",
            headers={"Origin": origin, "X-Request-Id": "trace-ok_01.a"},
        )
        body_401 = _assert_error_envelope(res_401, expected_status=401, expected_code="UNAUTHORIZED")
        assert body_401["request_id"] == "trace-ok_01.a"
        assert res_401.headers.get("WWW-Authenticate") == "Bearer"
        assert res_401.headers.get("Access-Control-Allow-Origin") == origin
        assert "X-Request-Id" in (res_401.headers.get("Access-Control-Expose-Headers") or "")

        res_bad_rid = await client.get(
            "/api/v1/meetings",
            headers={"X-Request-Id": "bad id with spaces / <script>"},
        )
        body_bad_rid = _assert_error_envelope(
            res_bad_rid, expected_status=401, expected_code="UNAUTHORIZED"
        )
        assert body_bad_rid["request_id"].startswith("req_")

        # 2. 400 演示账号无效
        res_400 = await client.post("/api/v1/auth/demo-switch", json={"username": "not_demo"})
        _assert_error_envelope(res_400, expected_status=400, expected_code="BAD_REQUEST")

        # 3. 405 保留 Allow 头
        res_405 = await client.delete("/api/v1/auth/demo-users")
        _assert_error_envelope(res_405, expected_status=405, expected_code="METHOD_NOT_ALLOWED")
        assert res_405.headers.get("Allow")

        headers = await _login_headers(client, "linchuan")

        # 4. 404 不存在资源
        res_404 = await client.get("/api/v1/meetings/99999999", headers=headers)
        _assert_error_envelope(res_404, expected_status=404, expected_code="NOT_FOUND")

        # 5. 403 资料票据类型不匹配（使用登录 JWT 访问 content 接口）
        login_token = headers["Authorization"].split(" ", 1)[1]
        res_403 = await client.get(f"/api/v1/materials/1/content?token={login_token}")
        _assert_error_envelope(res_403, expected_status=403, expected_code="FORBIDDEN")

        # 6. 422 嵌套字段路径归一化与 Schema 约束收紧（MeetingUpdate 显式 null + 待办 64 字符上限）
        res_422_meeting = await client.post(
            "/api/v1/meetings",
            headers=headers,
            json={"title": "   "},
        )
        body_422 = _assert_error_envelope(
            res_422_meeting,
            expected_status=422,
            expected_code="VALIDATION_ERROR",
            expect_fields=True,
        )
        assert body_422["fields"][0]["field"] == "title"
        assert "不能为空" in body_422["fields"][0]["message"]

        res_422_action = await client.post(
            "/api/v1/action-items",
            headers=headers,
            json={"meeting_id": 1, "title": "测试待办", "assignee": "a" * 65},
        )
        body_422_act = _assert_error_envelope(
            res_422_action,
            expected_status=422,
            expected_code="VALIDATION_ERROR",
            expect_fields=True,
        )
        assert body_422_act["fields"][0]["field"] == "assignee"
        assert "64" in body_422_act["fields"][0]["message"]

        created = await client.post(
            "/api/v1/meetings",
            headers=headers,
            json={"title": "错误信封校验会议"},
        )
        assert created.status_code == 201
        meeting_id = created.json()["id"]

        try:
            res_null_patch = await client.patch(
                f"/api/v1/meetings/{meeting_id}",
                headers=headers,
                json={"host": None},
            )
            _assert_error_envelope(
                res_null_patch,
                expected_status=422,
                expected_code="VALIDATION_ERROR",
                expect_fields=True,
            )

            res_422_nested = await client.put(
                f"/api/v1/meetings/{meeting_id}/minutes",
                headers=headers,
                json={
                    "overview": {"summary": "摘要", "key_decisions": []},
                    "sections": [{"title": "主题一", "overview": "", "detail": "   "}],
                    "action_items": [],
                },
            )
            body_nested = _assert_error_envelope(
                res_422_nested,
                expected_status=422,
                expected_code="VALIDATION_ERROR",
                expect_fields=True,
            )
            assert body_nested["fields"][0]["field"] == "sections.0.detail"

            # 7. 普通 JSON chunked 请求体超限穿过 FastAPI 解析仍稳定返回 413（非 400）
            monkeypatch.setattr(settings, "max_request_body_bytes", 64)

            async def _chunked_json() -> AsyncIterator[bytes]:
                yield b'{"title": "'
                yield b"x" * 120
                yield b'"}'

            res_413_chunked = await client.post(
                "/api/v1/meetings",
                headers={
                    **headers,
                    "Origin": origin,
                    "Content-Type": "application/json",
                },
                content=_chunked_json(),
            )
            _assert_error_envelope(
                res_413_chunked,
                expected_status=413,
                expected_code="PAYLOAD_TOO_LARGE",
            )
            assert res_413_chunked.headers.get("Access-Control-Allow-Origin") == origin
            assert "X-Request-Id" in (
                res_413_chunked.headers.get("Access-Control-Expose-Headers") or ""
            )
        finally:
            monkeypatch.undo()
            await client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)


async def test_unhandled_500_carries_cors_and_request_id_and_sanitizes_details() -> None:
    """验证未捕获 500 经外层纯 ASGI 包装仍返回脱敏 JSON、CORS 头与一致 X-Request-Id"""
    origin = settings.cors_origins[0]
    probe_path = "/api/v1/_test_unhandled_500_probe"
    app_error_path = "/api/v1/_test_app_error_probe"

    async def _boom() -> dict[str, str]:
        raise RuntimeError("SECRET_DB_PASSWORD=super-secret-value")

    async def _custom_app_error() -> dict[str, str]:
        raise AppError(
            status_code=409,
            code="MINUTES_GENERATING",
            message="纪要正在生成中，请勿重复提交",
        )

    fastapi_app.add_api_route(probe_path, _boom, methods=["GET"])
    fastapi_app.add_api_route(app_error_path, _custom_app_error, methods=["GET"])
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            res_500 = await client.get(
                probe_path,
                headers={"Origin": origin, "X-Request-Id": "req-500-trace"},
            )
            body_500 = _assert_error_envelope(
                res_500,
                expected_status=500,
                expected_code="INTERNAL_ERROR",
            )
            assert body_500["request_id"] == "req-500-trace"
            assert "super-secret-value" not in body_500["message"]
            assert res_500.headers.get("Access-Control-Allow-Origin") == origin
            assert "X-Request-Id" in (res_500.headers.get("Access-Control-Expose-Headers") or "")

            res_409 = await client.get(app_error_path, headers={"Origin": origin})
            body_409 = _assert_error_envelope(
                res_409,
                expected_status=409,
                expected_code="MINUTES_GENERATING",
            )
            assert body_409["message"] == "纪要正在生成中，请勿重复提交"
    finally:
        fastapi_app.router.routes = [
            route
            for route in fastapi_app.router.routes
            if getattr(route, "path", None) not in {probe_path, app_error_path}
        ]


async def test_upstream_embedding_sdk_error_is_sanitized_to_502(tmp_path) -> None:
    """验证 chat_service 兜底捕获任意上游 Embedding SDK 异常并脱敏返回 502"""
    from app.providers.embedding import MockEmbeddingProvider
    from app.providers.llm import MockLLMProvider
    from app.providers.storage import LocalStorageProvider, get_storage_provider
    from app.providers.llm import get_llm_provider

    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider()
    meeting_id: int | None = None
    headers: dict[str, str] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = await _login_headers(client, "linchuan")
            created = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "上游异常脱敏测试会议"},
            )
            assert created.status_code == 201
            meeting_id = created.json()["id"]

            up = await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=headers,
                files={"file": ("note.md", b"# Topic\nBody content.", "text/markdown")},
            )
            assert up.status_code == 201
            assert (
                await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate", headers=headers
                )
            ).status_code == 202
            assert (
                await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive", headers=headers
                )
            ).status_code == 200

            app.dependency_overrides[get_embedding_provider] = (
                lambda: _RawSecretFailingEmbeddingProvider()
            )
            res_502 = await client.post(
                "/api/v1/chat/stream",
                headers=headers,
                json={"query": "测试上游异常脱敏", "meeting_ids": [meeting_id]},
            )
            body_502 = _assert_error_envelope(
                res_502, expected_status=502, expected_code="BAD_GATEWAY"
            )
            assert "sk-secret-leak" not in body_502["message"]
            assert "10.0.0.8" not in body_502["message"]
    finally:
        if meeting_id is not None and headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()


async def test_generated_action_item_meta_clamped_and_legacy_oversize_archive_returns_422(
    tmp_path,
) -> None:
    """验证 AI 生成的超长待办元信息自动截断至 64 字符，历史超长草稿直接归档返回 422 而非 500"""
    from sqlalchemy import select

    from app.models.meeting_minutes import MeetingMinutes
    from app.providers.embedding import MockEmbeddingProvider
    from app.providers.llm import MockLLMProvider, get_llm_provider
    from app.providers.storage import LocalStorageProvider, get_storage_provider
    from app.schemas.minutes import (
        GeneratedActionItem,
        GeneratedMinutesOverview,
        GeneratedMinutesPayload,
        attach_stable_ids,
    )

    payload = GeneratedMinutesPayload(
        overview=GeneratedMinutesOverview(summary="测试摘要", key_decisions=[]),
        sections=[],
        action_items=[
            GeneratedActionItem(
                title="跟进发布",
                assignee="张" * 80,
                due_date="2026年底前完成所有回归验收并确认上线" * 5,
                citation_segment_ids=[],
            )
        ],
    )
    _, _, items, _ = attach_stable_ids(payload, {})
    assert len(items) == 1
    assert items[0].assignee is not None and len(items[0].assignee) == 64
    assert items[0].due_date is not None and len(items[0].due_date) == 64

    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider()

    meeting_id: int | None = None
    headers: dict[str, str] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = await _login_headers(client, "linchuan")
            created = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "历史超长待办归档校验测试"},
            )
            assert created.status_code == 201
            meeting_id = created.json()["id"]

            assert (
                await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=headers,
                    files={"file": ("doc.md", b"# Topic\nSome text.", "text/markdown")},
                )
            ).status_code == 201
            assert (
                await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate", headers=headers
                )
            ).status_code == 202

            # 注入历史超长草稿，验证直接归档返回 422 VALIDATION_ERROR 而非 500
            async with async_session_factory() as session:
                row = await session.scalar(
                    select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
                )
                assert row is not None
                row.action_items_draft = [
                    {
                        "id": "act_legacy01",
                        "title": "历史待办",
                        "assignee": "超长负责人" * 20,
                        "due_date": None,
                        "citations": [],
                    }
                ]
                await session.commit()

            res_422 = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/archive",
                headers=headers,
            )
            body_422 = _assert_error_envelope(
                res_422,
                expected_status=422,
                expected_code="VALIDATION_ERROR",
                expect_fields=True,
            )
            assert "64" in body_422["message"]
    finally:
        if meeting_id is not None and headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()
