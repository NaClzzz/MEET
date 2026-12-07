# Design

## Context

MEET Agent 已完成阶段 1.1（会议与资料管理）和阶段 1.2（音视频转写与 Markdown 原生解析），所有音视频逐字稿和 Markdown 章节均已统一存入 `material_segments` 表；PostgreSQL 17 已在迁移 `0001` 启用 `pgvector` 扩展；`.env.example` 与 `config.py` 已配置百炼 OpenAI 兼容端点（`DASHSCOPE_BASE_URL=.../compatible-mode/v1`）和密钥；前端会议工作台 Tab 4 在 `MeetingsPage.tsx` 留有接入位。业务动机与不做范围见 `proposal.md`。

经实测确认，用户百炼业务空间下：
- `deepseek-v4.1-flash-1017` 支持标准 `/compatible-mode/v1/chat/completions` 非流式调用、嵌套 `response_format: { type: "json_schema", strict: true }`（含数组对象与可空字段），并支持 `enable_thinking` 参数（默认开启思考模式）。
- `qwen3.7-text-embedding-flash` 支持标准 `/compatible-mode/v1/embeddings`，支持 `dimensions=1024`、`encoding_format="float"` 及多条批量输入。

## Goals / Non-Goals

**Goals:**
- 用最小复杂度跑通「选材 -> 异步结构化生成 -> 审阅/条目编辑 -> 同步归档入库 -> 解除归档/覆盖重生成/删除」完整闭环。
- 严格执行「结构化待办（`action_items`）与非结构化语义检索（`knowledge_chunks`）」分离设计，为阶段 1.4 AI 助手向量问答与阶段 2 Critic/HITL/SQL Tool 预留零返工的数据与图骨架。
- 保证状态机与归档数据强一致不变量：`meeting_minutes.status == 'archived'` 当且仅当该会议存在对应的 `action_items` / `knowledge_chunks` 归档数据。

**Non-Goals:**
- 本阶段不接入 LangGraph `AsyncPostgresSaver`、`interrupt()` / `Command(resume=...)`、Critic 自检循环、原文时间戳引用跳转（Citation）或自然语言局部修订。
- 本阶段不实现 AI 助手问答检索接口与运行观测埋点。

## Decisions

### 1. 数据模型与 Alembic 迁移 `0004`

新增三张表（状态列均使用 `VARCHAR(32)` 而非 PostgreSQL ENUM，便于阶段 2 扩展 `revising` 状态）：

1. **`meeting_minutes`（与 `meetings` 1:1 关联）**
   - `id`: PK
   - `meeting_id`: `FK(meetings.id, ondelete="CASCADE")`, `UNIQUE`, `INDEX`
   - `status`: `String(32)`（`generating` | `draft` | `archived` | `failed`）
   - `source_material_ids`: `JSONB`（`list[int]`，记录本次生成勾选的资料 ID）
   - `summary`: `Text`, default `""`（对应 `overview.summary`）
   - `key_decisions`: `JSONB`, default `[]`（对应 `overview.key_decisions: list[str]`）
   - `sections`: `JSONB`, default `[]`（`list[{id, title, overview, detail}]`）
   - `action_items_draft`: `JSONB`, default `[]`（`list[{id, title, assignee, due_date}]`）
   - `error_message`: `Text | None`
   - `archived_at`: `DateTime(timezone=True) | None`
   - `created_at` / `updated_at`: `DateTime(timezone=True)`

2. **`action_items`（归档后同步的结构化待办表）**
   - `id`: PK
   - `meeting_id`: `FK(meetings.id, ondelete="CASCADE")`, `INDEX`
   - `minutes_id`: `FK(meeting_minutes.id, ondelete="CASCADE")`, `INDEX`
   - `client_item_id`: `String(64) | None`（对应草稿条目的稳定 `id`，为阶段 2 增量同步预留）
   - `title`: `Text`, not null
   - `assignee`: `String(64) | None`, `INDEX`
   - `due_date`: `String(64) | None`（容错 `YYYY-MM-DD` 与自然语言时间表达）
   - `status`: `String(16)`, default `"pending"`（为阶段 2 SQL Tool 预留）
   - `created_at` / `updated_at`: `DateTime(timezone=True)`

