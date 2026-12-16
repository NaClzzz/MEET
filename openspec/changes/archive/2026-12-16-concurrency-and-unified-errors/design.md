# Design

## Context

本变更面向 MEET 全栈应用（FastAPI 0.165 + Starlette 1.10 + SQLAlchemy 2.1 Async + PostgreSQL 17/pgvector + React 19 + TanStack Query 5 + `ky@2.2.0` + shadcn/ui `base-nova`），动机与范围见 [proposal.md](./proposal.md)。

当前架构约束与经源码核实的基线事实：
- **单应用 Worker 执行模型**：后台长任务（音视频 ASR 转写、纪要双层 Critic LangGraph 生成）运行在单个 FastAPI 应用进程的 `BackgroundTasks` 异步协程中，服务冷启动时通过 `lifespan` 执行全量中断任务恢复；前端通过 2 秒轮询同步状态。
- **错误断言基线**：扫描 `backend/tests/*.py` 确认实际读取错误响应 `response.json()["detail"]` 的断言仅有 **3 处**（`test_chat.py:403`、`test_materials.py:270`、`test_minutes.py:601`）；其余 8 处匹配到的 `"detail"` 均属于纪要分块业务正文，严禁误改。
- **前端技术约束**：`ky@2.2.0` 的 `BeforeErrorHook` 签名为 `(state: BeforeErrorState) => Error | Promise<Error>`，支持直接返回自定义 `ApiError`，但 `HTTPError.data` 已在 hook 前解析且原始响应体已消费；`frontend/tsconfig.json` 采用 project references（`files: []`），完整类型检查需运行 `pnpm exec tsc -b`。

## Goals / Non-Goals

**Goals:**
- 建立全仓统一、可证明无死锁的自顶向下短事务行锁协议（同会议写操作统一先锁 `Meeting`）与后台任务所有权令牌机制，并保证归档输入快照与最终索引一致，且绝不在外部长 I/O 期间持锁。
- 建立前后端一致的纯净结构化错误契约 `{ code, message, fields, request_id }`、外层纯 ASGI 链路追踪与 CORS 包装、受控上游异常脱敏及统一 422 字段规范。
- 建立前端统一 `ApiError`、`sessionEpoch` 会话代次隔离、三层错误反馈、编辑态草稿保护、SSE 终态协议、待办精准回滚与 409 跨资源刷新矩阵。

**Non-Goals:**
- 不引入 Redis 分布式锁、外部消息队列或多 Worker 活跃任务租约心跳。
- 不改造正常（2xx）业务响应结构。
- 不为 `PUT /minutes` 新增客户端编辑基线参数（同 `draft` 状态并发编辑维持最后写入生效，前端聚焦保护未保存草稿不被自动刷新销毁）。
- 不对 `FileResponse` 原生 Range 错误做自定义封装，不改动待办表 `client_item_id` 唯一约束。

## Decisions

### 1. 后端纯净错误信封、外层纯 ASGI 包装与脱敏规范（方案 B）

**决策**：新建 `backend/app/core/errors.py`，彻底移除 `{"detail": ...}`，所有 HTTP 错误响应统一为：

```json
{
  "code": "CONFLICT",
  "message": "纪要正在生成中，请勿重复提交",
  "fields": null,
  "request_id": "req_9f3c2a1b4d5e"
}
```

