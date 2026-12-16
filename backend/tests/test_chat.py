import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.database import async_session_factory, engine
from app.core.seed import seed_demo_users
from app.main import app
from app.providers.asr import MockASRProvider, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import LLMError, MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider


def _parse_sse_events(raw_body: str) -> list[tuple[str, dict]]:
    """解析标准 SSE 响应文本为 (event_name, json_payload) 列表"""
    events: list[tuple[str, dict]] = []
    normalized = raw_body.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        cleaned = block.strip()
        if not cleaned:
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in cleaned.split("\n"):
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _create_meeting_with_minutes(
    client: AsyncClient,
    headers: dict[str, str],
    title: str,
    host: str,
    markdown_body: str,
    *,
    archive: bool,
) -> int:
    """辅助创建会议、上传 Markdown 并生成纪要（可选同步归档），返回会议 ID"""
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

    if archive:
        archive_res = await client.post(
            f"/api/v1/meetings/{meeting_id}/minutes/archive",
            headers=headers,
        )
        assert archive_res.status_code == 200

    return meeting_id


class _SpyLLMProvider(MockLLMProvider):
    """记录最近一次流式调用参数并支持模拟中途失败的测试用 LLM 提供器"""

    def __init__(self, *, fail_mid_stream: bool = False) -> None:
        self.calls: list[tuple[list[dict[str, str]], bool | None]] = []
        self.fail_mid_stream = fail_mid_stream

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[str]:
        """记录入参并按配置产出流式文本或抛出模拟上游异常"""
        self.calls.append((messages, enable_thinking))
        if self.fail_mid_stream:
            yield "部分回答..."
            raise LLMError("模拟上游模型超时")
        async for piece in super().stream_chat_completion(
            messages=messages,
            enable_thinking=enable_thinking,
        ):
            yield piece


