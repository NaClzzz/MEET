# Design: 最简转写与解析（Stage 1.2）

## Context

阶段 1.1 已完成 `meetings` 与 `materials` 表及文件存储抽象（`LocalStorageProvider`）和短效只读访问票据（`material_access`）。当前所有已上传的音视频和 Markdown 文件均保存在本地磁盘 `backend/storage/`，本机已就绪 `ffmpeg` / `ffprobe`。阶段 1.2 需要在此基础上落地音视频异步转写与 Markdown 原生解析，产出统一的原子片段表 `material_segments`，为阶段 1.3（LangGraph 纪要生成与归档）与阶段 2（Critic 核验与原文溯源）提供标准化输入。

## Goals / Non-Goals

- **Goals**:
  - 落地 `transcription_tasks` 与 `material_segments` 数据库模型及 Alembic 迁移 `0003`。
  - 实现 `ffprobe` 时长探测 + `ffmpeg` 抽取 16kHz 单声道 MP3 音频，适配百炼临时上传体积与单声道说话人分离要求。
  - 实现可插拔 `ASRProvider`：`DashScopeASRProvider`（`fun-asr-flash-2026-06-15` + 百炼临时存储上传 + 说话人分离）与 `MockASRProvider`（无 Key 测试/联调）。
  - 实现 FastAPI `BackgroundTasks` 异步执行、服务启动遗留中断任务恢复、`completed` 终态锁定（禁止重转写）与 `failed` 重试。
  - 实现 Markdown 上传自动按标题层级切分写入 `material_segments`。
  - 完成工作台 Tab 2「资料管理」转写联动与 Tab 3「转写任务」轮询列表 + 逐字稿人工校对视图（含时间戳联动播放器）。
- **Non-Goals**:
  - 不接入 ARQ + Redis Worker（阶段 3 按需迁移）。
  - 不做 AI 说话人推荐、`@tanstack/react-virtual` 虚拟滚动、完成后重新转写。
  - 不做 `knowledge_chunks` 向量化切分与纪要生成（阶段 1.3）。

## Decisions

### 1. 数据模型与迁移设计（`0003_add_transcription_and_segments`）

#### `transcription_tasks` 表
| 字段 | 类型 | 约束/默认值 | 用途 |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | PK, autoincrement | 任务主键 |
| `meeting_id` | `Integer` | `FK(meetings.id, ON DELETE CASCADE)`, index, not null | 所属会议（冗余便于按会议列表查询） |
| `material_id` | `Integer` | `FK(materials.id, ON DELETE CASCADE)`, **UNIQUE**, not null | 关联音视频资料（每份资料最多 1 条任务） |
| `status` | `String(16)` | not null (`queued`/`running`/`completed`/`failed`) | 任务状态 |
| `progress` | `Integer` | not null, default `0` | 进度（0~100） |
| `retry_count` | `Integer` | not null, default `0` | 失败重试次数 |
| `duration_ms` | `Integer` | nullable | 媒体总时长（毫秒） |
| `external_task_id` | `String(128)` | nullable | 百炼异步任务 ID |
| `error_message` | `Text` | nullable | 失败原因（截断保存） |
| `created_by` | `Integer` | `FK(users.id)`, not null | 发起人 |
| `started_at` | `DateTime(timezone=True)` | nullable | 开始执行时间 |
| `completed_at` | `DateTime(timezone=True)` | nullable | 进入终态时间 |
| `created_at` | `DateTime(timezone=True)` | server_default `now()`, not null | 创建时间 |
| `updated_at` | `DateTime(timezone=True)` | server_default `now()`, onupdate, not null | 更新时间 |

#### `material_segments` 表（统一原子片段层）
| 字段 | 类型 | 约束/默认值 | 用途 |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | PK, autoincrement | 片段主键 |
| `meeting_id` | `Integer` | `FK(meetings.id, ON DELETE CASCADE)`, index, not null | 所属会议 |
| `material_id` | `Integer` | `FK(materials.id, ON DELETE CASCADE)`, index, not null | 所属资料 |
| `seq` | `Integer` | not null (`UNIQUE(material_id, seq)`) | 资料内顺序号（从 0 或 1 递增） |
| `source_type` | `String(16)` | not null (`transcript` / `markdown`) | 片段来源类型 |
| `speaker` | `String(64)` | nullable | 说话人名称（`transcript` 必填，如 `说话人1`） |
| `start_ms` | `Integer` | nullable | 开始时间毫秒（`transcript` 必填） |
| `end_ms` | `Integer` | nullable | 结束时间毫秒（`transcript` 必填） |
| `heading` | `String(255)` | nullable | Markdown 标题路径（`markdown` 使用） |
| `text` | `Text` | not null | 片段正文 |
| `created_at` | `DateTime(timezone=True)` | server_default `now()`, not null | 创建时间 |
| `updated_at` | `DateTime(timezone=True)` | server_default `now()`, onupdate, not null | 更新时间 |