3. **`knowledge_chunks`（归档后的语义向量知识库表）**
   - `id`: PK
   - `meeting_id`: `FK(meetings.id, ondelete="CASCADE")`, `INDEX`
   - `material_id`: `FK(materials.id, ondelete="SET NULL")`, `INDEX`, nullable（**决策**：删除原资料时保留已归档知识库切片仅置空 `material_id`；删除整场会议时通过 `meeting_id CASCADE` 清理）
   - `source_type`: `String(16)`（`minutes` | `transcript` | `markdown`）
   - `chunk_index`: `Integer`（会议内递增序号）
   - `speaker`: `String(64) | None`
   - `start_ms`: `Integer | None`
   - `end_ms`: `Integer | None`
   - `heading`: `String(255) | None`
   - `content`: `Text`, not null
   - `embedding`: `pgvector.sqlalchemy.Vector(1024)`, not null
   - `created_at`: `DateTime(timezone=True)`
   - **索引**：`CREATE INDEX ix_knowledge_chunks_embedding_hnsw ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)`。选择 `HNSW` 而非 `IVFFlat`，因为 `HNSW` 支持空表直接建索引且对增量插入友好。

*备选方案*：曾考虑 1:N 多份纪要以及 `material_id ON DELETE CASCADE`。放弃 1:N 是为贴合单场会议工作台及阶段 2 `get_meeting_minutes(meeting_id)` 语义；采用 `SET NULL` 是确保知识库沉淀独立于原始大文件生命周期。

### 2. LLM 与 Embedding Provider 架构（`openai` SDK + 可插拔 Mock）

- **选型**：在 `backend/app/providers/llm.py` 与 `backend/app/providers/embedding.py` 中直接封装官方 `openai.AsyncOpenAI`（传入 `http_client=httpx.AsyncClient(timeout=..., trust_env=False)`），而非引入 `langchain-openai`。
  - *理由*：透明掌控 `response_format: { type: "json_schema", strict: true }`、`extra_body={"enable_thinking": ...}`、Windows 直连代理规避与异常信息提取，同时与 `providers/asr.py`、`providers/storage.py` 保持一致的依赖注入风格。
- **配置项与自动回退**（`backend/app/core/config.py` 与 `.env.example`）：
  - `LLM_PROVIDER=openai_compatible`（`openai_compatible` | `mock`）
  - `LLM_MODEL=deepseek-v4.1-flash-1017`
  - `LLM_ENABLE_THINKING=true`（仅在 `LLM_ENABLE_THINKING` 显式配置时通过 `extra_body={"enable_thinking": ...}` 透传）
  - `LLM_API_KEY=` / `LLM_BASE_URL=`（留空回退 `DASHSCOPE_API_KEY` 与规范化至 `/compatible-mode/v1` 的 `DASHSCOPE_BASE_URL`）
  - `EMBEDDING_PROVIDER=openai_compatible`（`openai_compatible` | `mock`）
  - `EMBEDDING_MODEL=qwen3.7-text-embedding-flash`
  - `EMBEDDING_DIMENSIONS=1024`、`EMBEDDING_BATCH_SIZE=16`
  - `EMBEDDING_API_KEY=` / `EMBEDDING_BASE_URL=`（留空依次回退 `LLM_*` 与 `DASHSCOPE_*`）
- **Mock 实现**：`MockLLMProvider` 基于会议标题与片段文本生成确定性结构化纪要；`MockEmbeddingProvider` 基于文本 SHA-256 生成确定性归一化 `1024` 维单位向量，支撑离线 `pytest` 全链路验证。

### 3. 单节点 LangGraph 与结构化输出契约

- 在 `backend/app/agents/minutes_graph/` 构建极简状态图：
  ```text
  START --> generate --> END
  ```
- `MinutesGraphState`（`TypedDict`）包含 `meeting_meta`、`materials_context`、`generated_minutes`。
- LLM 严格 JSON Schema 输出结构（不含 `id` 字段，避免模型生成噪声 ID）：
  ```json
  {
    "overview": {
      "summary": "string",
      "key_decisions": ["string"]
    },
    "sections": [
      { "title": "string", "overview": "string", "detail": "string" }
    ],
    "action_items": [
      { "title": "string", "assignee": "string | null", "due_date": "string | null" }
    ]
  }
  ```
- 后端在解析校验 Pydantic 模型后，为每个 `section` 自动补齐 `sec_<8位hex>`、为每个 `action_item` 补齐 `act_<8位hex>`；草稿编辑保存时保留已有 `id` 并仅对新增条目补齐。
- Prompt 上下文拼接：注入会议主题、起止时间（辅助模型解析相对日期）、主持人、参会人、议程，以及所选资料按 `seq` 排序的 `material_segments`（逐字稿格式化为 `[MM:SS] 说话人: 文本`，Markdown 格式化为 `## heading\n文本`）。

### 4. 异步生成、覆盖重生成与同步归档事务边界

