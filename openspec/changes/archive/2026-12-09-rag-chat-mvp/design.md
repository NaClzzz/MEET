# Design

## Context

当前 MEET Agent 已完成阶段 1.1~1.3 与「待办总览」，数据库已具备 `knowledge_chunks` 表（1024 维 `Vector(1024)` + 余弦 HNSW 索引）、`meeting_minutes` 表（`status='archived'` 与知识切片严格 1:1 对应）以及 `meetings` 表（`created_by` 强隔离）。后端已具备可插拔的 `EmbeddingProvider` 与 `LLMProvider`（支持 `openai_compatible` 百炼接口与离线 `mock` 模式）；前端采用 Vite+ + React 19 + Tailwind CSS v4 + shadcn/ui `base-nova`（`@base-ui/react`，无 Radix UI），已安装 `react-markdown`、`remark-gfm`、TanStack Query 与 Zustand。

变更动机与业务范围见 [proposal.md](file:///d:/Codes/Projects/Portfolio-Project/MEET/openspec/changes/rag-chat-mvp/proposal.md)，行为契约见 [spec.md](file:///d:/Codes/Projects/Portfolio-Project/MEET/openspec/changes/rag-chat-mvp/specs/rag-chat/spec.md)。

## Goals / Non-Goals

**Goals:**
- 以零数据库迁移的方式打通 `pgvector` 检索 + FastAPI SSE 流式问答闭环。
- 保障数据库连接池健康：在开启长生命周期 SSE 流之前完成全部鉴权、范围校验与向量检索，不占用 DB 连接等待 LLM 输出。
- 保持 LLM 流式配置与纪要生成解耦，对话默认关闭思考模式以获得更低首字延迟（TTFT）。
- 前端严格遵循 `base-nova`（`@base-ui/react`）体系，不引入 Radix UI 或 Vercel AI SDK，同时具备专业级流式滚动与中断体验。

**Non-Goals:**
- 不引入 LangGraph 对话图或会话持久化表（阶段 2 按需为 RAG 增加轻量 Tool 调用，再按需演进）。
- 不做全文检索融合、RRF 重排、Query 改写或句级引用定位。

## Decisions

### 1. API 契约与前置 DB 释放策略

新增路由模块 `backend/app/api/v1/chat.py`，挂载于 `/api/v1/chat`：

- `GET /api/v1/chat/meetings`
  - 查询 `Meeting` JOIN `MeetingMinutes`（`status == 'archived'`）JOIN `KnowledgeChunk`（按 `meeting_id` 聚合 `COUNT(knowledge_chunks.id) > 0`），过滤 `Meeting.created_by == current_user.id`，按 `COALESCE(MeetingMinutes.archived_at, Meeting.updated_at) DESC, Meeting.id DESC` 排序。
  - 返回 `list[ChatMeetingScopeItem]`：`id`, `title`, `start_time`, `end_time`, `host`, `chunk_count`, `archived_at`。
- `POST /api/v1/chat/stream`
  - 请求体 `ChatStreamRequest`：
    - `query: str`（去除空白后 1~4000 字符）
    - `meeting_ids: list[int] | None = None`（`None` 或空列表表示全部已归档会议；去重保序）
    - `history: list[ChatHistoryMessage] = []`（仅允许 `role in ("user", "assistant")`，单条非空；服务端自动截断保留最近 12 条即 6 轮上下文）
  - **关键决策：在返回 `StreamingResponse` 之前完成鉴权、范围归属校验、Query Embedding 与 `pgvector` Top-K 检索**。
    - 理由：一方面确保 `401` / `404` / `422` 错误能以标准 HTTP JSON 状态码返回；另一方面让 FastAPI 依赖注入的 `AsyncSession` 在进入可能耗时 10~30s 的 SSE 流之前完成查询（或在路由内显式结束事务释放连接），避免并发流式对话耗尽连接池。
    - 替代方案：在 SSE 生成器内部打开 DB 会话并先推 `status: retrieving` 事件。因向量化 + pgvector HNSW 检索仅约 150~400ms，前端点击发送后即刻渲染「检索与思考中」占位态即可覆盖等待感知，无需在流内持有 DB 会话。

### 2. pgvector 检索与防幻觉策略

新建 `backend/app/rag/retriever.py`：
- 使用 `KnowledgeChunk.embedding.cosine_distance(query_vector)` 计算余弦距离，相似度定义为 `score = max(0.0, min(1.0, 1.0 - float(distance)))`。
- SQL 过滤：`KnowledgeChunk.meeting_id == Meeting.id`、`Meeting.created_by == user_id`，且当 `meeting_ids` 非空时追加 `KnowledgeChunk.meeting_id.in_(meeting_ids)`；按 `distance ASC, KnowledgeChunk.id ASC` 排序，`LIMIT settings.chat_rag_top_k`（默认 `6`）。
- **不设硬相似度阈值**：离线 `MockEmbeddingProvider` 基于 SHA-256 哈希生成的 1024 维向量余弦相似度接近 `0`，硬阈值会导致离线测试全部过滤为空；同时中文短问句在真实 Embedding 下的分数分布较宽。因此采用「Top-K 召回 + 严格 System Prompt 约束（仅依据参考片段作答，未提及明确说明未找到）+ 0 切片直接兜底」的组合策略。
- 当检索结果为空（0 条切片）时，直接通过 SSE 返回 `sources: []` + 固定兜底 `delta`（「当前知识范围下未检索到相关会议资料，请确认目标会议已归档后重试。」）+ `done`，不消耗 LLM 调用且杜绝幻觉。

### 3. SSE 帧协议与 LLM 流式扩展

- 响应类型：`StreamingResponse(..., media_type="text/event-stream")`，附带响应头 `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`。
- 标准 SSE 事件格式（`event: <name>\ndata: <json>\n\n`）：
  - `sources`：`{"items": [{chunk_id, meeting_id, meeting_title, source_type, heading, speaker, start_ms, end_ms, snippet, score}]}`（`snippet` 截取切片正文前 240 字，避免超大 JSON 帧）
  - `delta`：`{"content": "..."}`
  - `done`：`{}`
  - `error`：`{"message": "..."}`
- 扩展 `LLMProvider`（[llm.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/providers/llm.py)）：
  - 新增抽象方法 `stream_chat_completion(messages: list[dict[str, str]], enable_thinking: bool | None = None) -> AsyncIterator[str]`。
  - `OpenAICompatibleLLMProvider` 使用 `AsyncOpenAI` + `httpx.AsyncClient(trust_env=False)` 发起 `stream=True` 请求，仅透出 `delta.content` 文本块；按配置传入 `extra_body={"enable_thinking": enable_thinking}`（当为 `None` 时省略）。在生成器 `finally` 中妥善关闭流与客户端，兼容客户端提前断连（`asyncio.CancelledError`）。
  - `MockLLMProvider` 基于最后一条用户提问与上下文中提取的会议/片段关键词，分片 `yield` 确定性中文 Markdown 回答，支撑自动化测试与离线演示。
- 配置扩展（[config.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/core/config.py) & [.env.example](file:///d:/Codes/Projects/Portfolio-Project/MEET/.env.example)）：
  - `chat_llm_enable_thinking: bool | None = False`（对话默认关闭思考模式，复用解析器支持空字符串回退 `None`）。
  - `chat_rag_top_k: int = 6`（校验范围 `>= 1`）。

### 4. 前端组件方案（shadcn `base-nova` 原语 + `use-stick-to-bottom`）

- **为何不直接安装 Vercel AI Elements 或完整 Prompt Kit**：
  - Vercel AI Elements 强依赖 Radix UI 与 `ai ^6` SDK，与本项目的 `base-nova`（`@base-ui/react`）和 FastAPI SSE 协议存在双重冲突。
  - Prompt Kit 中 `PromptInput`/`Message`/`Source` 使用 Radix 风格 `Tooltip`/`HoverCard`（`asChild`），需手工改写。
- **选定方案**：
  - 通过 shadcn CLI 安装官方 `base-nova` 版 `collapsible`（`frontend/src/components/ui/collapsible.tsx`，注意修正 `cn` 导入路径为 `@/lib/utils` 并确认不残留 `cn` 依赖）。
  - 安装轻量滚动库 `use-stick-to-bottom`，在消息流容器内实现流式自动贴底、用户上滚解除贴底与悬浮「回到底部」按钮。
  - 新建通用 SSE 客户端 `frontend/src/lib/sse.ts`：封装原生 `fetch` + `TextDecoder` + 行缓冲解析器（兼容 `\r\n` 与跨 TCP 分包切分），自动附带 Zustand 中的 `Bearer` JWT，遇 `401` 调用 `useAuthStore.getState().clearAuth()`，非 2xx 读取 `detail` 抛出错误，支持 `AbortSignal` 立即取消。
  - 业务模块拆分 `frontend/src/features/assistant/`：
    - `api.ts`：`fetchChatMeetings`、`useChatMeetingsQuery`、`streamChat`（包装 `/api/v1/chat/stream` 事件回调）。
    - `ScopeSidebar.tsx`：左侧 240px 栏，顶部「新对话」按钮，下方「全部已归档会议」切换项 + 已归档会议复选框列表（无数据时显示空态与跳转 `/meetings` 链接）。
    - `ChatMessageList.tsx`：使用 `useStickToBottom` 的消息滚动容器、空态提示与右下角回底按钮。
    - `ChatMessageItem.tsx`：用户消息气泡与 AI 回复区（`react-markdown` + `remark-gfm`，流式等待占位，错误提示条，以及默认折叠的 `Collapsible`「参考来源 (N)」列表，每条展示会议主题、来源徽标、标题/时间区间、片段预览与跳转 `/meetings?meetingId=<id>&tab=minutes` 链接）。
    - `ChatComposer.tsx`：自适应高度 `Textarea`（`Enter` 发送、`Shift+Enter` 换行、中文输入法组合态 `isComposing` 防误触），发送中切换为「停止」按钮。
    - `AssistantPage.tsx`：组合左右双栏，维护内存态 `messages` 与 `selectedMeetingIds`，监听 `user?.id` 变化（切换演示账号）时自动 `abort` 在途流并清空会话与范围选择；当 `selectedMeetingIds` 包含已失效（被解除归档/删除）的会议 ID 时自动剔除。
  - 缓存联动：在 [minutes/api.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/features/meetings/minutes/api.ts) 与 [meetings/api.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/features/meetings/api.ts) 的相关 mutation `onSuccess` 中补充 `invalidateQueries({ queryKey: ['chat-meetings'] })`。

## Risks / Trade-offs

- **[SSE 跨分包截断或代理缓冲]** → 前端 SSE 解析器使用字符缓冲区按 `\n\n`（兼容 `\r\n\r\n`）切分事件帧，后端设置 `Cache-Control: no-cache` 与 `X-Accel-Buffering: no`，Vite 开发代理直接转发流式响应。
- **[客户端中途取消导致后端协程异常日志]** → 后端 SSE 生成器显式捕获 `asyncio.CancelledError` 并静默退出，确保 `httpx.AsyncClient` 与 OpenAI 流在 `async with` 中安全释放。
- **[会议在前端停留在 AI 助手页期间被解除归档或删除]** → 发送前校验选中 ID，后端返回 `404` 时前端展示明确错误提示并自动触发 `['chat-meetings']` 刷新；列表刷新后自动清理已不在已归档列表中的勾选 ID。
- **[长对话上下文超出模型窗口]** → 后端对 `history` 硬截断保留最近 12 条（6 轮）且单条限长，保证 Prompt 体积可控。
- **[未归档会议的待办或草稿无法被检索]** → 属于预期边界，前端在无已归档会议时给出清晰指引前往「会议工作台」归档；待办结构化查询将在阶段 2 通过 `query_action_items` Tool 补齐。
