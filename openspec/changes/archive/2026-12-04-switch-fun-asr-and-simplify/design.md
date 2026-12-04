# Design

## Context

参见 `proposal.md` 的背景说明与 `specs/transcription-and-parsing/spec.md` 的需求变更。当前转写链路已具备 `transcription_tasks` 与 `material_segments` 表结构、FastAPI `BackgroundTasks` 状态机及前端轮询校对界面，但底层媒体预处理和 `DashScopeASRProvider` 仍停留在 `fun-asr-flash-2026-06-15` 与 `asyncio.create_subprocess_exec`、`ffprobe` 双进程探测以及未归一化 `base_url` / 走环境代理的实现上。

## Goals / Non-Goals

**Goals:**
- 将云端转写模型切换为支持多人说话人分离与长音频异步识别的 `fun-asr`，保持 `getPolicy` 免费临时存储 + `oss://` 解析链路。
- 解决 Windows `uvicorn --reload`（`SelectorEventLoop`）子进程兼容性、带路径后缀 `DASHSCOPE_BASE_URL` 拼接 `404`、本机系统代理干扰直连阿里云、以及无有效人声或空异常提示不明确的问题。
- 通过移除 `ffprobe` 调用与简化 OSS 表单上传精简代码复杂度与内存占用。

**Non-Goals:**
- 不修改数据库模型、迁移脚本、REST API 路径或前端页面组件。
- 不引入 `dashscope` 官方 SDK 或新增代理配置项。

## Decisions

### 1. 整体调用与简化后链路

```text
+---------------+    ffmpeg (-ac 1)    +---------------+
| Local MP4/MP3 | -------------------> | 16kHz Mono MP3|
+---------------+  (to_thread+subproc) +-------+-------+
                                               |
       +---------------------------------------+
       v
+--------------------------------------------------------+
| 1. GET  {origin}/api/v1/uploads?action=getPolicy       |
|         &model=fun-asr  (trust_env=False)              |
| 2. POST {upload_host}   (stream fp, data + files)      |
|    --> oss://{upload_dir}/{filename}                   |
+--------------------------+-----------------------------+
                           |
                           v
+--------------------------------------------------------+
| 3. POST {origin}/api/v1/services/audio/asr/transcription
|    Headers:                                            |
|      X-DashScope-Async: enable                         |
|      X-DashScope-OssResourceResolve: enable            |
|    Body:                                               |
|      model = "fun-asr"                                 |
|      input = { file_urls: ["oss://..."] }              |
|      parameters = { diarization_enabled: true }        |
+--------------------------+-----------------------------+
                           |
                           v
+--------------------------------------------------------+
| 4. Poll GET {origin}/api/v1/tasks/{task_id}            |
| 5. GET transcription_url                               |
|    --> sentences + speaker_id                          |
|    --> duration_ms: original_duration_in_milliseconds  |
|        (fallback: usage.duration * 1000 / last_end_ms) |
+--------------------------------------------------------+
```

### 2. 配置默认值与 `DASHSCOPE_BASE_URL` 源站归一化
- **决策**：在 `backend/app/core/config.py`、`.env.example` 与 `DashScopeASRProvider.__init__` 中将默认模型改为 `"fun-asr"`；在 `backend/app/providers/asr.py` 新增 `_normalize_dashscope_origin(base_url: str) -> str`，使用 `urllib.parse.urlsplit` 提取 `{scheme}://{netloc}`。
- **理由**：`.env` 中用户可能配置了 OpenAI 兼容前缀（如 `https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`），归一化为源站后既能复用同一 `DASHSCOPE_BASE_URL` 给后续阶段的兼容模式 LLM/Embedding 使用，又不会在拼接 `/api/v1/...` 时出现 `404`。
- **备选方案**：新增 `DASHSCOPE_ASR_BASE_URL` 环境变量。未采用，因为会增加配置冗余与用户心智负担。