- **外层纯 ASGI 包装（解决 FastAPI `ServerErrorMiddleware` 绕过用户中间件问题）**：
  - `app.add_middleware()` 注册的中间件位于 `ServerErrorMiddleware` 内侧，未捕获 `500` 冒泡后会丢失 CORS 与 `X-Request-Id`。
  - 改为显式外层纯 ASGI 包装（严禁使用 `BaseHTTPMiddleware`，避免影响 SSE 流式响应）：
    ```text
    RequestIdMiddleware (纯 ASGI：写入 scope["state"]["request_id"]、ContextVar 令牌与 http.response.start 头)
      -> CORSMiddleware (包装整个 FastAPI 应用，显式配置 expose_headers=["X-Request-Id"])
        -> fastapi_app (FastAPI 实例：含 ServerErrorMiddleware -> RequestBodySizeLimitMiddleware -> ExceptionMiddleware -> Router)
    ```
  - 模块保留内部 `fastapi_app` 引用（并在包装入口或代理属性上兼容测试对 `dependency_overrides` 的访问，或明确测试覆盖入口），确保现有测试夹具平滑兼容。
  - `500` 响应验证测试使用 `httpx.ASGITransport(app=..., raise_app_exceptions=False)` 携带合法 `Origin` 断言 `Access-Control-Allow-Origin`、`Access-Control-Expose-Headers`、`X-Request-Id` 与 JSON `request_id` 一致。
- **自定义异常与全局处理器**：
  - 定义 `AppError(status_code, code, message, fields=None, headers=None)`。
  - 注册 4 类处理器：`AppError`、`StarletteHTTPException`（保留原始 `headers`，按状态码映射标准 `code`）、`RequestValidationError`（`422 VALIDATION_ERROR`）与兜底 `Exception`（记带 `request_id` 的 `logger.exception`，返回 `500 INTERNAL_ERROR` 脱敏文案）。
- **422 字段路径与 Schema 对齐（`P1-08`）**：
  - Pydantic 校验错误将 `loc` 归一化为点号路径（如 `("body", "title")` → `"title"`、`("body", "sections", 0, "detail")` → `"sections.0.detail"`、`("body",)` → `"_root"`、查询参数 `("query", "q")` → `"q"`），转换为可读中文 `message`，过滤 `input`/`ctx` 敏感或内部文本；业务手动 422 返回 `code = "VALIDATION_ERROR"`，可选附带明确 `fields`（或 `fields: null`）。
  - 同步收紧 Schema 与数据库非空/长度约束一致：`MeetingUpdate` 禁止对非空列（`title`、`host`、`participants`、`agenda`）传入显式 `null`；会议时间比较统一归一化时区；待办请求 Schema 对 `assignee`、`due_date`、`client_item_id` 对齐 `max_length=64`。
- **上游异常脱敏（`P1-07`）**：
  - 严禁将模型、ASR、Embedding、SDK 或数据库原始 `str(exc)` 直接返回给 HTTP 502、SSE `event: error` 或前台 `error_message`；仅允许已审核业务文案与受控中文错误映射对外暴露，原始异常堆栈与细节写入服务端日志并关联 `request_id` 或任务令牌。
  - `chat_service.prepare_chat_context()` 除 `TimeoutError`、`EmbeddingError` 外，兜底捕获全部上游 SDK 异常统一映射为脱敏 `502 BAD_GATEWAY`。
  - SSE `event: error` 负载统一为 `{"code": "LLM_STREAM_ERROR", "message": "受控中文提示", "request_id": "..."}`。

---

### 2. 全链路自顶向下短事务行锁协议与归档输入快照复核

**决策**：由于 `TranscriptionTask` 与 `MaterialSegment` 同时存在 `meeting_id -> meetings.id` 与 `material_id -> materials.id` 两个外键，PostgreSQL 插入子表时会在 `Meeting` 上隐式加 `FOR KEY SHARE`（与 `delete_meeting` 的 `Meeting FOR UPDATE` 冲突）。为彻底消除隐式外键锁死锁，**同会议全部写路径统一先锁所属 `Meeting`**，外部 I/O 绝不持锁：

