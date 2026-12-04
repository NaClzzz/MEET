import json
from pathlib import Path

import httpx
import pytest

from app.providers import asr as asr_module
from app.providers.asr import ASRError, DashScopeASRProvider, MockASRProvider, _upload_to_oss_sync


async def test_mock_asr_provider_returns_segments(tmp_path: Path) -> None:
    """验证 MockASRProvider 返回确定性说话人分段"""
    audio = tmp_path / "demo.mp3"
    audio.write_bytes(b"mp3")
    progress_calls: list[tuple[int, str | None]] = []

    async def on_progress(pct: int, ext_id: str | None) -> None:
        """收集进度回调参数"""
        progress_calls.append((pct, ext_id))

    provider = MockASRProvider()
    result = await provider.transcribe(audio, on_progress=on_progress)
    assert len(result.segments) == 3
    assert result.segments[0].speaker == "说话人1"
    assert result.segments[1].speaker == "说话人2"
    assert progress_calls == [(55, "mock-task")]


async def test_dashscope_asr_provider_missing_key_raises(tmp_path: Path) -> None:
    """验证缺少 DASHSCOPE_API_KEY 时立即抛出 ASRError"""
    audio = tmp_path / "demo.mp3"
    audio.write_bytes(b"mp3")
    provider = DashScopeASRProvider(api_key="")
    with pytest.raises(ASRError, match="DASHSCOPE_API_KEY"):
        await provider.transcribe(audio)


async def test_dashscope_asr_provider_full_pipeline_with_mock_transport(tmp_path: Path) -> None:
    """使用 MockTransport 验证 base_url 归一化、getPolicy、OSS 直传、fun-asr 轮询与原始时长优先"""
    audio = tmp_path / "mono.mp3"
    audio.write_bytes(b"fake-mp3-data")

    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        """拦截并校验百炼异步转写全链路请求"""
        nonlocal poll_count
        url = str(request.url)
        if request.method == "GET" and "/api/v1/uploads" in url:
            assert url.startswith("https://ws-demo.cn-beijing.maas.aliyuncs.com/api/v1/uploads")
            assert request.headers["Authorization"] == "Bearer test-key"
            assert request.url.params["action"] == "getPolicy"
            assert request.url.params["model"] == "fun-asr"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "upload_host": "https://dashscope-oss.example.com",
                        "upload_dir": "temp/dir",
                        "oss_access_key_id": "ak123",
                        "signature": "sig123",
                        "policy": "pol123",
                        "x-oss-object-acl": "private",
                        "x-oss-forbid-overwrite": "true",
                    }
                },
            )

        if request.method == "POST" and url == "https://dashscope-oss.example.com":
            body_text = request.content.decode("utf-8", errors="ignore")
            assert 'name="key"' in body_text
            assert "temp/dir/mono.mp3" in body_text
            # 确认 file 字段置于最后
            assert body_text.rfind('name="file"') > body_text.rfind('name="key"')
            return httpx.Response(200, text="ok")

        if request.method == "POST" and "/api/v1/services/audio/asr/transcription" in url:
            assert url == "https://ws-demo.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/asr/transcription"
            assert request.headers["X-DashScope-Async"] == "enable"
            assert request.headers["X-DashScope-OssResourceResolve"] == "enable"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["model"] == "fun-asr"
            assert payload["input"]["file_urls"] == ["oss://temp/dir/mono.mp3"]
            assert payload["parameters"]["diarization_enabled"] is True
            return httpx.Response(200, json={"output": {"task_id": "ds-task-001"}})

        if request.method == "GET" and "/api/v1/tasks/ds-task-001" in url:
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"output": {"task_status": "RUNNING"}})
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [
                            {
                                "subtask_status": "SUCCEEDED",
                                "transcription_url": "https://cdn.example.com/res.json",
                            }
                        ],
                    },
                    "usage": {"duration": 12},
                },
            )

        if request.method == "GET" and url == "https://cdn.example.com/res.json":
            return httpx.Response(
                200,
                json={
                    "properties": {"original_duration_in_milliseconds": 30033},
                    "transcripts": [
                        {
                            "channel_id": 0,
                            "sentences": [
                                {
                                    "begin_time": 100,
                                    "end_time": 4200,
                                    "speaker_id": 0,
                                    "text": "大家好，开始评审。",
                                },
                                {
                                    "begin_time": 4500,
                                    "end_time": 9000,
                                    "speaker_id": 1,
                                    "text": "本周模块已经上线。",
                                },
                            ],
                        }
                    ],
                },
            )

        return httpx.Response(404, text=f"unexpected {request.method} {url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = DashScopeASRProvider(
            api_key="test-key",
            base_url="https://ws-demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            poll_interval_seconds=0.0,
            client=client,
        )
        result = await provider.transcribe(audio)

    assert result.external_task_id == "ds-task-001"
    assert result.duration_ms == 30033
    assert len(result.segments) == 2
    assert result.segments[0].speaker == "说话人1"
    assert result.segments[0].start_ms == 100
    assert result.segments[0].end_ms == 4200
    assert result.segments[1].speaker == "说话人2"
    assert result.segments[1].text == "本周模块已经上线。"


