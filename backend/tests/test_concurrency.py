import asyncio
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.models.action_item import ActionItem
from app.models.knowledge_chunk import KnowledgeChunk
from app.models.material_segment import MaterialSegment
from app.models.meeting_minutes import MeetingMinutes
from app.models.transcription_task import TranscriptionTask
from app.models.user import User
from app.providers.asr import ASRResult, MockASRProvider, TranscriptSegmentData, get_asr_provider
from app.providers.embedding import MockEmbeddingProvider, get_embedding_provider
from app.providers.llm import MockLLMProvider, get_llm_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider
from app.schemas.action_item import ActionItemCreate
from app.services import action_item_service, material_service, minutes_service, transcription_service


async def _login_headers(client: AsyncClient, username: str = "linchuan") -> dict[str, str]:
    """登录演示账号并返回 Bearer 鉴权请求头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _get_demo_user(username: str = "linchuan") -> User:
    """读取指定演示账号 ORM 实体"""
    async with async_session_factory() as session:
        user = await session.scalar(select(User).where(User.username == username))
        assert user is not None
        return user


class _BarrierLLMProvider(MockLLMProvider):
    """通过 asyncio.Event 屏障控制生成时机与调用计数的测试 LLM 提供器"""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.generate_calls = 0

    async def generate_structured_minutes(self, *args, **kwargs):  # type: ignore[override]
        """进入生成时发出启动信号并等待外部放行"""
        self.generate_calls += 1
        self.started.set()
        await self.release.wait()
        return await super().generate_structured_minutes(*args, **kwargs)


class _CountingFailLLMProvider(MockLLMProvider):
    """记录生成调用次数并在完成阶段抛出异常的测试 LLM 提供器"""

    def __init__(self) -> None:
        super().__init__()
        self.generate_calls = 0

    async def generate_structured_minutes(self, *args, **kwargs):  # type: ignore[override]
        """计数后返回模拟结果"""
        self.generate_calls += 1
        return await super().generate_structured_minutes(*args, **kwargs)


class _HookedEmbeddingProvider(MockEmbeddingProvider):
    """在向量化阶段执行自定义并发动作回调的测试 Embedding 提供器"""

    def __init__(self, on_embed=None) -> None:
        super().__init__(dimensions=1024)
        self.on_embed = on_embed

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """触发并发钩子后返回确定性向量"""
        if self.on_embed is not None:
            await self.on_embed()
        return await super().embed_texts(texts)


class _BarrierASRProvider(MockASRProvider):
    """通过 asyncio.Event 屏障控制转写完成时机的测试 ASR 提供器"""

    def __init__(self, marker_text: str = "屏障转写片段") -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.marker_text = marker_text

    async def transcribe(self, audio_path: Path, on_progress=None) -> ASRResult:
        """进入转写后通知测试协程并等待放行"""
        self.started.set()
        if on_progress is not None:
            await on_progress(50, "ext-barrier-1")
        await self.release.wait()
        return ASRResult(
            segments=[
                TranscriptSegmentData(
                    speaker="说话人1",
                    start_ms=0,
                    end_ms=3000,
                    text=self.marker_text,
                )
            ],
            duration_ms=3000,
            external_task_id="ext-barrier-1",
        )


async def test_concurrent_seed_demo_users_is_idempotent() -> None:
    """验证并发执行 seed_demo_users 基于 ON CONFLICT DO NOTHING 幂等不冲突"""

    async def _run_seed() -> None:
        async with async_session_factory() as session:
            await seed_demo_users(session)

    await asyncio.gather(_run_seed(), _run_seed(), _run_seed())

    async with async_session_factory() as session:
        users = (
            await session.scalars(select(User).where(User.username.in_(["linchuan", "chenmo"])))
        ).all()
        assert len(users) == 2


async def test_minutes_concurrent_generation_and_stale_generation_id_protection(
    tmp_path: Path,
) -> None:
    """验证纪要并发首次生成 202+409 互斥，以及迟到旧 generation_id 无法启动、改阶段、写回或标失败"""
    async with async_session_factory() as session:
        await seed_demo_users(session)
    user = await _get_demo_user("linchuan")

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
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "纪要并发与令牌测试会议"},
            )
            assert meeting_res.status_code == 201
            meeting_id = meeting_res.json()["id"]

            up_md = await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=headers,
                files={"file": ("note.md", b"# Topic\nFirst draft material.", "text/markdown")},
            )
            assert up_md.status_code == 201
            md_id = up_md.json()["id"]

            # 1. 两个独立会话并发首次受理生成：一个成功，一个 409，绝不触发唯一约束 500
            async def _attempt_start():
                async with async_session_factory() as db:
                    try:
                        dto, ids, gen_id = await minutes_service.start_minutes_generation(
                            db, meeting_id, user.id, [md_id]
                        )
                        return ("ok", dto.id, ids, gen_id)
                    except Exception as exc:
                        return ("err", getattr(exc, "status_code", 500), str(exc), None)

            r1, r2 = await asyncio.gather(_attempt_start(), _attempt_start())
            outcomes = [r1, r2]
            ok_results = [r for r in outcomes if r[0] == "ok"]
            err_results = [r for r in outcomes if r[0] == "err"]
            assert len(ok_results) == 1
            assert len(err_results) == 1
            assert err_results[0][1] == 409

            _, minutes_id, resolved_ids, gen_1 = ok_results[0]
            assert gen_1 is not None

            # 2. 使用屏障运行第一轮生成，期间尝试再次发起生成 -> 409
            barrier_llm = _BarrierLLMProvider()
            bg_task = asyncio.create_task(
                minutes_service.run_minutes_generation(
                    meeting_id, minutes_id, gen_1, resolved_ids, barrier_llm
                )
            )
            await asyncio.wait_for(barrier_llm.started.wait(), timeout=5.0)

            dup_res = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/generate",
                headers=headers,
                json={"material_ids": [md_id]},
            )
            assert dup_res.status_code == 409
            assert dup_res.json()["code"] == "CONFLICT"

            # 3. 模拟旧令牌被替换（例如人工或新一轮生成更新了 generation_id），验证旧任务迟到写回与失败标记均被丢弃
            async with async_session_factory() as db:
                row = await db.scalar(
                    select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
                )
                assert row is not None
                row.generation_id = "new-active-gen-id"
                row.summary = "已由新轮次或人工保留的内容"
                row.status = "draft"
                row.generation_stage = "COMPLETED"
                await db.commit()

            # 3a. 放行正在运行的旧任务 gen_1：写回必须被静默丢弃
            barrier_llm.release.set()
            await asyncio.wait_for(bg_task, timeout=5.0)

            # 3b. 旧令牌阶段更新与失败标记必须全部无效
            await minutes_service._update_minutes_stage(minutes_id, gen_1, "REWRITING_DRAFT")
            await minutes_service._mark_minutes_failed(minutes_id, gen_1, "旧任务迟到报错")

            # 3c. 旧令牌迟到启动不得调用 LLM
            spy_llm = _CountingFailLLMProvider()
            await minutes_service.run_minutes_generation(
                meeting_id, minutes_id, gen_1, resolved_ids, spy_llm
            )
            assert spy_llm.generate_calls == 0

            async with async_session_factory() as db:
                row = await db.scalar(
                    select(MeetingMinutes).where(MeetingMinutes.id == minutes_id)
                )
                assert row is not None
                assert row.status == "draft"
                assert row.summary == "已由新轮次或人工保留的内容"
                assert row.generation_stage == "COMPLETED"
                assert row.error_message is None
    finally:
        if meeting_id is not None and headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()


async def test_archive_snapshot_skips_deleted_material_and_rejects_title_or_segment_changes(
    tmp_path: Path,
) -> None:
    """验证归档三阶段快照：期间删资料成对过滤平滑跳过，改标题或改片段返回 409"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    hooked_embedding = _HookedEmbeddingProvider()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_llm_provider] = lambda: MockLLMProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: hooked_embedding

    meeting_id: int | None = None
    headers: dict[str, str] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = await _login_headers(client, "linchuan")
            m_res = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "归档快照一致性会议"},
            )
            assert m_res.status_code == 201
            meeting_id = m_res.json()["id"]

            md1_res = await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=headers,
                files={"file": ("keep.md", b"# Keep\nRetained material content.", "text/markdown")},
            )
            md2_res = await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=headers,
                files={"file": ("drop.md", b"# Drop\nMaterial deleted mid-archive.", "text/markdown")},
            )
            assert md1_res.status_code == 201 and md2_res.status_code == 201
            md1_id = md1_res.json()["id"]
            md2_id = md2_res.json()["id"]

            gen_res = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/generate",
                headers=headers,
                json={"material_ids": [md1_id, md2_id]},
            )
            assert gen_res.status_code == 202

            # 1. Embedding 期间并发修改会议标题 -> 409
            async def _rename_meeting() -> None:
                res = await client.patch(
                    f"/api/v1/meetings/{meeting_id}",
                    headers=headers,
                    json={"title": "归档期间改名后的会议"},
                )
                assert res.status_code == 200

            hooked_embedding.on_embed = _rename_meeting
            res_title_conflict = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/archive",
                headers=headers,
            )
            assert res_title_conflict.status_code == 409
            assert "会议主题" in res_title_conflict.json()["message"]

            # 2. Embedding 期间并发修改参与资料片段文本 -> 409
            segs_res = await client.get(
                f"/api/v1/meetings/{meeting_id}/materials/{md1_id}/segments",
                headers=headers,
            )
            assert segs_res.status_code == 200
            seg_id = segs_res.json()[0]["id"]

            async def _edit_segment() -> None:
                res = await client.patch(
                    f"/api/v1/meetings/{meeting_id}/materials/{md1_id}/segments",
                    headers=headers,
                    json={"segments": [{"id": seg_id, "speaker": None, "text": "已校对的新内容"}]},
                )
                assert res.status_code == 200

            hooked_embedding.on_embed = _edit_segment
            res_seg_conflict = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/archive",
                headers=headers,
            )
            assert res_seg_conflict.status_code == 409
            assert "原始资料内容" in res_seg_conflict.json()["message"]

            # 3. Embedding 期间并发删除 md2 -> 自动成对剔除 md2 切片并平滑归档成功（不触发外键 500）
            async def _delete_md2() -> None:
                res = await client.delete(
                    f"/api/v1/meetings/{meeting_id}/materials/{md2_id}",
                    headers=headers,
                )
                assert res.status_code == 204

            hooked_embedding.on_embed = _delete_md2
            res_skip_deleted = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/archive",
                headers=headers,
            )
            assert res_skip_deleted.status_code == 200
            assert res_skip_deleted.json()["status"] == "archived"

            async with async_session_factory() as db:
                chunks = (
                    await db.scalars(
                        select(KnowledgeChunk).where(KnowledgeChunk.meeting_id == meeting_id)
                    )
                ).all()
                assert len(chunks) > 0
                assert all(c.material_id != md2_id for c in chunks)
                assert any(c.material_id == md1_id for c in chunks)
    finally:
        if meeting_id is not None and headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()