| 写路径 | 严格锁顺序 | 保护目标 |
|---|---|---|
| 修改/删除会议 | `Meeting` | 串行化会议改删与全会议子写操作 |
| 上传资料最终落库 | `Meeting` → INSERT `Material`/`Segment` | 消除删会议死锁与外键 500 |
| 删除资料 | `Meeting` → `Material` | 与转写、片段校对、归档提交互斥 |
| 创建/重试转写任务 | `Meeting` → `Material` → `TranscriptionTask` | 消除 `uq_material_id` 500、双启任务与删会议死锁 |
| 人工校对逐字稿片段 | `Meeting` → `Material` → 校验非 `queued`/`running` → 更新片段 | 拦截转写期并发编辑返 `409` |
| 转写终态写回 | `Meeting` → `Material` → `TranscriptionTask` | 消除终态写回与删除/恢复竞态 |
| 纪要全写路径（受理生成/编辑/解除归档/删除） | `Meeting` → `MeetingMinutes` | 消除 `uq_meeting_id` 500、双启任务与状态交错 |
| 纪要归档最终提交（Phase 3） | `Meeting` → `MeetingMinutes`（+ 校验参与资料/片段快照） | 保证归档正文、标题、待办与知识切片强一致 |
| 待办新增/删除 | `Meeting` → `MeetingMinutes` → `ActionItem` | 消除 `action_items_draft` JSONB 丢失更新与孤立待办 |
| 待办状态切换 | `Meeting` → `ActionItem`（或仅锁 `ActionItem` 且不反向加父锁） | 保证单条状态更新顺序一致 |

单表条件更新（`generation_stage` 阶段回调、转写 `progress` 回调）作为明确例外，仅更新单表且同一事务内严禁反向获取父级锁。

**归档三阶段输入快照复核（`P0-02`）**：
1. **阶段一（短读事务后释放连接）**：读取并记录快照基线——`meeting.title`、`minutes.id`、`minutes.updated_at`、参与构造切片的 `source_material_ids` 及各资料片段指纹（`(segment_id, updated_at)` 或内容哈希），随后 `await db.rollback()` 归还连接。
2. **阶段二（锁外外部 I/O）**：在无锁状态下构造 `chunk_drafts` 并执行受超时保护的分批 Embedding，保留 `chunk_drafts` 与 `vectors` 的 1:1 对齐关系。
3. **阶段三（短写事务复核落库）**：按 `Meeting → MeetingMinutes` 加行锁并复核：
   - 会议或纪要已删除 → `404`；
   - 纪要被删后重建（`id` 变化）、状态非 `draft`、`updated_at` 变化、或 `meeting.title` 变化 → `409`；
   - 重新查询本次参与归档的资料与片段指纹：若某份参与资料在向量化期间被删除，按主规格**成对过滤掉该资料对应的 `(chunk_draft, vector)`** 后平滑继续归档（杜绝插已删 `material_id` 撞外键 500）；若现存参与资料的片段集合或内容指纹发生变化 → 返回 `409` 要求重新归档。

**演示账号种子幂等**：`core/seed.py` 使用 `postgresql.insert(User).values(...).on_conflict_do_nothing(index_elements=[User.username])` 消除重复写入异常。

---

### 3. 后台任务所有权令牌、迁移 `0006` 与单 Worker 冷启动恢复

**决策**：新增 Alembic 迁移 `0006_add_background_task_run_tokens.py`，为 `meeting_minutes` 增加 `generation_id: VARCHAR(36) NULL`，为 `transcription_tasks` 增加 `run_id: VARCHAR(36) NULL`。

1. **纪要生成（`minutes_service.py`）**：
   - `start_minutes_generation` 锁 `Meeting → MeetingMinutes`，生成 `generation_id = str(uuid4())` 写入记录，提交后传入 `run_minutes_generation`。
   - **启动前核验**：`run_minutes_generation` 在加载全部片段和调用 LLM 前，先检查当前记录存在且 `generation_id == expected and status == 'generating'`，不匹配则直接退出，避免旧任务白调模型。
   - `_update_minutes_stage` 与 `_mark_minutes_failed` 均使用条件更新 `WHERE id = :id AND generation_id = :gen_id AND status = 'generating'`。
   - 完成写回短事务锁 `Meeting → MeetingMinutes`，仅当 `current.generation_id == generation_id and current.status == 'generating'` 时写入正文、引用、`quality_report`、`status = 'draft'`；否则记录日志放弃写入。