### 2. 音视频转写状态机与并发防重

```text
[无任务] --(POST /transcribe)--> [queued (0%)]
                                       |
                                       v
                                [running (10% -> 40% -> 70%)]
                                   /                \
                                  v                  v
                         [completed (100%)]     [failed (0%)]
                         (终态：禁止重转写)       |
                                                     +--(POST /retry, retry_count+1)--> [queued (0%)]
```

- **唯一任务约束与竞态防护**：`transcription_tasks.material_id` 建唯一索引。发起转写时若已存在任务（无论 `queued`、`running` 还是 `completed`）一律返回 `409 Conflict`；仅 `failed` 状态允许调用重试接口。
- **后台独立 Session 与防删除竞态**：FastAPI `BackgroundTasks` 触发异步函数后，内部每次状态更新与最终结果写入都通过 `async_session_factory()` 打开独立异步会话；写入片段前先确认 `task` 与 `material` 仍存在（若用户中途删除了资料或会议则直接中止并清理临时文件）。
- **服务重启中断恢复**：在 `app/main.py` 的 `lifespan` 启动阶段，将遗留 `status IN ('queued', 'running')` 的任务批量置为 `failed`，`error_message = "服务重启导致任务中断，请点击重试"`。

### 3. 媒体预处理与百炼 `fun-asr-flash-2026-06-15` 交互

1. **媒体预处理（`app/services/media_processor.py`）**：
   - 使用 `asyncio.create_subprocess_exec`（避免 shell 注入）先调 `ffprobe -v quiet -print_format json -show_format` 读取媒体时长 `duration_ms`。
   - 再调 `ffmpeg -y -i <src> -vn -ac 1 -ar 16000 -b:a 32k -f mp3 <tmp_mp3>` 抽取 16kHz 单声道低码率 MP3（1 小时录音约 14MB，远低于百炼临时上传 100MB 限制，且满足 `diarization_enabled=true` 单声道约束）。
   - 用 `try ... finally` 确保临时抽轨文件在任何分支下均被删除。
2. **百炼临时文件上传与转写（`app/providers/asr.py`）**：
   - 将 `httpx` 从 `dev` 组升级到 `dependencies` 运行时依赖，使用 `httpx.AsyncClient` 调用百炼 RESTful API（无需引入重型同步 `dashscope` SDK）：
     1. `GET {base_url}/api/v1/uploads?action=getPolicy&model={model}`（带 `Authorization: Bearer {api_key}`）获取 `upload_host`、`upload_dir`、`oss_access_key_id`、`signature`、`policy` 等。
     2. `POST {upload_host}` multipart 表单上传（`file` 字段放最后，`success_action_status=200`），拼出 `oss://{upload_dir}/{filename}`。
     3. `POST {base_url}/api/v1/services/audio/asr/transcription`，Headers 带 `X-DashScope-Async: enable` 与 `X-DashScope-OssResourceResolve: enable`，Body 传 `model`、`input.file_urls=[oss_url]`、`parameters={"diarization_enabled": True}`，拿到 `task_id`。
     4. 间隔轮询 `GET {base_url}/api/v1/tasks/{task_id}`（含总超时保护，如最长 15 分钟），状态变为 `SUCCEEDED` 后拉取 `results[0].transcription_url` JSON，解析 `transcripts[*].sentences[*]` 中的 `begin_time`、`end_time`、`speaker_id`（格式化为 `说话人{speaker_id + 1}`，缺失时兜底 `说话人1`）和 `text`。
3. **Mock 模式（`MockASRProvider`）**：
   - 配置 `ASR_PROVIDER=mock`（测试及无 Key 环境）时，不依赖外网与 `ffmpeg`（若本地无音频文件或传入模拟数据也可直接产出 2~3 条确定性分段），便于 `pytest` 稳定覆盖全链路。

### 4. Markdown 原生解析策略（`app/rag/markdown_parser.py`）