- **REST API 路由（`backend/app/api/v1/minutes.py`）**：
  - `GET /api/v1/meetings/{meeting_id}/minutes`：返回纪要详情（尚无纪要时返回 `null` / `200` 避免控制台 404 噪声，或返回 `404`？采用 **`200` 返回 `MeetingMinutesResponse | null`**，前端可直接区分“未生成”与“会议不存在 404”！跨用户访问会议依然返回 `404`）。
  - `POST /api/v1/meetings/{meeting_id}/minutes/generate`（请求体 `{ material_ids?: list[int] | null }`，返回 `202`）：
    1. 校验会议归属（跨用户 `404`）；校验当前不处于 `generating`（否则 `409`）。
    2. 解析选材：若未传 `material_ids`，选取该会议全部已就绪资料（`material_type == 'markdown'` 且 `segment_count > 0`，或音视频且 `transcription_task.status == 'completed'` 且 `segment_count > 0`）；若指定了 `material_ids`，校验均属于该会议且已就绪；最终无有效资料返回 `422`。
    3. **受理短事务**：若已存在记录且原状态为 `archived`，立即删除该会议的 `action_items` 与 `knowledge_chunks` 并清空 `archived_at`；写入或更新 `meeting_minutes` 为 `status='generating'`、`source_material_ids`、`error_message=None`。
    4. 注册 `BackgroundTasks` 执行后台生成任务：事务外运行 `minutes_graph`，成功则短事务落库覆盖内容并置 `status='draft'`，失败则写 `status='failed'` 与可读 `error_message`（沿用 `_format_task_error` 兜底异常类名）。
  - `PUT /api/v1/meetings/{meeting_id}/minutes`：仅允许 `draft` 状态（否则 `409`）；Pydantic 校验 `overview.summary` 非空、自动剔除空白 `key_decisions` 行、校验每条 `section` 的 `title` 与 `detail` 非空、每条 `action_item` 的 `title` 非空并补齐缺失 `id`。
  - `POST /api/v1/meetings/{meeting_id}/minutes/archive`（同步返回 `200`）：
    1. 仅允许 `draft` 状态（否则 `409`）。
    2. 读取纪要内容及 `source_material_ids` 中仍存在的资料片段（缺失资料自动跳过），通过 `backend/app/rag/chunker.py` 生成 3 类语义块（**不包含待办块**）：
       - 纪要总览块（1 条，`source_type='minutes'`，`heading='纪要总览'`）：拼接 `summary` + `key_decisions` + 各 `section` 的 `title/overview` 速览。
       - 分块纪要详情块（每 `section` 1 条，`source_type='minutes'`，`heading=section.title`）：单块超 `800` 字符时按段落/滑窗（约 `100` 字符 overlap）二次切分。
       - 原始资料切片：逐字稿按约 `500` 字符窗口聚合相邻句（重叠 `1~2` 句），记录首句 `start_ms`、末句 `end_ms`、主说话人或去重拼接说话人；Markdown 按 `heading` 章节成块，超 `600` 字符按段落/滑窗（约 `80` 字符 overlap）切分。
    3. 每块待向量化文本前拼接轻量 Contextual Prefix（如 `[会议: {title} | {source_label}]\n`）。
    4. **事务外**按 `EMBEDDING_BATCH_SIZE`（默认 16）分批调用 `EmbeddingProvider.embed_texts()`。
    5. **单事务内**原子执行：`DELETE action_items` -> `DELETE knowledge_chunks` -> 批量插入 `action_items`（`status='pending'`）-> 批量插入 `knowledge_chunks` -> 更新 `meeting_minutes.status='archived'` 与 `archived_at`。
  - `POST /api/v1/meetings/{meeting_id}/minutes/unarchive`：仅允许 `archived` 状态（否则 `409`）；单事务内删除该会议 `action_items` 与 `knowledge_chunks`、清空 `archived_at`、状态置回 `draft`。
  - `DELETE /api/v1/meetings/{meeting_id}/minutes`：`generating` 状态拒绝（`409`）；单事务内删除 `meeting_minutes`（级联清理 `action_items`）并删除该会议的 `knowledge_chunks`。
- **服务启动恢复**：在 `backend/app/main.py` 的 `lifespan` 中调用 `recover_interrupted_minutes(session)`，将遗留 `generating` 记录收敛为 `failed`。

### 5. 前端组件拆分与交互设计（Tab 4）