2. **音视频转写（`transcription_service.py`）**：
   - `create_transcription_task` 与 `retry_transcription_task` 锁 `Meeting → Material → TranscriptionTask`，生成 `run_id = str(uuid4())`；**重试时同步清空旧的 `external_task_id = None` 与 `duration_ms = None`**。
   - `run_transcription_task` 启动阶段通过原子条件更新 `WHERE id = :id AND run_id = :run_id AND status = 'queued'` 切为 `running`（`rowcount == 0` 立即退出，且未获执行资格的重复调用严禁将同令牌活跃任务标为 `failed`）。
   - `_update_task_progress` 限定 `WHERE id = :id AND run_id = :run_id AND status = 'running'`；`_mark_task_failed` 限定 `WHERE id = :id AND run_id = :run_id AND status IN ('queued', 'running')`。
   - 终态写回在短事务内按 `Meeting → Material → TranscriptionTask` 加行锁，验证资料与任务存在且 `task.run_id == run_id and task.status == 'running'` 后原子替换 `material_segments` 并置 `completed`。
3. **单应用 Worker 冷启动恢复模型（`P0-03`）**：
   - 本项目按单应用 Worker 模式运行，`lifespan` 启动时的 `recover_interrupted_minutes` / `recover_interrupted_tasks` 用于确认旧进程已停止的冷启动阶段收敛中断任务，并同步将 `generation_id` / `run_id` 置 `None`。

---

### 4. 前端统一 `ApiError`、`sessionEpoch` 会话隔离与三层反馈（方案 A）

**决策**：
- **统一错误对象与解析（`frontend/src/lib/apiError.ts`、`P1-09`）**：
  - `ApiError extends Error` 包含 `status: number | null`、`code: string`、`message: string`、`fields: ApiFieldError[] | null`、`requestId: string | null`、`kind: 'http' | 'timeout' | 'network' | 'abort' | 'stream'`。
  - `ky@2.2.0` 的 `beforeError` 按 `(state: BeforeErrorState) => Error | Promise<Error>` 签名实现：对 `HTTPError` 从 **`error.data`**（配合 `response.status`、`response.headers.get('X-Request-Id')`）提取统一错误信封并**返回** `new ApiError(...)`（不再调用 `error.response.clone().json()`）；对 `TimeoutError`、`AbortError` 与网络失败分别归类；原生 `fetch` 路径（SSE、`MaterialPreviewDialog` Markdown 读取）共用同一信封校验逻辑解析 `response.json()`。
  - `http.ts` 配置 `timeout: 30_000`、`retry: 0`；`uploadMaterial` 放宽大文件上传超时（`timeout: false` 或 `300_000` ms）；`archiveMeetingMinutes` 维持 `timeout: 120_000`、`retry: 0`。
- **认证会话代次 `sessionEpoch` 与统一失效清理（`P0-07`）**：
  - `authStore` 维护单调递增的 `sessionEpoch: number`（登录、切换演示账号、退出/失效均递增）并暴露统一清理动作 `invalidateSession(expectedEpoch?)`：同步清空 `authStore`、`queryClient.clear()`、调用 `useAssistantStore.getState().resetAll()`（中止在途 SSE 并清空会话）。
  - 请求在 `beforeRequest` / `postSseStream` 发起时捕获 `requestEpoch`；收到业务 JWT `401` 时，仅当非登录/切换接口且 `requestEpoch === currentEpoch` 时执行一次 `invalidateSession(requestEpoch)`（并发 401 幂等只清一次，旧账号迟到 401 直接忽略）。
  - 变更钩子捕获 `requestEpoch`，若回调执行时 `requestEpoch !== currentEpoch`，直接跳过 `setQueryData`、回滚、导航与 Toast，杜绝跨账号缓存污染。
  - 资料短效访问票据（`/materials/{id}/content?token=...`）返回 `401`/`403` 时仅提示重载预览或刷新票据，绝不退出业务登录态。
