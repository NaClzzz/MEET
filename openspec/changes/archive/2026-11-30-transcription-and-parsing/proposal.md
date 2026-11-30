# Proposal

## Why

目前 MEET Agent 已完成阶段 1.1「会议与资料管理」，但上传后的音视频与 Markdown 资料还停留在原始文件存储阶段，无法直接产出结构化的逐字稿与章节片段，导致后续纪要生成（阶段 1.3）与知识库问答（阶段 1.4）缺少可消费的原子文本数据。现在需要在保持 MVP 轻量架构的前提下，打通“音视频转写与校对 + Markdown 原生切分解析”链路，形成统一的原子片段层。

## What Changes

- **新增数据库模型与 Alembic 迁移（`0003`）**：
  - 新增 `transcription_tasks` 表（每份音视频资料对应 1 条转写任务记录，支持状态流转 `queued -> running -> completed / failed`、进度百分比、重试次数、时长与错误原因）。
  - 新增 `material_segments` 统一原子片段表，同时承接音视频逐字稿（`source_type='transcript'`，含 `speaker`、`start_ms`、`end_ms`、`text`）与 Markdown 章节片段（`source_type='markdown'`，含 `heading`、`text`）。
- **新增可插拔 ASR 与媒体预处理能力**：
  - 使用 `ffprobe` 获取音视频时长，并用 `ffmpeg` 抽取 16kHz 单声道 MP3 音频（压缩体积适配临时上传限制，同时满足单声道说话人分离约束）。
  - 抽象 `ASRProvider` 接口，落地阿里云百炼 `DashScopeASRProvider`（`fun-asr-flash-2026-06-15` + 临时文件上传 `getPolicy` / OSS 表单上传 / `oss://` 异步转写与说话人分离）以及供测试和本地无 Key 联调使用的 `MockASRProvider`。
- **新增异步转写调度与 Markdown 原生解析**：
  - 通过 FastAPI `BackgroundTasks` 异步执行音视频转写并更新数据库进度与片段，遵循严格状态机：**转写完成后视为终态，不提供「重新转写」**，仅 `failed` 状态支持「重试」。
  - 上传 Markdown 资料时自动按标题层级（`#`~`######`）同步切分写入 `material_segments`（无标题按空行分段）。
  - 服务启动 `lifespan` 时自动将遗留中断的 `queued`/`running` 任务修正为 `failed` 以便用户重试。
- **扩展资料管理接口与前端工作台联动**：
  - 扩展资料列表返回字段（`transcription_status`、`transcription_task_id`、`segment_count`），在工作台 Tab 2「资料管理」提供「发起转写 / 查看任务」入口与 Markdown 解析状态展示。
  - 将工作台 Tab 3「转写任务」由占位页替换为真实任务列表（有进行中任务时每 2 秒轮询，终态自动停止）与逐字稿校对视图（支持编辑说话人名称与文本并保存、内嵌播放器联动时间戳跳转定位）。

## Capabilities

### New Capabilities

- `transcription-and-parsing`: 提供音视频异步转写（媒体抽轨、阿里云百炼 `fun-asr-flash-2026-06-15` 临时文件上传与说话人分离、任务状态机与失败重试、服务重启中断恢复）、Markdown 原生标题层级解析，以及统一原子片段 `material_segments` 的查询与人工校对保存能力。

### Modified Capabilities

- `material-management`: 上传 Markdown 资料成功后自动同步解析切分为原子片段；资料列表响应补充转写任务状态与片段数量，并在资料管理界面提供音视频发起转写/查看任务入口。

## 不做范围（Out of Scope）

1. **不接入 ARQ + Redis 异步 Worker**：阶段 1.2 继续采用 FastAPI `BackgroundTasks` 配合数据库状态落盘实现异步转写，队列化改造留待阶段 3 按需迁移。
2. **不做 AI 建议说话人**：转写结果直接使用 ASR 返回的说话人标识（如 `说话人1`）供人工修改，AI 说话人推断留待阶段 2。
3. **不做 `@tanstack/react-virtual` 长列表虚拟滚动**：逐字稿校对列表先使用常规渲染，虚拟滚动优化留待阶段 2。
4. **不做「完成后重新转写」**：音视频转写进入 `completed` 终态后禁止再次发起转写，防止意外覆盖人工校对结果。
5. **不做 `knowledge_chunks` 向量/全文切分与纪要生成**：本变更只产出 `material_segments` 原子片段层，向量化切片、待办入库与 LangGraph 纪要生成留待阶段 1.3。
6. **不做多音轨独立分离**：所有音视频统一混音抽取单声道 16kHz 音频送入百炼模型进行说话人分离。

## Impact

- **后端代码与依赖**：
  - `backend/pyproject.toml`：将 `httpx` 纳入运行时依赖（供 `DashScopeASRProvider` 使用）。
  - `backend/app/core/config.py`、`.env.example`：新增 `ASR_PROVIDER`、`DASHSCOPE_API_KEY`、`DASHSCOPE_ASR_MODEL`、`DASHSCOPE_BASE_URL` 配置项。
  - 新增 `backend/app/models/transcription_task.py`、`backend/app/models/material_segment.py`、`backend/alembic/versions/0003_add_transcription_and_segments.py`。
  - 新增 `backend/app/providers/asr.py`、`backend/app/rag/markdown_parser.py`、`backend/app/services/media_processor.py`、`backend/app/services/transcription_service.py`、`backend/app/api/v1/transcriptions.py`。
  - 修改 `backend/app/services/material_service.py`、`backend/app/schemas/material.py`、`backend/app/main.py`、`backend/app/api/v1/router.py`。
- **前端代码**：
  - 修改 `frontend/src/types/meeting.ts`、`frontend/src/features/meetings/api.ts`、`frontend/src/features/meetings/MaterialsTab.tsx`、`frontend/src/features/meetings/MeetingsPage.tsx`。
  - 新增 `frontend/src/features/meetings/TranscriptionsTab.tsx`、`frontend/src/features/meetings/TranscriptEditorView.tsx`。
- **外部运行依赖**：本地需具备 `ffmpeg` / `ffprobe` 可执行文件；启用真实转写时需配置有效的 `DASHSCOPE_API_KEY`。