- 模块目录 `frontend/src/features/meetings/minutes/`：
  - `api.ts`：TanStack Query hooks（`useMinutesQuery` 在 `status === 'generating'` 时 `refetchInterval: 2000`；`archive` 请求单独设置 `timeout: 60000` 覆盖 `ky` 默认 10s）。
  - `MinutesTab.tsx`：容器与状态分发（空态 / 生成中骨架屏 / 失败卡片 / 阅读态与编辑态切换）。
  - `MinutesToolbar.tsx`：状态 `Badge`、关联资料 `Popover`（点击查看来源文件名列表）、模式 A 操作按钮与删除确认 `Dialog`。
  - `MinutesMaterialSelector.tsx`：复用已就绪资料勾选列表（使用新增 shadcn `checkbox` 组件），供空态与重新生成弹窗共用。
  - `MinutesGenerateDialog.tsx`：重新生成选材弹窗（默认回显上次有效 `source_material_ids`，展示覆盖提示，尤其是 `archived` 态将清空原归档提示）。
  - `MinutesReadView.tsx`：`max-w-4xl` 单栏文档流——纪要总览（无 Card，纯净文档排版）-> 分块纪要概述（`grid-cols-1 md:grid-cols-2` 两列 `Card`，点击 `scrollIntoView({ behavior: 'smooth' })` 定位下方分块）-> 待办事项（复用 `rounded-lg border` 轻量表格）-> `Separator` -> 分块纪要详情（无 Card，章节标题 + 左边框导语 + `react-markdown` / `remark-gfm` 正文）。
  - `MinutesEditorView.tsx`：基于 `react-hook-form` + `zod`：
    - `overview.summary`：`Textarea` 必填；
    - `overview.key_decisions`：仅支持编辑已有条目文本（无增删按钮，清空行保存时自动剔除）；
    - `action_items`：表格内联编辑 + `useFieldArray` 支持「+ 添加待办」与单行删除，保留项 `title` 必填；
    - `sections`：仅支持编辑已有分块的 `title` / `overview` / `detail`（无增删按钮），`title` 与 `detail` 必填；
    - 底部/顶部操作支持「取消」「保存草稿」「保存并归档」（先 `PUT` 再 `POST /archive`）。
- **shadcn/ui 增补**：复用现有 `Badge` / `Button` / `Card` / `Dialog` / `Input` / `Label` / `Popover` / `Separator` / `Textarea`，仅新增 `checkbox` 与 `skeleton`（添加后检查 `from "cn"` 替换为 `from '@/lib/utils'` 并确保无多余依赖）。

## Risks / Trade-offs

- **[思考模式增加生成耗时]** `deepseek-v4.1-flash-1017` 默认开启 `enable_thinking=true`，长会议生成可能耗时 15~60 秒 → 已采用 `BackgroundTasks` 异步生成 + 前端 2s 轮询 + 骨架屏规避超时，同时可通过 `LLM_ENABLE_THINKING=false` 一键切换为快速非思考模式。
- **[归档同步调用外部 Embedding API]** 极长会议（如上百个切片）分批请求 Embedding 可能耗时超过 `ky` 默认 10 秒超时 → 归档请求单独配置 `timeout: 60000`，并在事务外完成全部 Embedding 计算，避免长事务锁表与半残写入。
- **[受理重生成即清旧归档]** 若重生成期间外部 LLM 超时失败，原已归档记录已被清理需再次重试 → 通过弹窗明确告知并在 `failed` 态保留一键重试按钮，换取整个系统零脏态和极简状态机不变量。
- **[严格 JSON Schema 对第三方兼容模型的适配]** 未来切换不支持 `strict: true` `json_schema` 的小模型时可能报错 → 在 `OpenAICompatibleLLMProvider` 中以 `json_schema`（`strict: true`）为主路径，错误提示清晰透出，后续按需扩展回退策略。

## Migration Plan

1. 在 `backend/` 通过 `uv add langgraph openai pgvector` 安装依赖并锁定 `uv.lock`。
2. 新增 Alembic 迁移 `0004_add_minutes_action_items_and_chunks.py`（依赖 `0003`），执行 `uv run alembic upgrade head` 建表与 HNSW 索引；回滚执行 `alembic downgrade 0003` 即可干净删除三张新表。
3. 在 `.env.example` 与 `config.py` 补齐 `LLM_*` / `EMBEDDING_*` 默认配置（无需改动现有 `.env` 中已有的 `DASHSCOPE_API_KEY` 与 `DASHSCOPE_BASE_URL` 即可直连运行）。
4. 前端新增 shadcn `checkbox` 与 `skeleton` 组件，完成 `minutes/` 目录开发并替换 `MeetingsPage.tsx` Tab 4 占位。