- **SSE 终态协议（`P1-10`）**：
  - 后端将 `sources` 构建与消息拼装一并纳入流内异常保护；`done` 与 `error` 严格互斥（出错后不推送 `done`）。
  - 前端明确区分：① 预流非 2xx（抛出 HTTP `ApiError`，404 自动刷新 `chat-meetings`）；② 流内 `event: error`（保留已输出内容，展示错误与 `requestId`，单一反馈出口不重复弹窗）；③ 主动中止 `abort`（保留部分内容，静默不弹错）；④ 流未收到 `done`/`error` 即结束的异常 EOF 或网络中断（标记回答中断，不误判为正常完成）；新对话/切账号/卸载静默取消且旧回调不写回。
- **三层 UI 错误反馈、编辑草稿保护与 409 跨资源矩阵（`P0-06` 前半、`P1-11`~`P1-13`）**：
  - **三层反馈**：`sonner` Toast（瞬时动作失败/409 冲突）+ 统一 `QueryErrorState`（列表/详情加载失败与重试）+ 表单内联错误（登录区分 401 与 5xx/断网、会议/纪要表单透出 `ApiError.message` 及 `fields`）。
  - **编辑态草稿保护**：`MinutesEditorView` 改用稳定 `key={minutes.id}`（不随 `updated_at` 重挂载），409 刷新缓存时保留本地未保存草稿并提示远端已变更（远端进入只读/删除态时禁止继续提交并保留内容供用户处理）；`MeetingInfoTab` 仅在 `!isDirty` 时同步服务端新数据，禁止静默 `_reset()`；`TranscriptEditorView` 保存期间禁用输入（或仅清理已提交且未再次改动的条目）。
  - **待办并发精准回滚**：新增/勾选/删除统一归属 `['action-items', ...]` mutation 域，勾选与删除共享行级 `pendingItemIds` 互斥；删除回滚上下文保存目标条目、所属会议分组元数据与原位置，合并当前缓存精准恢复（支持最后一条删除失败恢复空分组且不误恢复他人已删条目）；404/409 不盲目恢复；通过同域在途计数归零后可靠触发权威刷新；新增待办仅在目标会议未切换时关闭行内输入框。
  - **409 跨资源刷新矩阵与轮询停机**：
    - 纪要变更（生成/重生成/归档/解除归档/删除）→ 刷新 `minutes`、`action-items`、`chat-meetings`；纪要编辑 409 → 刷新 `minutes`（保护草稿）；
    - 转写发起/重试 409 → 刷新 `transcriptions`、`materials`；转写轮询从活跃收敛为终态时同步刷新 `materials`；
    - 逐字稿保存 409 → 刷新 `material-segments`、`transcriptions`、`materials`；
    - 待办增删 409 → 刷新 `action-items` 与对应 `minutes`；
    - 轮询 `refetchInterval` 在查询处于终止性 4xx 错误态（如 `404`/`403`/`401`）时返回 `false` 停止无效轮询。
  - **全站遗漏入口与防串台**：`MaterialsTab` 补 `key={activeMeeting.id}` 且发起转写成功后校验当前会议与会话代次仍匹配再触发导航；删除会议弹窗打开时固定目标 `{ id, title }`；补齐 `MaterialPreviewDialog`、`MinutesSourcePanel`（媒体票据失败+片段失败）、`TranscriptEditorView`（媒体票据失败不阻塞校对）、`AccountSwitcher`、`LoginPage`（演示账号加载失败局部重试）、`AppLayout`/`ProtectedRoute`（`auth/me` 网络/5xx 恢复入口）、`TranscriptionsTab`（资料与任务查询错误独立拦截）与 `AssistantPage`（范围失败不误示空归档）。

---

### 5. 实现铁律（Implementation Guardrails）

