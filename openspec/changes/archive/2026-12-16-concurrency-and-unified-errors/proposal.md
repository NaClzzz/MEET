# Proposal

## Why

前期代码审查暴露了纪要生成与编辑链路中的并发竞态问题，经全仓排查发现，音视频转写、待办总览同步、大文件上传与服务启动种子等模块均存在同构的并发隐患（无行锁 check-then-act、隐式外键锁死锁风险、后台任务缺少执行令牌导致迟到覆盖、归档期间输入漂移、JSONB 丢失更新等）。同时，前后端错误处理缺乏统一契约与反馈分层：后端存在多种不统一的错误响应形态（含 Pydantic 422 数组、裸文本 500 与未脱敏上游异常），前端则分散硬编码文案、将列表查询错误伪装为空态、多处 `mutateAsync` 缺少错误捕获、缺乏会话代次隔离导致迟到 401/旧 mutation 跨账号串台，且 `ky` 默认超时/重试与 TanStack Query 默认重试策略存在隐性风险。现在统一完成并发一致性与错误处理专项治理，可为后续 HITL 修订与 RAG 升级奠定稳定的工程基座。

## What Changes

- **全链路后端并发一致性治理（单应用 Worker 冷启动恢复模型）**：
  - 建立严格自顶向下的短事务行锁顺序：同会议全部写操作统一先锁所属 `Meeting`（如 `Meeting → Material → TranscriptionTask`、`Meeting → MeetingMinutes → ActionItem`），彻底消除 PostgreSQL 隐式外键锁（`FOR KEY SHARE`）引发的死锁；严禁在外部模型调用、ASR 转写、向量化或文件流传输期间持锁。
  - 新增数据库迁移，为 `meeting_minutes` 引入 `generation_id`、为 `transcription_tasks` 引入 `run_id`：纪要启动加载前与阶段/完成/失败写回均校验 `generation_id + generating`；转写启动切态、进度、终态写回（锁 `Meeting → Material → TranscriptionTask`）与失败标记均校验 `run_id` 与合法状态，重试时清空旧 `external_task_id`/`duration_ms`。
  - 强化归档三阶段输入快照复核（覆盖会议标题、纪要版本、参与资料与片段指纹）：向量化期间删除资料时成对过滤对应切片与向量平滑跳过，标题/纪要/逐字稿变化则返回 `409`。
  - 统一保护待办总览↔纪要 `action_items_draft` JSONB 同步、大文件上传中途删会议外键转 `404` 并清理文件，以及演示账号种子 `ON CONFLICT DO NOTHING` 幂等写入。
- **BREAKING 后端统一错误响应信封与全局异常处理**：
  - 彻底移除零散的 `{"detail": ...}` 错误结构，所有 HTTP 4xx/5xx、422 校验错误、中间件 413 限流与未捕获异常统一返回纯净结构化 JSON：`{"code": string, "message": string, "fields": FieldError[] | null, "request_id": string}`，并在响应头返回与暴露 `X-Request-Id`。
  - 通过外层纯 ASGI 包装（`RequestIdMiddleware` → `CORSMiddleware` → `FastAPI`）确保未捕获 `500` 与 `413` 均携带 CORS 头与 `X-Request-Id`；统一规范 422 `fields` 字段路径与 Schema 一致性；对上游 LLM/ASR/Embedding/SSE 异常进行受控中文消息脱敏；同步更新 SSE `error` 事件为 `{"code", "message", "request_id"}` 并迁移现有后端测试中的 3 处错误 `"detail"` 断言（严禁修改纪要分块正文 `detail` 字段）。
- **前端统一请求错误处理、分层 UI 反馈与并发修复**：
  - 在 HTTP（`ky@2.2.0` 基于 `beforeError` + `error.data`）与 SSE（`fetch`）基础层统一归一化输出 `ApiError`，收敛 `ky` 超时与重试策略（放宽大文件上传超时）及 TanStack Query 智能重试策略（4xx 不重试，轮询遇终止性 4xx 自动停止）。
  - 引入 `sessionEpoch`（会话代次）与统一 `invalidateSession()`，确保旧账号迟到 401/mutation 回调绝不误清或污染新账号，资料短效票据 401 不退出业务登录。
  - 引入 shadcn `sonner` Toast（不依赖 `next-themes`）承载瞬时动作失败与 409 冲突提示；抽取统一 `QueryErrorState` 覆盖全站列表/详情与剩余错误入口（含预览、媒体票据、顶栏切账号与认证恢复）；表单与登录页保留内联错误并透出真实原因；明确 SSE 终态协议（`done`/`error` 互斥，区分主动中止与异常 EOF）。
  - 修复前端并发与草稿丢失隐患：409 按跨资源矩阵刷新权威缓存同时保护编辑态未保存草稿（稳定编辑器 `key`、dirty 防重置、逐字稿保存防新输入丢失）；`MaterialsTab` 补齐 `key={activeMeeting.id}` 并拦截切会议后的旧转写回跳；会议删除弹窗固定目标；待办总览实现行级 pending 互斥、最后一条删除失败分组恢复与可靠最终刷新。

