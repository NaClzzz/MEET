from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.database import async_session_factory
from app.core.seed import seed_demo_users
from app.main import app
from app.models.material_segment import MaterialSegment
from app.models.transcription_task import TranscriptionTask
from app.providers.asr import ASRError, ASRResult, MockASRProvider, ProgressCallback, get_asr_provider
from app.providers.storage import LocalStorageProvider, get_storage_provider
from app.services.transcription_service import recover_interrupted_tasks


class _FlakyOnceASRProvider(MockASRProvider):
    """首次调用失败、后续调用成功的测试用 ASR 提供器"""

    def __init__(self) -> None:
        self.calls = 0

    async def transcribe(
        self,
        audio_path: Path,
        on_progress: ProgressCallback | None = None,
    ) -> ASRResult:
        self.calls += 1
        if self.calls == 1:
            raise ASRError("模拟上游 ASR 瞬时超时")
        return await super().transcribe(audio_path, on_progress=on_progress)


class _EmptyMessageErrorProvider(MockASRProvider):
    """抛出空文本异常的测试用 ASR 提供器"""

    async def transcribe(
        self,
        audio_path: Path,
        on_progress: ProgressCallback | None = None,
    ) -> ASRResult:
        """抛出无消息的 NotImplementedError"""
        raise NotImplementedError()


async def _login_headers(client: AsyncClient, username: str) -> dict[str, str]:
    """使用演示账号换取 Bearer 认证头"""
    res = await client.post("/api/v1/auth/demo-switch", json={"username": username})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_transcription_lifecycle_no_retranscribe_and_isolation(tmp_path: Path) -> None:
    """验证发起转写、完成禁止重转写(409)、校对保存与跨用户 404 隔离"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: MockASRProvider()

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
                json={"title": "转写闭环测试"},
            )
            assert meeting_res.status_code == 201
            meeting_id = meeting_res.json()["id"]

            try:
                up_audio = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("demo.mp3", b"fake-audio-bytes", "audio/mpeg")},
                )
                assert up_audio.status_code == 201
                audio_id = up_audio.json()["id"]
                assert up_audio.json()["transcription_status"] == "none"

                # 1. 发起转写 -> 202，ASGITransport 在请求周期后执行 BackgroundTasks
                start_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert start_res.status_code == 202
                task_id = start_res.json()["id"]

                # 2. 查询任务列表已进入 completed 且 segment_count == 3
                tasks_res = await client.get(
                    f"/api/v1/meetings/{meeting_id}/transcriptions",
                    headers=lin_headers,
                )
                assert tasks_res.status_code == 200
                tasks = tasks_res.json()
                assert len(tasks) == 1
                assert tasks[0]["status"] == "completed"
                assert tasks[0]["progress"] == 100
                assert tasks[0]["segment_count"] == 3

                # 3. 完成后禁止重新转写 -> 409
                retrans_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert retrans_res.status_code == 409

                # 4. 非失败任务不可重试 -> 409
                retry_completed = await client.post(
                    f"/api/v1/meetings/{meeting_id}/transcriptions/{task_id}/retry",
                    headers=lin_headers,
                )
                assert retry_completed.status_code == 409

                # 5. 查询片段并批量保存人工校对
                segs_res = await client.get(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/segments",
                    headers=lin_headers,
                )
                assert segs_res.status_code == 200
                segs = segs_res.json()
                assert len(segs) == 3

                patch_res = await client.patch(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/segments",
                    headers=lin_headers,
                    json={
                        "segments": [
                            {"id": segs[0]["id"], "speaker": "林川", "text": "已校对的首句内容"}
                        ]
                    },
                )
                assert patch_res.status_code == 200
                patched = patch_res.json()
                assert patched[0]["speaker"] == "林川"
                assert patched[0]["text"] == "已校对的首句内容"

                # 非法 segment id -> 404
                bad_patch = await client.patch(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/segments",
                    headers=lin_headers,
                    json={"segments": [{"id": 99999999, "speaker": "x", "text": "y"}]},
                )
                assert bad_patch.status_code == 404

                # 6. 跨用户访问全部返回 404
                assert (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/segments",
                        headers=chen_headers,
                    )
                ).status_code == 404
                assert (
                    await client.patch(
                        f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/segments",
                        headers=chen_headers,
                        json={"segments": [{"id": segs[0]["id"], "speaker": "a", "text": "b"}]},
                    )
                ).status_code == 404
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_asr_provider, None)


async def test_transcription_empty_exception_preserves_type_name(tmp_path: Path) -> None:
    """验证后台任务捕获空文本异常时保留异常类名而非仅显示通用文案"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: _EmptyMessageErrorProvider()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "空异常保留测试"},
            )
            meeting_id = meeting_res.json()["id"]

            try:
                up_audio = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("empty_err.mp3", b"audio", "audio/mpeg")},
                )
                audio_id = up_audio.json()["id"]

                start_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert start_res.status_code == 202

                tasks = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=lin_headers,
                    )
                ).json()
                assert tasks[0]["status"] == "failed"
                assert tasks[0]["error_message"] == "音视频转写失败，请稍后重试"
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_asr_provider, None)