- 逐行扫描 Markdown（保留代码块围栏 ```` ``` ```` 内 `#` 不误判为标题）：
  - 维护当前标题栈（`H1 > H2 > H3` 等），遇到新标题时将前一个缓冲章节写入结果（跳过空白段）。
  - 若全文没有任何标题，则按连续空行划分为若干段落，`heading` 置为 `None`（或文件名）。
  - 空文件或仅空白字符返回空列表 `[]`，不报错。
- 在 `upload_material` 保存 Markdown 资料并提交资料记录后，同步调用解析写入 `material_segments`。

### 5. REST API 契约（均挂载于 `/api/v1`，按 `meeting.created_by == current_user.id` 隔离）

- **资料列表扩展（`GET /meetings/{meeting_id}/materials` 与 `POST /materials` 响应）**：
  - `MaterialItem` 新增：`transcription_status: Literal["none","queued","running","completed","failed"]`、`transcription_task_id: int | None`、`segment_count: int`。
- **发起音视频转写**：`POST /meetings/{meeting_id}/materials/{material_id}/transcribe` -> `202 Accepted`，返回 `TranscriptionTaskItem`。非音视频返回 `422`；已存在任务（`queued`/`running`/`completed`）返回 `409`。
- **重试失败任务**：`POST /meetings/{meeting_id}/transcriptions/{task_id}/retry` -> `202 Accepted`，返回 `TranscriptionTaskItem`。非 `failed` 状态返回 `409`。
- **查询会议转写任务列表**：`GET /meetings/{meeting_id}/transcriptions` -> `200 OK`，返回 `list[TranscriptionTaskItem]`（附带 `original_filename`、`material_type`、`segment_count`）。
- **查询资料原子片段**：`GET /meetings/{meeting_id}/materials/{material_id}/segments` -> `200 OK`，返回 `list[MaterialSegmentItem]`（按 `seq` 升序）。
- **批量保存人工校对片段**：`PATCH /meetings/{meeting_id}/materials/{material_id}/segments`，Body `{"segments": [{"id": int, "speaker": str | None, "text": str}]}` -> `200 OK`，返回更新后的 `list[MaterialSegmentItem]`。

### 6. 前端工作台交互设计

- **Tab 2（`MaterialsTab.tsx`）**：
  - 音视频行：若 `transcription_status === 'none'` 显示「发起转写」按钮（调用后切换至 Tab 3）；否则显示状态徽标与「查看任务」按钮。
  - Markdown 行：显示 `{segment_count} 段`。
- **Tab 3（`TranscriptionsTab.tsx` + `TranscriptEditorView.tsx`）**：
  - 列表视图：展示该会议下所有音视频的转写任务（仅展示发起转写任务的资料，未发起任务的资料只在tab2全量显示）；存在 `queued`/`running` 任务时通过 TanStack Query `refetchInterval: 2000` 自动轮询，全部进入终态后停止轮询。
  - 校对视图：点击已完成任务进入。顶部为返回按钮、文件名与**内嵌音视频播放器**（复用 `requestMaterialAccessToken` 获取受保护流地址）；下方展示带时间戳按钮（`mm:ss`，点击跳转播放器 `currentTime = start_ms / 1000` 并播放）、说话人输入框、正文文本框，顶部提供「保存校对」按钮批量提交 `PATCH`。
  - 严格遵守 Oxlint React 19 规则：不写同步 `useEffect` `setState`，通过组件 `key` 重置或基于 query 数据初始化表单受控草稿。

## Risks / Trade-offs

- **单进程内存后台任务限制**：FastAPI `BackgroundTasks` 在进程异常退出时会中断，已通过启动 `lifespan` 将 `queued`/`running` 收敛为 `failed` + 重试按钮来兜底；阶段 3 可平滑迁往 ARQ + Redis。
- **百炼临时存储 48 小时过期与 100MB 单文件限制**：通过 `ffmpeg` 先转 16kHz 单声道低码率 MP3 再上传，既控制文件体积在几 MB~十几 MB，又保证单声道说话人分离生效。
- **本地未配置 `DASHSCOPE_API_KEY`**：`ASR_PROVIDER=dashscope` 但缺少 Key 时，在任务执行阶段明确置为 `failed` 并提示缺少 `DASHSCOPE_API_KEY`；开发/CI 可用 `ASR_PROVIDER=mock` 跑通全流程。