实施阶段必须严格遵守以下 6 条工程约束：
1. **chunked 超限保 `413`（`P1-01`）**：`RequestBodySizeLimitMiddleware` 的流式超限中断信号必须能穿过 FastAPI 请求体解析（如继承 `BaseException` 或在路由体解析外显式识别），确保无 `Content-Length` 的普通 JSON chunked 请求超限时稳定返回 `413` 而非被 FastAPI 转为 `400`。
2. **提交前 `flush()`、提交后不多余 `refresh()`（`P1-03`）**：写接口利用 `expire_on_commit=False`，在提交前 `flush()` 取 ID 与默认值并构造返回 DTO，提交成功后不再执行额外 `await db.refresh()`，避免重开读事务在 `BackgroundTasks` 期间占用连接池或因并发删除导致提交后 500；资料内容下载接口取得路径与元数据后主动释放读事务。
3. **事务外读 Markdown 且仅提交前失败删文件（`P1-04`）**：上传落盘后在数据库事务外读取与解析 Markdown；落库短事务先锁 `Meeting` 并仅将确认属于会议外键的冲突映为 `404`；区分提交前与提交后异常，提交成功后严禁补偿删除已落盘文件。
4. **JOIN 行锁显式写 `of=` 与 `populate_existing=True`（`P1-05`）**：任何含 JOIN 的加锁查询必须通过 `with_for_update(of=目标模型)` 限定锁表范围（严禁锁到 `User`）；同一 Session 锁后复核或重新读取已加载实体时使用 `populate_existing=True` 或标量查询，避免 SQLAlchemy Identity Map 返回旧字段。
5. **`sonner` 不引 `next-themes`、保留协议头与单错误单出口（`P2-01`/`P2-04`/`P2-09`）**：`components/ui/sonner.tsx` 直接复用现有 Vite CSS 变量浅色主题，不引入 `next-themes`；后端错误信封转换必须保留原始 `HTTPException.headers`（`WWW-Authenticate`、`Allow`、`Content-Range`）；前端同一错误仅通过单一出口反馈（表单 422 走内联、动作失败/409 走 Toast、主动取消静默），避免多重重复提示。
6. **前端类型检查统一用 `pnpm exec tsc -b`（`P2-05`）**：因 `frontend/tsconfig.json` 使用 project references，所有前端任务与集成验证均使用 `pnpm exec tsc -b` 替代根目录裸 `tsc --noEmit`。

## Risks / Trade-offs

- **[Risk] 后端移除 `detail` 属于破坏性接口变更** → **Mitigation**: 前后端同仓同步升级，并精准迁移现有测试中的 3 处错误 `"detail"` 断言（严格区分纪要业务正文 `detail`）。
- **[Risk] 同会议全部写操作统一先锁 `Meeting` 在单会议极高并发写时产生排队** → **Mitigation**: 仅在短写事务内持锁，外部 LLM/ASR/Embedding/大文件流与 Markdown 解析均在锁外执行；不同会议互不阻塞，且彻底消灭隐式外键锁死锁。
- **[Risk] 后端并发测试共用应用 PostgreSQL 实例且 `ASGITransport` 会等待后台任务完成** → **Mitigation**: 并发回归测试使用受控 Mock Provider + `asyncio.Event` 确定性屏障模拟交错窗口，并确保每条用例独立创建/清理专属测试会议数据，避免污染正常记录或干扰连接池断言。

## Migration Plan

1. **停机排空与数据库迁移**：按单应用 Worker 模型先停止旧进程（排空在途后台任务），执行 `alembic upgrade head` 应用 `0006_add_background_task_run_tokens.py`，为 `meeting_minutes` 与 `transcription_tasks` 新增可空 `VARCHAR(36)` 列（无需回填历史数据），再启动新版本应用执行冷启动恢复。
2. **回滚策略**：停止新版本进程，执行 `alembic downgrade 0005_minutes_stage_quality` 删除两列并切回旧版本镜像/代码即可，不影响已有业务数据。
