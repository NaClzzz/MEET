import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.core.checkpointer import get_minutes_checkpointer
from app.core.database import async_session_factory, engine
from app.core.seed import seed_demo_users
from app.main import app
from app.models.meeting_minutes import MeetingMinutes
from app.models.minutes_revision import MinutesRevision
from app.providers.asr import MockASRProvider, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider
from app.services.minutes_service import recover_interrupted_minutes


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """通过演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _wait_for_minutes_status(
    client: AsyncClient,
    headers: dict[str, str],
    meeting_id: int,
    target_status: str,
) -> dict:
    """短轮询等待纪要进入指定状态"""
    for _ in range(40):
        res = await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=headers)
        assert res.status_code == 200
        body = res.json()
        if body is not None and body["status"] == target_status:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待纪要进入 {target_status} 超时")


async def _wait_for_revision_status(
    client: AsyncClient,
    headers: dict[str, str],
    meeting_id: int,
    target_status: str,
) -> dict:
    """短轮询等待纪要活跃修订进入指定状态"""
    for _ in range(40):
        res = await client.get(f"/api/v1/meetings/{meeting_id}/minutes", headers=headers)
        assert res.status_code == 200
        body = res.json()
        rev = body.get("active_revision") if body else None
        if rev is not None and rev["status"] == target_status:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待局部修订进入 {target_status} 超时")


async def _prepare_draft_meeting(
    client: AsyncClient,
    headers: dict[str, str],
    title: str,
) -> tuple[int, dict]:
    """创建会议、上传 Markdown 资料并生成待修订草稿纪要"""
    meeting_res = await client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": title, "host": "林川", "participants": "林川, 陈默"},
    )
    assert meeting_res.status_code == 201
    meeting_id = meeting_res.json()["id"]

    md_content = (
        "# 架构评审\n\n"
        "讨论纪要局部修订功能，采用独立修订图与 Postgres Checkpointer。\n\n"
        "# 行动计划\n\n"
        "林川负责完成后端修订接口，陈默负责前端原地 Diff 视图。\n"
    ).encode("utf-8")
    upload_res = await client.post(
        f"/api/v1/meetings/{meeting_id}/materials",
        headers=headers,
        files={"file": ("notes.md", md_content, "text/markdown")},
    )
    assert upload_res.status_code == 201

    gen_res = await client.post(
        f"/api/v1/meetings/{meeting_id}/minutes/generate",
        headers=headers,
        json={},
    )
    assert gen_res.status_code == 202
    draft = await _wait_for_minutes_status(client, headers, meeting_id, "draft")
    return meeting_id, draft


async def test_minutes_revision_full_hitl_lifecycle_mutex_and_isolation(tmp_path: Path) -> None:
    """验证局部修订 202 异步挂起、编辑/归档/并发互斥 409、reject 还原、accept 落库与跨用户 404"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    checkpointer = InMemorySaver()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)
    app.dependency_overrides[get_minutes_checkpointer] = lambda: checkpointer

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            lin_headers = await _login_headers(client, "linchuan")
            chen_headers = await _login_headers(client, "chenmo")
            meeting_id, draft = await _prepare_draft_meeting(client, lin_headers, "局部修订全链路")
            original_updated_at = draft["updated_at"]
            original_action_count = len(draft["action_items"])

            try:
                # 1. 发起局部修订（新增待办）
                rev_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "新增一条上线前回归检查待办"},
                )
                assert rev_res.status_code == 202
                pending_body = await _wait_for_revision_status(
                    client, lin_headers, meeting_id, "awaiting_confirmation"
                )
                active = pending_body["active_revision"]
                assert active is not None
                revision_id = active["revision_id"]
                # 挂起期间原草稿正文与 updated_at 必须原样不动
                assert pending_body["updated_at"] == original_updated_at
                assert len(pending_body["action_items"]) == original_action_count
                assert len(active["preview"]["action_items"]) == original_action_count + 1

                # 2. 活跃修订期间：并发新修订 / 人工编辑 / 一键归档均返回 409
                dup_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "再来一条修订"},
                )
                assert dup_res.status_code == 409

                edit_res = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": pending_body["overview"],
                        "sections": pending_body["sections"],
                        "action_items": pending_body["action_items"],
                    },
                )
                assert edit_res.status_code == 409

                archive_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert archive_res.status_code == 409

                # 3. 跨用户隔离：陈默无权发起/应用/放弃林川的修订
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                        headers=chen_headers,
                        json={"instruction": "越权修改"},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/accept",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/reject",
                        headers=chen_headers,
                    )
                ).status_code == 404

                # 4. 放弃提案：恢复纯净草稿、原草稿不变，且 Checkpointer 线程已被清理
                rej_thread_id = active["thread_id"]
                assert rej_thread_id in checkpointer.storage
                rej_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/reject",
                    headers=lin_headers,
                )
                assert rej_res.status_code == 200
                rej_body = rej_res.json()
                assert rej_body["active_revision"] is None
                assert rej_body["updated_at"] == original_updated_at
                assert len(rej_body["action_items"]) == original_action_count
                assert rej_thread_id not in checkpointer.storage

                # 5. 再次发起修订并应用变更 -> 原子落库 + 清理线程 + 双标签页旧 base_updated_at 编辑返回 409
                rev2_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "新增一条回归验证待办"},
                )
                assert rev2_res.status_code == 202
                pending2 = await _wait_for_revision_status(
                    client, lin_headers, meeting_id, "awaiting_confirmation"
                )
                rev2_id = pending2["active_revision"]["revision_id"]
                rev2_thread_id = pending2["active_revision"]["thread_id"]
                assert rev2_thread_id in checkpointer.storage

                acc_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{rev2_id}/accept",
                    headers=lin_headers,
                )
                assert acc_res.status_code == 200
                acc_body = acc_res.json()
                assert acc_body["active_revision"] is None
                assert len(acc_body["action_items"]) == original_action_count + 1
                assert acc_body["quality_report"]["stale_after_edit"] is True
                assert rev2_thread_id not in checkpointer.storage

                # 模拟标签页 A 拿着旧 V1 的 base_updated_at 提交人工编辑 -> 返回 409 防止静默覆盖 AI 修订
                stale_edit_res = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": draft["overview"],
                        "sections": draft["sections"],
                        "action_items": draft["action_items"],
                        "base_updated_at": original_updated_at,
                    },
                )
                assert stale_edit_res.status_code == 409

                # 携带最新 base_updated_at 的编辑正常通过
                fresh_edit_res = await client.put(
                    f"/api/v1/meetings/{meeting_id}/minutes",
                    headers=lin_headers,
                    json={
                        "overview": acc_body["overview"],
                        "sections": acc_body["sections"],
                        "action_items": acc_body["action_items"],
                        "base_updated_at": acc_body["updated_at"],
                    },
                )
                assert fresh_edit_res.status_code == 200

                arch_ok = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/archive",
                    headers=lin_headers,
                )
                assert arch_ok.status_code == 200
                assert arch_ok.json()["status"] == "archived"

                # 已归档状态下拒绝发起局部修订
                arch_rev = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "尝试修改已归档纪要"},
                )
                assert arch_rev.status_code == 409
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_minutes_revision_concurrency_regenerate_conflict_and_cold_recovery(
    tmp_path: Path,
) -> None:
    """验证并发发起互斥、running/awaiting_confirmation 重生成与删除规则、基线冲突、checkpoint 降级与冷启动恢复"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    checkpointer = InMemorySaver()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: MockEmbeddingProvider(dimensions=1024)
    app.dependency_overrides[get_minutes_checkpointer] = lambda: checkpointer

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_id, draft = await _prepare_draft_meeting(client, lin_headers, "并发与恢复测试")
            minutes_id = draft["id"]

            try:
                # 1. 并发同时发起 2 次局部修订：仅 1 次返回 202，另 1 次严格返回 409
                r1, r2 = await asyncio.gather(
                    client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                        headers=lin_headers,
                        json={"instruction": "新增并发测试待办 A"},
                    ),
                    client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                        headers=lin_headers,
                        json={"instruction": "新增并发测试待办 B"},
                    ),
                )
                assert sorted([r1.status_code, r2.status_code]) == [202, 409]
                pending = await _wait_for_revision_status(
                    client, lin_headers, meeting_id, "awaiting_confirmation"
                )
                old_rev_id = pending["active_revision"]["revision_id"]
                old_thread_id = pending["active_revision"]["thread_id"]
                assert old_thread_id in checkpointer.storage

                # 2. awaiting_confirmation 期间允许覆盖重新生成，并将旧提案置为 superseded 同时清理检查点
                regen = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/generate",
                    headers=lin_headers,
                    json={},
                )
                assert regen.status_code == 202
                assert old_thread_id not in checkpointer.storage
                await _wait_for_minutes_status(client, lin_headers, meeting_id, "draft")

                async with async_session_factory() as db:
                    old_rev = await db.scalar(
                        select(MinutesRevision).where(MinutesRevision.revision_id == old_rev_id)
                    )
                    assert old_rev is not None
                    assert old_rev.status == "superseded"

                # 旧提案已 superseded，不能再 accept
                stale_accept = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{old_rev_id}/accept",
                    headers=lin_headers,
                )
                assert stale_accept.status_code == 409

                # 3. 发起新修订并验证冷启动恢复：awaiting_confirmation 保留；running 收敛为 failed
                rev_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "新增待办检验冷启动保留"},
                )
                assert rev_res.status_code == 202
                pending2 = await _wait_for_revision_status(
                    client, lin_headers, meeting_id, "awaiting_confirmation"
                )
                keep_rev_id = pending2["active_revision"]["revision_id"]

                async with async_session_factory() as db:
                    await recover_interrupted_minutes(db)
                    kept = await db.scalar(
                        select(MinutesRevision).where(MinutesRevision.revision_id == keep_rev_id)
                    )
                    assert kept is not None
                    assert kept.status == "awaiting_confirmation"

                # 4. 模拟草稿基线被修改 -> accept 返回 409
                async with async_session_factory() as db:
                    m = await db.scalar(
                        select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
                    )
                    assert m is not None
                    original_ts = m.updated_at
                    m.updated_at = original_ts + timedelta(seconds=5)
                    await db.commit()

                conflict_acc = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{keep_rev_id}/accept",
                    headers=lin_headers,
                )
                assert conflict_acc.status_code == 409

                # 还原时间戳并模拟 checkpointer 清空（重启丢 checkpoint）-> accept 409，reject 优雅降级解锁
                async with async_session_factory() as db:
                    m = await db.scalar(
                        select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
                    )
                    assert m is not None
                    m.updated_at = original_ts
                    await db.commit()

                app.dependency_overrides[get_minutes_checkpointer] = lambda: InMemorySaver()
                lost_cp_acc = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{keep_rev_id}/accept",
                    headers=lin_headers,
                )
                assert lost_cp_acc.status_code == 409

                lost_cp_rej = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions/{keep_rev_id}/reject",
                    headers=lin_headers,
                )
                assert lost_cp_rej.status_code == 200
                assert lost_cp_rej.json()["active_revision"] is None

                # 5. 插入一条模拟遗留 running 修订：验证 running 期间禁止重生成/删除，且冷启动收敛为 failed
                async with async_session_factory() as db:
                    m = await db.scalar(
                        select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
                    )
                    assert m is not None
                    now = datetime.now(timezone.utc)
                    orphan = MinutesRevision(
                        revision_id="00000000-0000-0000-0000-000000000001",
                        meeting_id=meeting_id,
                        minutes_id=minutes_id,
                        thread_id=f"minutes-rev-{meeting_id}-orphan",
                        status="running",
                        stage="GENERATING_PATCH",
                        instruction="遗留运行中修订",
                        base_updated_at=m.updated_at,
                        validation_warnings=[],
                        retry_count=0,
                        created_by=1,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(orphan)
                    await db.commit()

                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/minutes/generate",
                        headers=lin_headers,
                        json={},
                    )
                ).status_code == 409
                assert (
                    await client.delete(
                        f"/api/v1/meetings/{meeting_id}/minutes",
                        headers=lin_headers,
                    )
                ).status_code == 409

                async with async_session_factory() as db:
                    recovered = await recover_interrupted_minutes(db)
                    assert recovered >= 1
                    rec_row = await db.scalar(
                        select(MinutesRevision).where(
                            MinutesRevision.revision_id == "00000000-0000-0000-0000-000000000001"
                        )
                    )
                    assert rec_row is not None
                    assert rec_row.status == "failed"
                    assert rec_row.stage == "FAILED"

                # 冷启动收敛后的 failed 记录透出给前端展示错误，但不阻塞删除或重新发起
                after_rec = await client.get(
                    f"/api/v1/meetings/{meeting_id}/minutes", headers=lin_headers
                )
                assert after_rec.status_code == 200
                assert after_rec.json()["active_revision"]["status"] == "failed"
                assert "服务重启" in after_rec.json()["active_revision"]["error_message"]

                # 6. 验证删除整场会议时同步清理尚未结束的 awaiting_confirmation 检查点
                app.dependency_overrides[get_minutes_checkpointer] = lambda: checkpointer
                rev3_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/minutes/revisions",
                    headers=lin_headers,
                    json={"instruction": "新增待办用于验证删会议清理检查点"},
                )
                assert rev3_res.status_code == 202
                pending3 = await _wait_for_revision_status(
                    client, lin_headers, meeting_id, "awaiting_confirmation"
                )
                del_meeting_thread = pending3["active_revision"]["thread_id"]
                assert del_meeting_thread in checkpointer.storage
                del_res = await client.delete(
                    f"/api/v1/meetings/{meeting_id}",
                    headers=lin_headers,
                )
                assert del_res.status_code == 204
                assert del_meeting_thread not in checkpointer.storage
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