### 3. 媒体预处理简化（方案 A：移除 `ffprobe` + 跨平台子进程）
- **决策**：在 `backend/app/services/media_processor.py` 中删除 `probe_media_duration_ms`，将 `_run_command` 改为 `await asyncio.to_thread(subprocess.run, args, capture_output=True, check=False)`，`prepare_mono_audio(source_path: Path) -> AsyncIterator[Path]` 仅产出抽轨后的临时 MP3 路径并在 `finally` 清理临时目录。
- **理由**：
  1. Windows 下 `uvicorn --reload` 强制使用 `asyncio.SelectorEventLoop`，`asyncio.create_subprocess_exec` 会直接抛出空 `NotImplementedError()`；`asyncio.to_thread(subprocess.run, ...)` 在 Windows 与 Linux 下均稳定非阻塞且保留列表传参（无 shell 注入风险）。
  2. `fun-asr` 结果 JSON 自带 `properties.original_duration_in_milliseconds`，且 `duration_ms` 仅在任务 `completed` 后入库，因此无需额外启动 `ffprobe` 子进程，模块代码量可缩减约一半。
- **备选方案**：保留 `ffprobe` 仅修 `_run_command`。未采用，因多一次子进程调用与外部二进制依赖。

### 4. `DashScopeASRProvider` 直连、OSS 表单简化与时长/错误语义
- **决策**：
  1. 内建 `httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0), trust_env=False)` 直连百炼与 OSS。
  2. `_upload_temp_audio` 改为流式打开音频文件（`with audio_path.open("rb") as audio_file:`）并传入 `data={...}` + `files={"file": ...}`（`httpx` 会将 `data` 字段置于 `files` 之前，满足 OSS 要求 `file` 在最后，且避免 `read_bytes()` 整文件入内存）；在真实网络分支（`self._client is None`）下通过 `await asyncio.to_thread(_upload_to_oss_sync, ...)` 使用同步 `httpx.Client` 直传，规避 Windows `uvicorn --reload`（`SelectorEventLoop`）大包写入时触发 `selector_events.py` `AssertionError: Data should not be empty` 死循环的缺陷。
  3. `_fetch_and_parse_transcript` 返回 `(segments, original_duration_ms, last_end_ms)`，在 `_run_pipeline` 中按 `original_duration_ms or usage_duration_ms or last_end_ms` 取总时长。
  4. `_poll_task` 在任务失败时检测 `code == "ASR_RESPONSE_HAVE_NO_WORDS"`（或 `output.code`），转换为中文提示“音频中未检测到有效人声，请确认音视频包含清晰语音”；`transcription_service.py` 新增 `_format_task_error(exc: Exception) -> str`，当 `str(exc).strip()` 为空时输出异常类名（如 `NotImplementedError`）。
- **理由**：实测发现 `usage.duration` 仅统计有效人声计费秒数（30 秒音频仅返回 `12`），而 `properties.original_duration_in_milliseconds` 才是媒体真实时长（`30033`）；同时禁用 `trust_env` 可直接规避 Windows 本机代理对 `*.aliyuncs.com` 的连接中断。

## Risks / Trade-offs

- **百炼临时存储 48 小时过期与 100 QPS 限流** → 仅将临时 URL 用于即时提交异步转写，不持久化 `oss://` 路径；后续高并发生产场景可在 `ASRProvider` 内平滑替换为自有 OSS 预签名上传。
- **移除 `ffprobe` 后依赖上游返回时长** → `fun-asr` 正常结果均包含 `original_duration_in_milliseconds`，并以 `usage.duration` 与末句 `end_ms` 作为二级兜底；未来若接入本地 Whisper 等不返回原时长的 Provider，再按需为该 Provider 单独补回探测。
- **`trust_env=False` 忽略系统代理** → 若运行环境位于必须经公司 HTTP 代理才能访问公网的隔离内网，将无法直连百炼；当前开发与目标部署环境均要求直连国内阿里云节点，收益显著大于风险。
- **本地 `.env` 仍可能保留旧模型名** → 遵循不直接修改用户密钥文件原则，在提示中明确提醒用户将本地 `.env` 的 `DASHSCOPE_ASR_MODEL` 更新为 `fun-asr`。
