# Tasks

## 1. 配置默认值与环境示例同步

- [x] 1.1 将 `backend/app/core/config.py` 中 `dashscope_asr_model` 默认值更新为 `"fun-asr"`
- [x] 1.2 将根目录 `.env.example` 中 `DASHSCOPE_ASR_MODEL` 默认值更新为 `fun-asr`

## 2. 简化媒体预处理（移除 ffprobe 并兼容 Windows 事件循环）

- [x] 2.1 在 `backend/app/services/media_processor.py` 中移除 `probe_media_duration_ms`，仅保留 `ffmpeg` 16kHz 单声道 MP3 抽轨，并将 `prepare_mono_audio` 简化为产出临时 MP3 路径及自动清理
- [x] 2.2 将 `backend/app/services/media_processor.py` 的 `_run_command` 改为 `await asyncio.to_thread(subprocess.run, args, capture_output=True, check=False)`，兼容 Windows `SelectorEventLoop`

## 3. 升级与简化百炼 ASR Provider

- [x] 3.1 在 `backend/app/providers/asr.py` 中将 `DashScopeASRProvider` 默认模型更新为 `"fun-asr"`，新增 `_normalize_dashscope_origin` 对 `DASHSCOPE_BASE_URL` 提取 `{scheme}://{netloc}`
- [x] 3.2 在 `DashScopeASRProvider` 默认创建的 `httpx.AsyncClient` 中设置 `trust_env=False` 直连百炼与临时 OSS
- [x] 3.3 简化 `_upload_temp_audio` 为流式打开音频文件并结合 `data={...}` + `files={"file": ...}` 表单直传
- [x] 3.4 更新 `_fetch_and_parse_transcript` 与 `_run_pipeline`，优先取 `properties.original_duration_in_milliseconds` 作为 `duration_ms`（依次回退 `usage.duration` 与末句 `end_ms`）
- [x] 3.5 在 `_poll_task` 中将 `ASR_RESPONSE_HAVE_NO_WORDS` 映射为“音频中未检测到有效人声，请确认音视频包含清晰语音”

## 4. 后台转写服务联动与异常保留

- [x] 4.1 更新 `backend/app/services/transcription_service.py` 适配 `async with prepare_mono_audio(local_path) as mono_path:`，并直接使用 `result.duration_ms`
- [x] 4.2 新增 `_format_task_error(exc: Exception) -> str`，当 `str(exc).strip()` 为空时保留异常类名，避免吞掉根因

## 5. 测试更新与回归验证

- [x] 5.1 更新 `backend/tests/test_media_processor.py`（移除 `probe_media_duration_ms` 用例，保留抽轨成功/失败与临时文件清理校验）
- [x] 5.2 更新并补充 `backend/tests/test_asr_provider.py`（验证默认模型 `fun-asr`、带 `/compatible-mode/v1` 后缀的 `base_url` 归一化、`original_duration_in_milliseconds` 优先级、`ASR_RESPONSE_HAVE_NO_WORDS` 错误映射及 `file` 字段位于表单末尾）
- [x] 5.3 检查 `backend/tests/test_transcriptions.py`（必要时补充空异常消息保留异常类名测试），运行 `cd backend && uv run pytest -v` 全量通过
- [x] 5.4 提示用户在本地 `.env` 中将 `DASHSCOPE_ASR_MODEL` 更新为 `fun-asr` 后，在工作台实测音视频转写与多人识别结果