async def test_dashscope_asr_provider_duration_fallback_to_usage(tmp_path: Path) -> None:
    """验证结果缺少 original_duration_in_milliseconds 时回退至 usage.duration"""
    audio = tmp_path / "mono.mp3"
    audio.write_bytes(b"mp3")

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟缺少 properties 时长的百炼响应"""
        url = str(request.url)
        if "/api/v1/uploads" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "upload_host": "https://oss.example.com",
                        "upload_dir": "d",
                        "oss_access_key_id": "ak",
                        "signature": "sig",
                        "policy": "pol",
                    }
                },
            )
        if url == "https://oss.example.com":
            return httpx.Response(200)
        if "/services/audio/asr/transcription" in url:
            return httpx.Response(200, json={"output": {"task_id": "ds-ok-2"}})
        if "/api/v1/tasks/ds-ok-2" in url:
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [
                            {
                                "subtask_status": "SUCCEEDED",
                                "transcription_url": "https://cdn.example.com/res2.json",
                            }
                        ],
                    },
                    "usage": {"duration": 18},
                },
            )
        if url == "https://cdn.example.com/res2.json":
            return httpx.Response(
                200,
                json={
                    "transcripts": [
                        {
                            "sentences": [
                                {"begin_time": 0, "end_time": 5000, "speaker_id": 0, "text": "测试"}
                            ]
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeASRProvider(
            api_key="test-key",
            poll_interval_seconds=0.0,
            client=client,
        )
        result = await provider.transcribe(audio)

    assert result.duration_ms == 18000


async def test_dashscope_asr_provider_failed_task_and_no_words_raises(tmp_path: Path) -> None:
    """验证百炼任务返回 FAILED 与 ASR_RESPONSE_HAVE_NO_WORDS 时抛出清晰中文 ASRError"""
    audio = tmp_path / "mono.mp3"
    audio.write_bytes(b"mp3")

    def build_handler(task_payload: dict[str, object]):
        """构造不同失败响应的 MockTransport 处理器"""

        def handler(request: httpx.Request) -> httpx.Response:
            """拦截百炼接口并返回指定失败状态"""
            url = str(request.url)
            if "/api/v1/uploads" in url:
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "upload_host": "https://oss.example.com",
                            "upload_dir": "d",
                            "oss_access_key_id": "ak",
                            "signature": "sig",
                            "policy": "pol",
                        }
                    },
                )
            if url == "https://oss.example.com":
                return httpx.Response(200)
            if "/services/audio/asr/transcription" in url:
                return httpx.Response(200, json={"output": {"task_id": "ds-fail-1"}})
            if "/api/v1/tasks/ds-fail-1" in url:
                return httpx.Response(200, json=task_payload)
            return httpx.Response(404)

        return handler

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            build_handler({"output": {"task_status": "FAILED", "message": "audio decode error"}})
        )
    ) as client:
        provider = DashScopeASRProvider(api_key="test-key", poll_interval_seconds=0.0, client=client)
        with pytest.raises(ASRError, match="audio decode error"):
            await provider.transcribe(audio)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            build_handler(
                {
                    "output": {
                        "task_status": "FAILED",
                        "code": "ASR_RESPONSE_HAVE_NO_WORDS",
                        "message": "ASR_RESPONSE_HAVE_NO_WORDS",
                    }
                }
            )
        )
    ) as client:
        provider = DashScopeASRProvider(api_key="test-key", poll_interval_seconds=0.0, client=client)
        with pytest.raises(ASRError, match="未检测到有效人声"):
            await provider.transcribe(audio)


async def test_upload_to_oss_sync_and_thread_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证同步 OSS 上传使用 trust_env=False、file 置尾，且 client=None 时走工作线程上传"""
    audio = tmp_path / "sync_mono.mp3"
    audio.write_bytes(b"mp3-payload")

    captured: dict[str, object] = {}

    def sync_handler(request: httpx.Request) -> httpx.Response:
        """校验同步客户端直传 OSS 的表单顺序"""
        body_text = request.content.decode("utf-8", errors="ignore")
        assert 'name="key"' in body_text
        assert "temp/dir/sync_mono.mp3" in body_text
        assert body_text.rfind('name="file"') > body_text.rfind('name="key"')
        return httpx.Response(200, text="oss-ok")

    real_client = httpx.Client

    def fake_sync_client(*args: object, **kwargs: object) -> httpx.Client:
        """注入 MockTransport 并校验 trust_env=False"""
        captured["trust_env"] = kwargs.get("trust_env")
        return real_client(transport=httpx.MockTransport(sync_handler))

    monkeypatch.setattr(httpx, "Client", fake_sync_client)
    status_code, resp_text = _upload_to_oss_sync(
        "https://oss.example.com",
        {"key": "temp/dir/sync_mono.mp3", "success_action_status": "200"},
        audio,
    )
    assert captured["trust_env"] is False
    assert (status_code, resp_text) == (200, "oss-ok")

    # 验证 DashScopeASRProvider(client=None) 走 _upload_to_oss_sync 分支
    sync_calls: list[tuple[str, dict[str, str], Path]] = []

    def fake_sync_upload(host: str, form_data: dict[str, str], path: Path) -> tuple[int, str]:
        """记录工作线程 OSS 上传调用"""
        sync_calls.append((host, form_data, path))
        return 200, "ok"

    def async_handler(request: httpx.Request) -> httpx.Response:
        """处理除 OSS 外的异步百炼请求"""
        url = str(request.url)
        if "/api/v1/uploads" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "upload_host": "https://oss.example.com",
                        "upload_dir": "temp/dir",
                        "oss_access_key_id": "ak",
                        "signature": "sig",
                        "policy": "pol",
                    }
                },
            )
        if "/services/audio/asr/transcription" in url:
            return httpx.Response(200, json={"output": {"task_id": "ds-sync-1"}})
        if "/api/v1/tasks/ds-sync-1" in url:
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [
                            {
                                "subtask_status": "SUCCEEDED",
                                "transcription_url": "https://cdn.example.com/res_sync.json",
                            }
                        ],
                    }
                },
            )
        if url == "https://cdn.example.com/res_sync.json":
            return httpx.Response(
                200,
                json={
                    "properties": {"original_duration_in_milliseconds": 1234},
                    "transcripts": [
                        {"sentences": [{"begin_time": 0, "end_time": 1000, "speaker_id": 0, "text": "好"}]}
                    ],
                },
            )
        return httpx.Response(404)

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(asr_module, "_upload_to_oss_sync", fake_sync_upload)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_async_client(transport=httpx.MockTransport(async_handler)),
    )

    provider = DashScopeASRProvider(api_key="test-key", poll_interval_seconds=0.0)
    result = await provider.transcribe(audio)
    assert len(sync_calls) == 1
    assert sync_calls[0][0] == "https://oss.example.com"
    assert sync_calls[0][1]["key"] == "temp/dir/sync_mono.mp3"
    assert result.duration_ms == 1234