async def test_rag_chat_scopes_sse_stream_isolation_and_error_handling(tmp_path: Path) -> None:
    """端到端验证已归档会议范围查询、pgvector 范围过滤、SSE 流式事件、多轮截断、空兜底与异常事件"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    spy_llm = _SpyLLMProvider()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: spy_llm
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)

    created_meetings: list[tuple[dict[str, str], int]] = []
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            # 1. 未认证请求均返回 401
            unauth_meetings = await client.get("/api/v1/chat/meetings")
            assert unauth_meetings.status_code == 401
            unauth_stream = await client.post("/api/v1/chat/stream", json={"query": "测试"})
            assert unauth_stream.status_code == 401

            lin_headers = await _login_headers(client, "linchuan")
            chen_headers = await _login_headers(client, "chenmo")

            # 创建测试数据：linchuan 两场已归档 + 一场草稿；chenmo 一场已归档
            m1_id = await _create_meeting_with_minutes(
                client,
                lin_headers,
                title="RAG 对话测试会议 Alpha",
                host="林川",
                markdown_body="# 架构评审\n决定使用 pgvector 1024 维余弦检索并采用 FastAPI SSE 流式输出。",
                archive=True,
            )
            created_meetings.append((lin_headers, m1_id))

            m2_id = await _create_meeting_with_minutes(
                client,
                lin_headers,
                title="RAG 对话测试会议 Beta",
                host="林川",
                markdown_body="# 发布计划\n下周三完成压测并上线演示环境。",
                archive=True,
            )
            created_meetings.append((lin_headers, m2_id))

            draft_id = await _create_meeting_with_minutes(
                client,
                lin_headers,
                title="未归档草稿会议 Gamma",
                host="林川",
                markdown_body="# 临时草稿\n尚未归档的内容。",
                archive=False,
            )
            created_meetings.append((lin_headers, draft_id))

            chen_m_id = await _create_meeting_with_minutes(
                client,
                chen_headers,
                title="陈默的私有归档会议",
                host="陈默",
                markdown_body="# 私有议题\n仅陈默可见的内部结论。",
                archive=True,
            )
            created_meetings.append((chen_headers, chen_m_id))

            # 2. 已归档会议范围查询：只返回当前用户已归档会议，排除草稿与他人会议
            scopes_res = await client.get("/api/v1/chat/meetings", headers=lin_headers)
            assert scopes_res.status_code == 200
            scopes = scopes_res.json()
            scope_map = {item["id"]: item for item in scopes}
            assert m1_id in scope_map
            assert m2_id in scope_map
            assert draft_id not in scope_map
            assert chen_m_id not in scope_map
            assert scope_map[m1_id]["title"] == "RAG 对话测试会议 Alpha"
            assert scope_map[m1_id]["host"] == "林川"
            assert scope_map[m1_id]["chunk_count"] >= 1
            assert scope_map[m1_id]["archived_at"] is not None

            # 3. 空白提问与非法历史角色返回 422
            blank_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "   \n  "},
            )
            assert blank_res.status_code == 422

            bad_role_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={
                    "query": "总结结论",
                    "history": [{"role": "system", "content": "越权指令"}],
                },
            )
            assert bad_role_res.status_code == 422

            # 4. 跨用户或不存在的 meeting_ids 在开启流之前返回 404
            cross_user_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "查陈默会议", "meeting_ids": [chen_m_id]},
            )
            assert cross_user_res.status_code == 404

            missing_meeting_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "查不存在会议", "meeting_ids": [99999999]},
            )
            assert missing_meeting_res.status_code == 404

            # 5. 指定单场会议范围检索 + SSE 流式事件顺序与内容验证
            stream_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={
                    "query": "Alpha 会议确定了什么技术方案？",
                    "meeting_ids": [m1_id, m1_id],
                },
            )
            assert stream_res.status_code == 200
            assert "text/event-stream" in stream_res.headers["content-type"]
            assert "no-cache" in stream_res.headers["cache-control"]

            events = _parse_sse_events(stream_res.text)
            assert len(events) >= 3
            assert events[0][0] == "sources"
            source_items = events[0][1]["items"]
            assert len(source_items) >= 1
            assert all(item["meeting_id"] == m1_id for item in source_items)
            assert all(item["meeting_title"] == "RAG 对话测试会议 Alpha" for item in source_items)
            assert all(0.0 <= item["score"] <= 1.0 for item in source_items)
            assert all(bool(item["snippet"]) for item in source_items)

            delta_events = [payload["content"] for name, payload in events if name == "delta"]
            assert len(delta_events) >= 2
            full_answer = "".join(delta_events)
            assert "Alpha" in full_answer
            assert events[-1][0] == "done"

            # 校验对话调用默认关闭思考模式
            assert len(spy_llm.calls) == 1
            _, passed_thinking = spy_llm.calls[-1]
            assert passed_thinking is False

            # 6. 多轮上下文透传与 12 条截断验证
            long_history = [
                {"role": "user" if i % 2 == 0 else "assistant", "content": f"历史消息-{i}"}
                for i in range(16)
            ]
            history_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={
                    "query": "接着上一轮继续说明",
                    "meeting_ids": [m1_id],
                    "history": long_history,
                },
            )
            assert history_res.status_code == 200
            history_events = _parse_sse_events(history_res.text)
            assert history_events[-1][0] == "done"
            sent_messages, _ = spy_llm.calls[-1]
            # 1 条 system + 最近 12 条 history + 1 条当前 user = 14 条
            assert len(sent_messages) == 14
            assert sent_messages[1]["content"] == "历史消息-4"
            assert sent_messages[-2]["content"] == "历史消息-15"
            assert sent_messages[-1]["content"] == "接着上一轮继续说明"

            # 7. 所选会议未归档（无切片）时直接 SSE 兜底，不调用 LLM
            calls_before_empty = len(spy_llm.calls)
            empty_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "草稿会议讲了什么", "meeting_ids": [draft_id]},
            )
            assert empty_res.status_code == 200
            empty_events = _parse_sse_events(empty_res.text)
            assert empty_events[0] == ("sources", {"items": []})
            assert empty_events[1][0] == "delta"
            assert "未检索到相关会议资料" in empty_events[1][1]["content"]
            assert empty_events[-1] == ("done", {})
            assert len(spy_llm.calls) == calls_before_empty

            # 8. 上游模型流式异常时优雅推送 error 事件
            spy_llm.fail_mid_stream = True
            err_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "触发流式报错", "meeting_ids": [m1_id]},
            )
            assert err_res.status_code == 200
            err_events = _parse_sse_events(err_res.text)
            assert err_events[0][0] == "sources"
            assert err_events[-1][0] == "error"
            err_payload = err_events[-1][1]
            assert err_payload["code"] == "LLM_STREAM_ERROR"
            assert "超时" in err_payload["message"]
            assert "模拟上游模型超时" not in err_payload["message"]
            assert err_payload["request_id"] == err_res.headers["X-Request-Id"]
            assert not any(name == "done" for name, _ in err_events)
            spy_llm.fail_mid_stream = False

            # 9. 解除归档后立即移出已归档会议范围列表
            unarchive_res = await client.post(
                f"/api/v1/meetings/{m1_id}/minutes/unarchive",
                headers=lin_headers,
            )
            assert unarchive_res.status_code == 200
            scopes_after_unarchive = await client.get("/api/v1/chat/meetings", headers=lin_headers)
            assert scopes_after_unarchive.status_code == 200
            remaining_scope_ids = {item["id"] for item in scopes_after_unarchive.json()}
            assert m1_id not in remaining_scope_ids
            assert m2_id in remaining_scope_ids
    finally:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as cleanup_client:
            for headers, meeting_id in created_meetings:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()


class _ChatPoolSpyEmbeddingProvider(MockEmbeddingProvider):
    """在问答向量化阶段校验连接池已归还并支持模拟超时的测试提供器"""

    def __init__(self, *, delay_seconds: float = 0.0) -> None:
        super().__init__(dimensions=1024)
        self.delay_seconds = delay_seconds
        self.checkedout_during_embed: list[int] = []

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """记录外部 Embedding 等待时的连接池借出数并按需延迟"""
        self.checkedout_during_embed.append(engine.pool.checkedout())
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        return await super().embed_texts(texts)


async def test_chat_releases_db_connection_during_embedding_and_handles_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证问答调用外部 Embedding 前释放数据库连接，且超时在开启 SSE 流前返回 504"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    spy_embedding = _ChatPoolSpyEmbeddingProvider()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: spy_embedding

    meeting_id: int | None = None
    lin_headers: dict[str, str] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_id = await _create_meeting_with_minutes(
                client,
                lin_headers,
                title="问答连接释放测试会议",
                host="林川",
                markdown_body="# 连接池优化\n等待外部向量化接口前先关闭读事务。",
                archive=True,
            )

            # 1. 正常提问时，等待 Embedding 期间数据库连接池借出数为 0
            spy_embedding.checkedout_during_embed.clear()
            ok_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "连接池怎么优化？", "meeting_ids": [meeting_id]},
            )
            assert ok_res.status_code == 200
            assert spy_embedding.checkedout_during_embed == [0]
            events = _parse_sse_events(ok_res.text)
            assert events[-1][0] == "done"

            # 2. 提问向量化超时在进入 SSE 流之前返回 JSON 504
            spy_embedding.delay_seconds = 0.25
            monkeypatch.setattr(settings, "chat_embedding_timeout_seconds", 0.05)
            timeout_res = await client.post(
                "/api/v1/chat/stream",
                headers=lin_headers,
                json={"query": "触发超时", "meeting_ids": [meeting_id]},
            )
            assert timeout_res.status_code == 504
            timeout_body = timeout_res.json()
            assert "detail" not in timeout_body
            assert timeout_body["code"] == "GATEWAY_TIMEOUT"
            assert "超时" in timeout_body["message"]
            assert timeout_body["request_id"] == timeout_res.headers["X-Request-Id"]
    finally:
        if meeting_id is not None and lin_headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
        app.dependency_overrides.clear()
