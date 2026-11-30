import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.core.config import settings


class ASRError(RuntimeError):
    """语音转写调用或结果解析异常"""


@dataclass(frozen=True)
class TranscriptSegmentData:
    """单条转写逐字稿分段数据结构"""

    speaker: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class ASRResult:
    """ASR 转写完成后的结构化结果"""

    segments: list[TranscriptSegmentData]
    external_task_id: str | None = None
    duration_ms: int | None = None


# 进度回调签名：(progress_percent, external_task_id)
ProgressCallback = Callable[[int, str | None], Awaitable[None]]


class ASRProvider(Protocol):
    """语音转写能力抽象接口（便于切换云端百炼与本地/模拟实现）"""

    requires_media_preprocess: bool

    async def transcribe(
        self,
        audio_path: Path,
        on_progress: ProgressCallback | None = None,
    ) -> ASRResult:
        """执行音频转写并返回带时间戳与说话人的分段列表"""
        ...


class MockASRProvider:
    """离线测试与无密钥联调使用的确定性模拟 ASR 实现"""

    requires_media_preprocess: bool = False

    async def transcribe(
        self,
        audio_path: Path,
        on_progress: ProgressCallback | None = None,
    ) -> ASRResult:
        """返回固定的模拟多人会议逐字稿分段"""
        if on_progress is not None:
            await on_progress(55, "mock-task")

        segments = [
            TranscriptSegmentData(
                speaker="说话人1",
                start_ms=0,
                end_ms=28000,
                text="今天先同步一下本阶段的研发进度和关键风险点。",
            ),
            TranscriptSegmentData(
                speaker="说话人2",
                start_ms=29000,
                end_ms=62000,
                text="接口联调与数据库迁移已经就绪，预计本周五前完成全量回归测试。",
            ),
            TranscriptSegmentData(
                speaker="说话人1",
                start_ms=63000,
                end_ms=95000,
                text="好的，测试完成后由陈默负责整理上线清单并通知大家。",
            ),
        ]
        return ASRResult(
            segments=segments,
            external_task_id="mock-task",
            duration_ms=95000,
        )