async def test_action_items_concurrent_create_delete_and_unarchive_consistency(
    tmp_path: Path,
) -> None:
    """验证待办并发新增/删除零 JSONB 丢失更新，且解除归档并发新增返回 409 无孤立记录"""
    async with async_session_factory() as session:
        await seed_demo_users(session)
    user = await _get_demo_user("linchuan")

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
            m_res = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "待办并发 JSONB 同步测试"},
            )
            meeting_id = m_res.json()["id"]
            await client.post(
                f"/api/v1/meetings/{meeting_id}/materials",
                headers=headers,
                files={"file": ("m.md", b"# Action\nCheck concurrency.", "text/markdown")},
            )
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

            # 1. 并发通过独立数据库会话同时新增 5 条待办，验证 JSONB 与 SQL 表条数完全一致
            async def _create_one(idx: int) -> int:
                async with async_session_factory() as db:
                    created = await action_item_service.create_action_item(
                        db,
                        user.id,
                        ActionItemCreate(
                            meeting_id=meeting_id,
                            title=f"并发待办-{idx}",
                            assignee="林川",
                            due_date="本周五",
                        ),
                    )
                    return created.id

            created_ids = await asyncio.gather(*(_create_one(i) for i in range(5)))

            async with async_session_factory() as db:
                sql_items = (
                    await db.scalars(
                        select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                    )
                ).all()
                minutes_row = await db.scalar(
                    select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
                )
                assert minutes_row is not None
                draft_titles = {item["title"] for item in minutes_row.action_items_draft}
                sql_titles = {item.title for item in sql_items}
                assert draft_titles == sql_titles
                for i in range(5):
                    assert f"并发待办-{i}" in draft_titles

            # 2. 并发删除刚才创建的 5 条待办，验证 JSONB 与 SQL 表零残留
            async def _delete_one(aid: int) -> None:
                async with async_session_factory() as db:
                    await action_item_service.delete_action_item(db, aid, user.id)

            await asyncio.gather(*(_delete_one(aid) for aid in created_ids))

            async with async_session_factory() as db:
                sql_items = (
                    await db.scalars(
                        select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                    )
                ).all()
                minutes_row = await db.scalar(
                    select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
                )
                assert minutes_row is not None
                assert len(sql_items) == len(minutes_row.action_items_draft)
                for i in range(5):
                    assert all(item.title != f"并发待办-{i}" for item in sql_items)

            # 3. 解除归档后新增待办返回 409 且表内无孤立待办
            unarch = await client.post(
                f"/api/v1/meetings/{meeting_id}/minutes/unarchive",
                headers=headers,
            )
            assert unarch.status_code == 200
            add_after_unarch = await client.post(
                "/api/v1/action-items",
                headers=headers,
                json={"meeting_id": meeting_id, "title": "不应入库的待办"},
            )
            assert add_after_unarch.status_code == 409
            async with async_session_factory() as db:
                remaining = (
                    await db.scalars(
                        select(ActionItem).where(ActionItem.meeting_id == meeting_id)
                    )
                ).all()
                assert remaining == []
    finally:
        if meeting_id is not None and headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                await cleanup_client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
        app.dependency_overrides.clear()


