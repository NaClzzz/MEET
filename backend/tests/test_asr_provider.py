import json
from pathlib import Path

import httpx
import pytest

from app.providers.asr import ASRError, DashScopeASRProvider, MockASRProvider


async def test_mock_asr_provider_returns_segments(tmp_path: Path) -> None:
    """验证 MockASRProvider 返回确定性说话人分段"""
    audio = tmp_path / "demo.mp3"
    audio.write_bytes(b"mp3")
    progress_calls: list[tuple[int, str | None]] = []

    async def on_progress(pct: int, ext_id: str | None) -> None:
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
    """使用 MockTransport 验证 getPolicy、OSS 直传、提交请求头、轮询与结果解析"""
    audio = tmp_path / "mono.mp3"
    audio.write_bytes(b"fake-mp3-data")

    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        url = str(request.url)
        if request.method == "GET" and "/api/v1/uploads" in url:
            assert request.headers["Authorization"] == "Bearer test-key"
            assert request.url.params["action"] == "getPolicy"
            assert request.url.params["model"] == "fun-asr-flash-2026-06-15"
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
            assert request.headers["X-DashScope-Async"] == "enable"
            assert request.headers["X-DashScope-OssResourceResolve"] == "enable"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["model"] == "fun-asr-flash-2026-06-15"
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
                    "usage": {"duration": 18},
                },
            )

        if request.method == "GET" and url == "https://cdn.example.com/res.json":
            return httpx.Response(
                200,
                json={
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
                    ]
                },
            )

        return httpx.Response(404, text=f"unexpected {request.method} {url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = DashScopeASRProvider(
            api_key="test-key",
            poll_interval_seconds=0.0,
            client=client,
        )
        result = await provider.transcribe(audio)

    assert result.external_task_id == "ds-task-001"
    assert result.duration_ms == 18000
    assert len(result.segments) == 2
    assert result.segments[0].speaker == "说话人1"
    assert result.segments[0].start_ms == 100
    assert result.segments[0].end_ms == 4200
    assert result.segments[1].speaker == "说话人2"
    assert result.segments[1].text == "本周模块已经上线。"


async def test_dashscope_asr_provider_failed_task_raises(tmp_path: Path) -> None:
    """验证百炼任务返回 FAILED 时抛出带原因的 ASRError"""
    audio = tmp_path / "mono.mp3"
    audio.write_bytes(b"mp3")

    def handler(request: httpx.Request) -> httpx.Response:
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
            return httpx.Response(
                200,
                json={"output": {"task_status": "FAILED", "message": "audio decode error"}},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeASRProvider(
            api_key="test-key",
            poll_interval_seconds=0.0,
            client=client,
        )
        with pytest.raises(ASRError, match="audio decode error"):
            await provider.transcribe(audio)