class DashScopeASRProvider:
    """阿里云百炼 Fun-ASR 临时文件上传与异步转写实现"""

    requires_media_preprocess: bool = True

    def __init__(
        self,
        api_key: str,
        model: str = "fun-asr-flash-2026-06-15",
        base_url: str = "https://dashscope.aliyuncs.com",
        poll_interval_seconds: float = 2.0,
        poll_timeout_seconds: float = 900.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """初始化百炼 ASR 客户端配置"""
        self.api_key = api_key.strip()
        self.model = model.strip() or "fun-asr-flash-2026-06-15"
        self.base_url = base_url.rstrip("/")
        self.poll_interval_seconds = poll_interval_seconds
        self.poll_timeout_seconds = poll_timeout_seconds
        self._client = client

    async def transcribe(
        self,
        audio_path: Path,
        on_progress: ProgressCallback | None = None,
    ) -> ASRResult:
        """执行百炼 getPolicy 临时上传、异步提交与轮询结果解析"""
        if not self.api_key:
            raise ASRError("未配置 DASHSCOPE_API_KEY，请先在环境变量中配置阿里云百炼 API Key")
        if not audio_path.exists() or not audio_path.is_file():
            raise ASRError("待转写音频文件不存在")

        if self._client is not None:
            return await self._run_pipeline(self._client, audio_path, on_progress)

        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
            return await self._run_pipeline(client, audio_path, on_progress)

    async def _run_pipeline(
        self,
        client: httpx.AsyncClient,
        audio_path: Path,
        on_progress: ProgressCallback | None,
    ) -> ASRResult:
        """串联临时上传、异步任务提交、轮询等待与结果下载解析"""
        oss_url = await self._upload_temp_audio(client, audio_path)
        if on_progress is not None:
            await on_progress(40, None)

        task_id = await self._submit_task(client, oss_url)
        if on_progress is not None:
            await on_progress(55, task_id)

        transcription_url, usage_duration_ms = await self._poll_task(client, task_id)
        if on_progress is not None:
            await on_progress(85, task_id)

        segments, last_end_ms = await self._fetch_and_parse_transcript(client, transcription_url)
        return ASRResult(
            segments=segments,
            external_task_id=task_id,
            duration_ms=usage_duration_ms or last_end_ms,
        )

    async def _upload_temp_audio(self, client: httpx.AsyncClient, audio_path: Path) -> str:
        """调用百炼 getPolicy 并将本地音频直传临时 OSS，返回 oss:// 路径"""
        policy_resp = await client.get(
            f"{self.base_url}/api/v1/uploads",
            params={"action": "getPolicy", "model": self.model},
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        if policy_resp.status_code != 200:
            raise ASRError(f"获取百炼上传凭证失败 ({policy_resp.status_code}): {policy_resp.text}")

        policy_data = policy_resp.json().get("data")
        if not isinstance(policy_data, dict):
            raise ASRError("百炼上传凭证响应格式异常")

        upload_host = str(policy_data["upload_host"])
        upload_dir = str(policy_data["upload_dir"]).strip("/")
        key = f"{upload_dir}/{audio_path.name}" if upload_dir else audio_path.name
        acl = str(policy_data.get("x-oss-object-acl") or policy_data.get("x_oss_object_acl") or "private")
        forbid_overwrite = str(
            policy_data.get("x-oss-forbid-overwrite")
            or policy_data.get("x_oss_forbid_overwrite")
            or "true"
        )

        audio_bytes = audio_path.read_bytes()
        files: list[tuple[str, tuple[str | None, Any, str | None]]] = [
            ("OSSAccessKeyId", (None, str(policy_data["oss_access_key_id"]), None)),
            ("Signature", (None, str(policy_data["signature"]), None)),
            ("policy", (None, str(policy_data["policy"]), None)),
            ("x-oss-object-acl", (None, acl, None)),
            ("x-oss-forbid-overwrite", (None, forbid_overwrite, None)),
            ("key", (None, key, None)),
            ("success_action_status", (None, "200", None)),
            ("file", (audio_path.name, audio_bytes, "audio/mpeg")),
        ]
        upload_resp = await client.post(upload_host, files=files)
        if upload_resp.status_code not in (200, 204):
            raise ASRError(f"上传音频至百炼临时存储失败 ({upload_resp.status_code}): {upload_resp.text}")

        return f"oss://{key}"

    async def _submit_task(self, client: httpx.AsyncClient, oss_url: str) -> str:
        """提交开启说话人分离的百炼异步语音转写任务并返回 task_id"""
        resp = await client.post(
            f"{self.base_url}/api/v1/services/audio/asr/transcription",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "X-DashScope-Async": "enable",
                "X-DashScope-OssResourceResolve": "enable",
            },
            json={
                "model": self.model,
                "input": {"file_urls": [oss_url]},
                "parameters": {"diarization_enabled": True},
            },
        )
        if resp.status_code != 200:
            raise ASRError(f"提交百炼转写任务失败 ({resp.status_code}): {resp.text}")

        task_id = resp.json().get("output", {}).get("task_id")
        if not task_id:
            raise ASRError(f"百炼转写提交响应缺少 task_id: {resp.text}")
        return str(task_id)

    async def _poll_task(self, client: httpx.AsyncClient, task_id: str) -> tuple[str, int | None]:
        """轮询百炼异步任务直至终态，返回结果 JSON 下载地址与识别时长"""
        deadline = time.monotonic() + self.poll_timeout_seconds
        while True:
            resp = await client.get(
                f"{self.base_url}/api/v1/tasks/{task_id}",
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            if resp.status_code != 200:
                raise ASRError(f"查询百炼转写状态失败 ({resp.status_code}): {resp.text}")

            payload = resp.json()
            output = payload.get("output") or {}
            task_status = str(output.get("task_status") or "")

            if task_status == "SUCCEEDED":
                results = output.get("results") or []
                if not results:
                    raise ASRError("百炼转写完成但结果列表为空")
                first = results[0]
                if first.get("subtask_status") not in (None, "SUCCEEDED"):
                    raise ASRError(f"百炼转写子任务失败: {first.get('message') or first}")
                transcription_url = first.get("transcription_url")
                if not transcription_url:
                    raise ASRError("百炼转写完成但缺少 transcription_url")
                raw_duration = (payload.get("usage") or {}).get("duration")
                duration_ms = int(round(float(raw_duration) * 1000)) if raw_duration else None
                return str(transcription_url), duration_ms

            if task_status in {"FAILED", "CANCELED", "UNKNOWN"}:
                err_detail = output.get("message") or output.get("code") or payload.get("message") or task_status
                raise ASRError(f"百炼转写任务失败: {err_detail}")

            if time.monotonic() >= deadline:
                raise ASRError("百炼转写任务轮询超时")

            await asyncio.sleep(self.poll_interval_seconds)

    async def _fetch_and_parse_transcript(
        self,
        client: httpx.AsyncClient,
        transcription_url: str,
    ) -> tuple[list[TranscriptSegmentData], int | None]:
        """下载百炼转写结果 JSON 并解析为统一的句子级逐字稿分段"""
        resp = await client.get(transcription_url)
        if resp.status_code != 200:
            raise ASRError(f"下载百炼转写结果失败 ({resp.status_code})")

        data = resp.json()
        segments: list[TranscriptSegmentData] = []
        max_end_ms: int | None = None

        for transcript in data.get("transcripts") or []:
            for sentence in transcript.get("sentences") or []:
                text = str(sentence.get("text") or "").strip()
                if not text:
                    continue
                start_ms = max(0, int(sentence.get("begin_time") or 0))
                end_ms = max(start_ms, int(sentence.get("end_time") or start_ms))
                speaker_id = sentence.get("speaker_id")
                speaker = f"说话人{int(speaker_id) + 1}" if speaker_id is not None else "说话人1"
                segments.append(
                    TranscriptSegmentData(
                        speaker=speaker,
                        start_ms=start_ms,
                        end_ms=end_ms,
                        text=text,
                    )
                )
                max_end_ms = end_ms if max_end_ms is None else max(max_end_ms, end_ms)

        return segments, max_end_ms


def get_asr_provider() -> ASRProvider:
    """根据全局配置实例化当前使用的语音转写提供器"""
    provider_name = settings.asr_provider.strip().lower()
    if provider_name == "mock":
        return MockASRProvider()
    if provider_name == "dashscope":
        return DashScopeASRProvider(
            api_key=settings.dashscope_api_key,
            model=settings.dashscope_asr_model,
            base_url=settings.dashscope_base_url,
        )
    raise ASRError(f"不支持的 ASR_PROVIDER 配置: {settings.asr_provider}")