async def test_transcription_concurrency_run_id_segment_guard_delete_meeting_and_upload_race(
    tmp_path: Path,
) -> None:
    """验证转写并发发起/重试互斥、旧 run_id 防覆盖、转写期编辑 409、删会议无死锁与上传中途删会议 404"""
    async with async_session_factory() as session:
        await seed_demo_users(session)
    user = await _get_demo_user("linchuan")

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()

    created_meetings: list[int] = []
    headers: dict[str, str] = {}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = await _login_headers(client, "linchuan")

            # --- 场景 1：并发发起转写、并发重试、旧 run_id 防覆盖、转写期编辑 409 ---
            m1_res = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "转写并发与令牌测试"},
            )
            m1_id = m1_res.json()["id"]
            created_meetings.append(m1_id)

            up_audio = await client.post(
                f"/api/v1/meetings/{m1_id}/materials",
                headers=headers,
                files={"file": ("race.mp3", b"fake audio bytes", "audio/mpeg")},
            )
            audio_id = up_audio.json()["id"]

            async def _attempt_create():
                async with async_session_factory() as db:
                    try:
                        dto, rid = await transcription_service.create_transcription_task(
                            db, m1_id, audio_id, user
                        )
                        return ("ok", dto.id, rid)
                    except Exception as exc:
                        return ("err", getattr(exc, "status_code", 500), str(exc))

            c1, c2 = await asyncio.gather(_attempt_create(), _attempt_create())
            assert sum(1 for r in (c1, c2) if r[0] == "ok") == 1
            assert sum(1 for r in (c1, c2) if r[0] == "err" and r[1] == 409) == 1
            task_id = next(r[1] for r in (c1, c2) if r[0] == "ok")
            run_1 = next(r[2] for r in (c1, c2) if r[0] == "ok")

            # 转写处于 queued 状态时禁止编辑逐字稿片段 -> 409
            patch_while_queued = await client.patch(
                f"/api/v1/meetings/{m1_id}/materials/{audio_id}/segments",
                headers=headers,
                json={"segments": []},
            )
            assert patch_while_queued.status_code == 409

            # 将任务置为 failed 且写入历史 external_task_id / duration_ms，再并发两次重试
            async with async_session_factory() as db:
                t_row = await db.scalar(
                    select(TranscriptionTask).where(TranscriptionTask.id == task_id)
                )
                assert t_row is not None
                t_row.status = "failed"
                t_row.external_task_id = "old-ext-id"
                t_row.duration_ms = 9999
                await db.commit()

            async def _attempt_retry():
                async with async_session_factory() as db:
                    try:
                        dto, rid = await transcription_service.retry_transcription_task(
                            db, m1_id, task_id, user
                        )
                        return ("ok", dto, rid)
                    except Exception as exc:
                        return ("err", getattr(exc, "status_code", 500), str(exc))

            rt1, rt2 = await asyncio.gather(_attempt_retry(), _attempt_retry())
            ok_retries = [r for r in (rt1, rt2) if r[0] == "ok"]
            err_retries = [r for r in (rt1, rt2) if r[0] == "err"]
            assert len(ok_retries) == 1
            assert len(err_retries) == 1 and err_retries[0][1] == 409

            retry_dto, run_2 = ok_retries[0][1], ok_retries[0][2]
            assert retry_dto.retry_count == 1
            assert retry_dto.external_task_id is None
            assert retry_dto.duration_ms is None
            assert run_2 != run_1

            # 旧 run_1 尝试领取、改进度、标失败均被安全忽略
            await transcription_service.run_transcription_task(
                task_id, run_1, storage, MockASRProvider()
            )
            await transcription_service._update_task_progress(task_id, run_1, 88, "stale-ext")
            await transcription_service._mark_task_failed(task_id, run_1, "旧任务迟到失败")

            async with async_session_factory() as db:
                t_row = await db.scalar(
                    select(TranscriptionTask).where(TranscriptionTask.id == task_id)
                )
                assert t_row is not None
                assert t_row.status == "queued"
                assert t_row.run_id == run_2
                assert t_row.external_task_id is None

            # --- 场景 2：删除会议 × 转写完成写回交错（无死锁、无 500、无孤立片段）---
            barrier_asr = _BarrierASRProvider(marker_text="删会议并发转写")
            run_coro = asyncio.create_task(
                transcription_service.run_transcription_task(task_id, run_2, storage, barrier_asr)
            )
            await asyncio.wait_for(barrier_asr.started.wait(), timeout=5.0)

            del_res = await client.delete(f"/api/v1/meetings/{m1_id}", headers=headers)
            assert del_res.status_code == 204
            created_meetings.remove(m1_id)

            barrier_asr.release.set()
            await asyncio.wait_for(run_coro, timeout=5.0)

            async with async_session_factory() as db:
                orphan_segs = (
                    await db.scalars(
                        select(MaterialSegment).where(MaterialSegment.meeting_id == m1_id)
                    )
                ).all()
                assert orphan_segs == []

            # --- 场景 3：上传流落盘后会议被并发删除 -> 返回 404 且自动清理孤立文件 ---
            m2_res = await client.post(
                "/api/v1/meetings",
                headers=headers,
                json={"title": "上传中途删会议测试"},
            )
            m2_id = m2_res.json()["id"]
            created_meetings.append(m2_id)

            writer = storage.open_upload_writer(meeting_id=m2_id, ext=".md", max_bytes=1024)
            await writer.write(b"# Race\nDeleted mid upload.")
            stored = await writer.commit()
            stored_path = storage.resolve_local_path(stored.storage_key)
            assert stored_path.exists()

            # 并发删除会议
            assert (await client.delete(f"/api/v1/meetings/{m2_id}", headers=headers)).status_code == 204
            created_meetings.remove(m2_id)

            async with async_session_factory() as db:
                try:
                    await material_service._persist_uploaded_material(
                        db=db,
                        storage=storage,
                        meeting_id=m2_id,
                        user_id=user.id,
                        uploader_name=user.display_name,
                        meta=material_service._StreamedUploadMeta(
                            raw_name="race.md",
                            material_type="markdown",
                            mime_type="text/markdown; charset=utf-8",
                            stored=stored,
                        ),
                    )
                    raise AssertionError("预期抛出 404 异常")
                except Exception as exc:
                    assert getattr(exc, "status_code", None) == 404

            # 已落盘文件必须被清理
            assert not stored_path.exists()
    finally:
        if headers:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as cleanup_client:
                for mid in created_meetings:
                    await cleanup_client.delete(f"/api/v1/meetings/{mid}", headers=headers)
        app.dependency_overrides.clear()