## 不做范围（Out of Scope）

- 不引入 Redis 分布式锁或 Celery/RQ 独立消息队列（仍采用单库 PostgreSQL 行锁 + 令牌条件更新 + FastAPI 后台任务）。
- 基于单应用 Worker 冷启动恢复模型，不实现多 Worker 活跃任务租约心跳或多实例热重启零停机恢复。
- 不做客户端编辑基线乐观锁（如 HTTP `ETag`/`If-Match` 或 `PUT /minutes` 校验客户端 `expected_updated_at`）：同 `draft` 状态并发编辑维持最后写入生效，仅保护跨状态冲突与前端未保存草稿不被自动刷新冲掉。
- 不对 `FileResponse` 原生 Range 错误做自定义封装（`P1-02`），不改动待办表 `client_item_id` 唯一约束模型（`P1-06`）。
- 不修改纪要双层 Critic 审阅 Prompt、打分策略或空消息语义容错逻辑（`P1-03`），不调整 Tab 4 窄屏右栏高度布局（`P1-08`）。
- 不新增业务功能（如 HITL 自然语言局部修订、Hybrid RAG、可观测看板等），不引入国际化（i18n）框架。

## Capabilities

### New Capabilities
- `error-handling`: 定义前后端统一的错误响应契约（`{ code, message, fields, request_id }`）、请求链路追踪标识、外层纯 ASGI 全局异常拦截与上游脱敏机制，以及前端统一 `ApiError` 归一化、`sessionEpoch` 会话隔离、三层 UI 错误反馈、编辑草稿保护、待办精准回滚与 409 跨资源缓存同步规范。

### Modified Capabilities
- `minutes-generation`: 补充纪要全写路径按 `Meeting` 行锁互斥、基于 `generation_id` 的启动与落库所有权校验、归档三阶段输入快照复核（已删资料跳过、内容变更返回 `409`）及待办跨表同步一致性要求。
- `transcription-and-parsing`: 补充音视频转写任务发起、重试、终态写回与片段编辑统一按 `Meeting → Material → TranscriptionTask` 行锁互斥、基于 `run_id` 的后台所有权校验、重试清空旧运行字段及转写进行中拒绝编辑要求。
- `material-management`: 补充资料上传落库加 `Meeting` 锁与会议并发删除时回滚清理并返回 `404` 的一致性要求，以及前端切换会议时 `MaterialsTab` 状态隔离与旧异步转写回调防回跳要求。
- `rag-chat`: 将 SSE 流内 `error` 事件负载对齐统一脱敏结构（`code`、`message`、`request_id`），并明确流终态互斥（`done`/`error`）、主动中止与异常 EOF 区分及预流 `404` 刷新范围要求。

## Impact

- **后端代码**：`backend/app/main.py`、`backend/app/core/middleware.py`、新增 `backend/app/core/errors.py`、`backend/app/core/seed.py`、`backend/app/models/{meeting_minutes,transcription_task}.py`、新增 Alembic 迁移 `0006`、`backend/app/schemas/{meeting,minutes,action_item}.py`、`backend/app/services/{minutes,transcription,action_item,material,meeting,chat}_service.py`、`backend/app/api/v1/{minutes,transcriptions,materials,chat}.py` 及 `backend/tests/` 3 处错误 `"detail"` 断言迁移与新增并发/错误回归测试。
- **前端代码**：新增 `sonner` 依赖与 `frontend/src/components/ui/sonner.tsx`、`frontend/src/components/QueryErrorState.tsx`、`frontend/src/lib/apiError.ts`，改造 `frontend/src/lib/{http,sse}.ts`、`frontend/src/stores/authStore.ts`、`frontend/src/app/{Providers,AppLayout,ProtectedRoute}.tsx`，以及 `auth`、`meetings`、`minutes`、`action-items`、`assistant` 全部 API Hooks 与页面组件。
- **兼容性影响（BREAKING）**：后端所有错误 JSON 响应从 `{"detail": ...}` 迁移为 `{"code", "message", "fields", "request_id"}`，前后端将在同一次变更内同步升级。