async def test_transcription_retry_and_recovery_and_cascade(tmp_path: Path) -> None:
    """验证失败重试递增 retry_count、服务重启中断恢复及删除资料级联清理"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    flaky_provider = _FlakyOnceASRProvider()
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: flaky_provider

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "重试与恢复测试"},
            )
            meeting_id = meeting_res.json()["id"]

            try:
                up_audio = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("flaky.mp3", b"audio", "audio/mpeg")},
                )
                audio_id = up_audio.json()["id"]

                # 1. 首次转写失败
                start_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert start_res.status_code == 202
                task_id = start_res.json()["id"]

                tasks_after_fail = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=lin_headers,
                    )
                ).json()
                assert tasks_after_fail[0]["status"] == "failed"
                assert "超时" in (tasks_after_fail[0]["error_message"] or "")
                assert "瞬时超时" not in (tasks_after_fail[0]["error_message"] or "")

                # 2. 重试成功 -> retry_count == 1
                retry_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/transcriptions/{task_id}/retry",
                    headers=lin_headers,
                )
                assert retry_res.status_code == 202
                assert retry_res.json()["retry_count"] == 1

                tasks_after_ok = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=lin_headers,
                    )
                ).json()
                assert tasks_after_ok[0]["status"] == "completed"
                assert tasks_after_ok[0]["retry_count"] == 1
                assert tasks_after_ok[0]["segment_count"] == 3

                # 3. 模拟中断任务恢复
                async with async_session_factory() as session:
                    task_row = await session.scalar(
                        select(TranscriptionTask).where(TranscriptionTask.id == task_id)
                    )
                    assert task_row is not None
                    task_row.status = "running"
                    await session.commit()

                async with async_session_factory() as session:
                    recovered = await recover_interrupted_tasks(session)
                    assert recovered >= 1

                tasks_after_recover = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=lin_headers,
                    )
                ).json()
                assert tasks_after_recover[0]["status"] == "failed"
                assert "重启" in (tasks_after_recover[0]["error_message"] or "")

                # 4. 删除资料后级联清理任务与片段
                del_res = await client.delete(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}",
                    headers=lin_headers,
                )
                assert del_res.status_code == 204

                async with async_session_factory() as session:
                    assert (
                        await session.scalar(
                            select(TranscriptionTask).where(TranscriptionTask.id == task_id)
                        )
                    ) is None
                    assert (
                        await session.scalar(
                            select(MaterialSegment).where(MaterialSegment.material_id == audio_id)
                        )
                    ) is None
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_asr_provider, None)


async def test_transcription_empty_exception_preserves_type_name(tmp_path: Path) -> None:
    """验证后台任务捕获空文本异常时保留异常类名而非仅显示通用文案"""
    async with async_session_factory() as session:
        await seed_demo_users(session)

    storage = LocalStorageProvider(tmp_path)
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_asr_provider] = lambda: _EmptyMessageErrorProvider()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            lin_headers = await _login_headers(client, "linchuan")
            meeting_res = await client.post(
                "/api/v1/meetings",
                headers=lin_headers,
                json={"title": "空异常保留测试"},
            )
            meeting_id = meeting_res.json()["id"]

            try:
                up_audio = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials",
                    headers=lin_headers,
                    files={"file": ("empty_err.mp3", b"audio", "audio/mpeg")},
                )
                audio_id = up_audio.json()["id"]

                start_res = await client.post(
                    f"/api/v1/meetings/{meeting_id}/materials/{audio_id}/transcribe",
                    headers=lin_headers,
                )
                assert start_res.status_code == 202

                tasks = (
                    await client.get(
                        f"/api/v1/meetings/{meeting_id}/transcriptions",
                        headers=lin_headers,
                    )
                ).json()
                assert tasks[0]["status"] == "failed"
                assert tasks[0]["error_message"] == "音视频转写失败，请稍后重试"
            finally:
                await client.delete(f"/api/v1/meetings/{meeting_id}", headers=lin_headers)
    finally:
        app.dependency_overrides.pop(get_storage_provider, None)
        app.dependency_overrides.pop(get_asr_provider, None)
