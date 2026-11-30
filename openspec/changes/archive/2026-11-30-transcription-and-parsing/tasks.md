# Tasks

## 1. 后端配置、依赖与数据模型

- [x] 1.1 将 `httpx` 移入 `backend/pyproject.toml` 运行时依赖并同步环境，同时在 `.env.example` 与 `backend/app/core/config.py` 新增 `ASR_PROVIDER`、`DASHSCOPE_API_KEY`、`DASHSCOPE_ASR_MODEL`（默认 `fun-asr-flash-2026-06-15`）与 `DASHSCOPE_BASE_URL`（默认 `https://dashscope.aliyuncs.com`）；验证 `uv run python -c "import httpx; from app.core.config import settings; print(settings.dashscope_asr_model)"` 输出正常。
- [x] 1.2 新增 `backend/app/models/transcription_task.py`（`TranscriptionTask`）与 `backend/app/models/material_segment.py`（`MaterialSegment`），更新 `backend/app/models/__init__.py`、`backend/app/models/material.py`、`backend/app/models/meeting.py` 及 `backend/alembic/env.py` 导出关系；编写并执行 `0003_add_transcription_and_segments.py`（`down_revision = "0002_meetings_materials"`），验证 `uv run alembic upgrade head` 成功到达 `0003` 最新版本。

## 2. 媒体预处理、ASR Provider 与 Markdown 原生解析器

- [x] 2.1 新增 `backend/app/services/media_processor.py` 实现 `ffprobe` 时长探测与 `ffmpeg` 16kHz 单声道 MP3 抽轨（含异常与结束后临时文件清理），编写单测验证 `ffprobe`/`ffmpeg` 封装与临时文件清理行为。
- [x] 2.2 新增 `backend/app/providers/asr.py`（并在 `backend/app/providers/__init__.py` 导出）：定义 `ASRProvider` Protocol 与分段数据结构，实现 `DashScopeASRProvider`（`getPolicy` → OSS 表单上传 → `oss://` + `X-DashScope-Async: enable` + `X-DashScope-OssResourceResolve: enable` → 轮询与结果解析）及 `MockASRProvider`；使用 `httpx.MockTransport` 编写单测覆盖百炼上传、提交、轮询解析与失败处理。
- [x] 2.3 新增 `backend/app/rag/markdown_parser.py` 实现按 `#`~`######` 标题层级切分（代码块围栏豁免、无标题按空行分段、空内容容错 0 段），编写单测验证多级标题、代码块与空文件场景。

## 3. 转写调度、解析服务与 API 路由

- [x] 3.1 新增 `backend/app/schemas/transcription.py` 与 `backend/app/services/transcription_service.py`：实现发起转写（非音视频 `422`、已有 `queued`/`running`/`completed` 返回 `409`）、失败重试（非 `failed` 返回 `409`、递增 `retry_count`）、`BackgroundTasks` 异步执行与防删除竞态校验、任务列表查询、片段查询与批量保存人工校对，以及服务启动遗留中断任务恢复。
- [x] 3.2 更新 `backend/app/schemas/material.py`、`backend/app/services/material_service.py` 与 `backend/app/main.py`：Markdown 上传后同步解析写入 `material_segments`；扩展 `MaterialItem` 返回 `transcription_status`、`transcription_task_id`、`segment_count`；在 `lifespan` 启动时收敛遗留 `queued`/`running` 任务。
- [x] 3.3 新增 `backend/app/api/v1/transcriptions.py` 并挂载至 `backend/app/api/v1/router.py`（覆盖 `/transcribe`、`/{task_id}/retry`、`GET /transcriptions`、`GET/PATCH /segments`），验证 Swagger/OpenAPI 路由完整且均严格按会议所有者隔离。
- [x] 3.4 新增 `backend/tests/test_transcriptions.py` 与 `backend/tests/test_markdown_segments.py`（配合 `MockASRProvider` 与 `tmp_path`），运行 `uv run pytest -v` 覆盖状态流转、完成后禁止重转写（`409`）、失败重试、Markdown 自动解析、校对保存及跨用户 `404` 隔离。

## 4. 前端工作台联动、轮询列表与逐字稿校对

- [x] 4.1 更新 `frontend/src/types/meeting.ts` 与 `frontend/src/features/meetings/api.ts`，补全转写任务与片段 DTO、API 请求函数与 TanStack Query Hooks（包含存在进行中任务时 2 秒自动轮询控制）。
- [x] 4.2 更新 `frontend/src/features/meetings/MaterialsTab.tsx` 与 `frontend/src/features/meetings/MeetingsPage.tsx`：Tab 2 音视频行展示状态并支持「发起转写 / 查看任务」，Markdown 行展示段数；Tab 3 接入真实组件并支持从 Tab 2 跳转切换。
- [x] 4.3 新增 `frontend/src/features/meetings/TranscriptionsTab.tsx` 与 `frontend/src/features/meetings/TranscriptEditorView.tsx`：实现任务列表（状态、进度条、重试次数、发起/重试/查看逐字稿）与逐字稿校对视图（说话人/文本编辑保存、内嵌音视频播放器复用短效票据、点击时间戳跳转播放）。

## 5. 全量集成验证

- [x] 5.1 运行后端全量测试 `uv run pytest -v` 与前端校验 `vp fmt`、`vp check`、`pnpm build`，确认无报错、无 lint 警告且构建通过。
