# Proposal

## Why

当前 MEET Agent 已完成会议管理、资料上传与音视频转写/Markdown 解析、结构化会议纪要生成与一键归档（含 `pgvector` 1024 维知识切片入库与待办总览），但「AI 助手」页面仍为空壳占位，已沉淀的向量知识库尚无法被检索与问答消费。本变更补齐阶段 1 MVP 的最后一环，基于现有 `knowledge_chunks` 向量表与 FastAPI SSE 实现流式 RAG 对话，让「创建会议 → 上传资料 → 生成纪要 → 归档入库 → AI 流式问答」全链路真正跑通。

## What Changes

- **后端 RAG 检索与 SSE 流式问答接口**：
  - 新增 `GET /api/v1/chat/meetings`，返回当前登录用户已归档且具备知识切片的会议列表（含切片数、会议基础元信息与归档时间），支撑前端知识范围选择。
  - 新增 `POST /api/v1/chat/stream`，基于 `EmbeddingProvider` 将用户提问向量化，利用 `pgvector` 余弦距离检索当前用户知识范围（全部已归档会议或指定 `meeting_ids`）内 Top-K 切片，随后通过 FastAPI `StreamingResponse`（`text/event-stream`）依次推送 `sources`、`delta`、`done`、`error` 事件。
  - 扩展 `LLMProvider` 增加流式对话能力（支持 `openai_compatible` 流式 Chat Completions 与离线 `mock` 确定性流式输出），并新增独立配置 `CHAT_LLM_ENABLE_THINKING`（默认 `false`）与 `CHAT_RAG_TOP_K`（默认 `6`），不影响纪要生成默认开启的思考模式。
  - 严格执行用户数据隔离：跨用户或不存在的 `meeting_ids` 返回 `404`；当前知识范围无可用切片时直接流式返回无资料提示而不调用 LLM，避免幻觉。
- **前端「AI 助手」流式对话体验**：
  - 采用官方 shadcn `base-nova`（`@base-ui/react`）`collapsible` 组件 + 轻量 `use-stick-to-bottom` 滚动管理 + 精简业务组件，将 [AssistantPage.tsx](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/features/assistant/AssistantPage.tsx) 升级为完整的内存态单会话 RAG 问答工作台。
  - 左侧边栏提供「新对话（清空上下文并中断进行中的流）」与已归档会议多选范围控制（默认全选「全部已归档会议」）；无已归档会议时展示引导并禁用发送。
  - 右侧对话区通过原生 `fetch` + `ReadableStream` + `AbortController` 消费 SSE（附带最近 6 轮上下文，支持生成中点击「停止」中断），用 `react-markdown` + `remark-gfm` 渲染回答正文，并在每条 AI 回复下方提供默认折叠的「参考来源 (N)」列表（可展开预览切片内容或跳转至对应会议纪要）。
  - 在会议归档、解除归档、重新生成、删除纪要或更新/删除会议后同步失效已归档会议范围缓存；切换演示账号时自动清空内存态对话与范围勾选。

## 不做范围（Out of Scope）

- 不做对话持久化与历史会话列表（不新增 `chat_sessions` / `chat_messages` 数据表，本次保持 0 数据库迁移）。
- 不做 Hybrid Search（PostgreSQL 全文检索融合 / RRF 精排）与 LLM Query 改写（留待阶段 2）。
- 不做 Tool Calling 与多工具编排（如待办 SQL 查询 `query_action_items`、读取完整纪要 `get_meeting_minutes` 等，留待阶段 2）。
- 不做正文内 `[1][2]` 句级引用标注与逐字稿时间戳联动播放（本次仅在回复底部展示检索命中的轻量参考来源卡片与会议纪要跳转）。
- 不做对话思考过程流式透出（`CHAT_LLM_ENABLE_THINKING` 默认 `false`）。
- 不做运行观测埋点入库（Token、TTFT、Trace 看板留待阶段 3）。
- 不引入 Radix UI 或 Vercel AI SDK（`ai` / `@ai-sdk/react`）。

## Capabilities

### New Capabilities

- `rag-chat`: 基于 `pgvector` 余弦向量检索与 FastAPI SSE 的会议知识库流式问答能力，覆盖已归档会议范围查询、用户隔离检索、流式回答与轻量参考来源展示、前端内存态单会话与流式中断交互。

### Modified Capabilities

<!-- 无既有主规范需求变更 -->

## Impact

- **后端代码**：
  - 配置与环境模板：`backend/app/core/config.py`、`.env.example`（新增 `CHAT_LLM_ENABLE_THINKING`、`CHAT_RAG_TOP_K`）。
  - Provider 扩展：`backend/app/providers/llm.py`（新增 `stream_chat_completion` 抽象与 `openai_compatible` / `mock` 实现）。
  - 新增模块：`backend/app/schemas/chat.py`、`backend/app/rag/retriever.py`、`backend/app/services/chat_service.py`、`backend/app/api/v1/chat.py`，并在 `backend/app/api/v1/router.py` 注册路由。
  - 后端测试：`backend/tests/test_chat.py`（覆盖已归档范围查询、SSE 事件流、多轮上下文、`meeting_ids` 过滤、空知识库兜底、跨用户 404 隔离）。
- **前端代码与依赖**：
  - 依赖与基础组件：安装 `use-stick-to-bottom`，通过 shadcn CLI 添加 `base-nova` 版 `frontend/src/components/ui/collapsible.tsx`。
  - 新增类型与模块：`frontend/src/types/chat.ts`、`frontend/src/lib/sse.ts`、`frontend/src/features/assistant/{api.ts,ScopeSidebar.tsx,ChatMessageList.tsx,ChatMessageItem.tsx,ChatComposer.tsx}` 并重写 `AssistantPage.tsx`。
  - 缓存联动：`frontend/src/features/meetings/minutes/api.ts`、`frontend/src/features/meetings/api.ts` 在相关 mutation 成功后失效 `['chat-meetings']`。
- **数据库**：无 Schema 变更与 Alembic 迁移，直接复用现有 `knowledge_chunks`、`meeting_minutes`、`meetings` 表。
