# Proposal

## Why

当前默认语音识别模型 `fun-asr-flash-2026-06-15` 不支持多人说话人分离（`speaker_id`），且不兼容异步录音转写接口 `/api/v1/services/audio/asr/transcription`。同时，现有转写链路在 Windows 开发环境及百炼配置下存在 4 个阻塞问题：`uvicorn --reload`（`SelectorEventLoop`）下 `asyncio.create_subprocess_exec` 抛空 `NotImplementedError`、`DASHSCOPE_BASE_URL` 含 `/compatible-mode/v1` 后缀直接拼接导致 `404`、`httpx.AsyncClient` 默认读取本机代理导致连接阿里云失败，以及无有效人声错误码（`ASR_RESPONSE_HAVE_NO_WORDS`）或空异常信息缺乏清晰提示。

本次变更新增切换至官方异步 `fun-asr` 模型（复用百炼免费临时存储 `getPolicy` + `oss://` + `diarization_enabled: true`），并同步简化媒体预处理（移除冗余 `ffprobe` 进程调用）与 OSS 上传实现，让多人会议音视频转写稳定可用且代码更精简。

## What Changes

- 将默认 ASR 模型从 `fun-asr-flash-2026-06-15` 切换为 `fun-asr`，继续使用百炼 `getPolicy` 免费临时存储直传 `oss://` 并携带 `X-DashScope-OssResourceResolve: enable` 提交开启说话人分离的异步转写任务。
- 对 `DASHSCOPE_BASE_URL` 执行源站归一化（提取 `{scheme}://{netloc}`），兼容带 `/compatible-mode/v1` 或 `/api/v1` 后缀的配置值。
- `DashScopeASRProvider` 默认以 `httpx.AsyncClient(trust_env=False)` 直连百炼节点，并简化 OSS 表单上传（流式打开文件、`data` + `files` 传参）。
- 采用方案 A 简化媒体预处理：移除 `ffprobe` 时长探测步骤（删除 `probe_media_duration_ms`），仅保留 `ffmpeg` 16kHz 单声道 MP3 抽轨；子进程执行改为 `asyncio.to_thread(subprocess.run, ...)` 兼容 Windows `SelectorEventLoop`。
- 媒体总时长优先取 `fun-asr` 转写结果 JSON 中的 `properties.original_duration_in_milliseconds`，缺失时回退至 `usage.duration` 与末句 `end_ms`。
- 增强失败原因可读性：将 `ASR_RESPONSE_HAVE_NO_WORDS` 映射为“音频中未检测到有效人声，请确认音视频包含清晰语音”，并在后台任务异常落库时保留空 `str(exc)` 的异常类名。

## 不做范围（Out of Scope）

- 不接入商用阿里云 OSS、AWS S3 等持久化对象存储（继续复用百炼免费 48 小时临时存储，保持 `ASRProvider` 抽象可扩展）。
- 不修改数据库表结构、Alembic 迁移、REST API 契约、前端界面交互与 Markdown 解析逻辑。
- 不新增独立的代理配置环境变量。
- 不直接修改用户本地 `.env` 文件中的密钥与配置（仅同步更新 `.env.example` 与代码默认值，由用户按提示更新本地 `.env` 的 `DASHSCOPE_ASR_MODEL=fun-asr`）。
- 不引入重型 `dashscope` 官方 SDK（官方明确说明 SDK 不支持 `oss://` 临时 URL 与自定义解析请求头）。

## Capabilities

### New Capabilities

### Modified Capabilities
- `transcription-and-parsing`: 将默认百炼模型从 `fun-asr-flash-2026-06-15` 切换为 `fun-asr`；规范 `DASHSCOPE_BASE_URL` 源站归一化、直连百炼（`trust_env=False`）、结果总时长取值优先级及无有效人声错误提示；移除 `ffprobe` 时长探测要求并明确跨平台单声道抽轨要求。

## Impact

- **后端配置与示例**：`backend/app/core/config.py`、`.env.example`
- **后端媒体与 ASR**：`backend/app/services/media_processor.py`、`backend/app/providers/asr.py`、`backend/app/services/transcription_service.py`
- **后端测试**：`backend/tests/test_asr_provider.py`、`backend/tests/test_media_processor.py`、`backend/tests/test_transcriptions.py`
- **外部依赖**：无新增 Python 依赖；本地运行环境仅需 `ffmpeg`（不再强依赖 `ffprobe`）。
