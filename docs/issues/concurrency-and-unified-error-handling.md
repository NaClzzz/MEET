# 全栈并发一致性与前后端统一错误处理整改

## 现象与问题

1. **后端错误格式割裂、脱敏与追踪缺失**
   - 不同链路返回形态不统一：业务 `HTTPException` 返回 `{"detail": "..."}`，Pydantic 422 返回嵌套数组，入口限流 413 与未捕获 500 缺少统一 JSON 结构；未捕获 500 在 Starlette 默认中间件层级下会绕过 `CORSMiddleware`，导致浏览器拿到无 CORS 头的裸错。
   - 上游 LLM / ASR / Embedding SDK 异常直接透传英文堆栈或原文；缺少贯穿响应头与服务端日志的 `X-Request-Id`。
   - AI 生成的待办 `assignee` / `due_date` 超出数据库 `VARCHAR(64)` 上限时，归档直接触发数据库 `500`。

2. **前端异常处理分散、重试与反馈失控**
   - 普通 HTTP（`ky`）、SSE 流式问答（原生 `fetch`）、大文件上传、原生 `<audio>/<video>` 签名加载各自处理错误，页面内散落硬编码提示，部分查询失败被伪装为空列表，`mutateAsync` 多处缺少捕获。
   - `ky` 默认超时/重试与 TanStack Query 默认重试叠加，客户端 `4xx` 与主动取消也被无意义重试；未区分 SSE 主动中止与异常断流（`EOF`）。
   - 缺少会话代次隔离：切号或登出后，旧请求的迟到 `401` 或登录/切号响应会误清或回写新账号状态。
   - 后台自动刷新失败时会直接卸载纪要编辑器，冲掉用户未保存草稿；待办总览并发操作存在 `onSettled` 微任务早于状态切换导致漏刷新的竞态。

3. **后端写路径并发竞态与死锁隐患**
   - 纪要生成、音视频转写、待办同步、大文件上传与演示账号种子多处采用无锁 check-then-act；`TranscriptionTask` / `MaterialSegment` 同时外键引用 `meetings` 与 `materials`，写子表时的 PostgreSQL 隐式 `FOR KEY SHARE` 锁与删除会议的 `Meeting FOR UPDATE` 存在死锁风险。
   - 后台任务（纪要生成、ASR 转写）缺少执行令牌，被重启或重跑覆盖后旧任务迟到写回会污染新结果。
   - 纪要归档在外部 Embedding 期间未校验输入快照漂移；长事务等待外部 I/O 占用连接池。

## 根因

1. **横切关注点未在架构入口收口**：错误处理与并发控制分散在各路由与页面组件中，缺少单一错误信封契约、单一前端异常模型及自顶向下的锁顺序规范。
2. **框架底层行为差异**：
   - FastAPI 的 `ServerErrorMiddleware` 位于 `app.add_middleware(...)` 外层，导致注册在内部的用户中间件无法包裹未捕获 `500`。
   - `ky@2.2.0` 的 `beforeError` 已消费响应体并把解析结果挂在 `error.data`，重复读 `response.json()` 会失败。
   - TanStack Query v5 在 `await onSettled()` 完成**之后**才把 mutation 状态从 `pending` 切换为终态，因此 `onSettled` 内的 `queueMicrotask` 仍会看到 `isMutating() === 1`。

## 解决方法

### 1. 后端统一错误信封与外层 ASGI 包装

- **统一错误契约**（[errors.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/core/errors.py)）：
  - 移除 `detail` 错误形态，所有错误响应统一返回纯净 JSON：`{"code", "message", "fields", "request_id"}`，并在响应头携带 `X-Request-Id`。
  - 注册 `AppError`、`StarletteHTTPException`、`RequestValidationError`（422 字段路径归一化与中文提示）、`Exception`（记录含 `request_id` 堆栈日志并脱敏返回 `500 INTERNAL_ERROR`）四类全局处理器。
  - 新增 `sanitize_upstream_error()` 对 LLM / ASR / Embedding / SSE 上游异常做受控中文脱敏；SSE `event: error` 对齐 `{"code", "message", "request_id"}` 并与 `done` 互斥。
- **外层纯 ASGI 链路**（[main.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/main.py)、[middleware.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/core/middleware.py)）：
  - 以 `RequestIdMiddleware(CORSMiddleware(fastapi_app, expose_headers=["X-Request-Id"]))` 包裹 FastAPI，保证未捕获 `500` 与入口 `413` 均携带 CORS 头与一致的 `X-Request-Id`。
  - 通过 `_MeetASGIApp` 门面透传 `dependency_overrides` 兼容测试。
- **待办元信息长度兜底**（[minutes.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/schemas/minutes.py)、[minutes_service.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/services/minutes_service.py)）：
  - AI 生成阶段将 `assignee` / `due_date` 截断至 64 字符；归档前校验历史草稿字段长度，超限直接返回 `422 VALIDATION_ERROR`。

### 2. 后端全链路并发一致性

- **严格锁顺序与短事务**：同会议所有写路径统一先锁 `Meeting`（`Meeting → Material → TranscriptionTask`、`Meeting → MeetingMinutes → ActionItem`），彻底消除隐式外键锁死锁；外部模型、ASR、Embedding 与文件流 I/O 全部放在事务与行锁之外执行。
- **后台任务执行令牌**（Alembic 迁移 [0006_add_background_task_run_tokens.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/alembic/versions/0006_add_background_task_run_tokens.py)）：
  - `meeting_minutes` 新增 `generation_id`，`transcription_tasks` 新增 `run_id`；后台任务加载、进度更新、完成与失败写回均校验令牌与状态，杜绝旧任务迟到覆盖。
- **归档三阶段输入快照复核**（[minutes_service.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/services/minutes_service.py)）：
  - 向量化前后复核会议标题、纪要版本与参与片段指纹；归档期间删除资料时成对过滤对应切片与向量平滑跳过，标题/纪要/逐字稿变化则返回 `409`。
- **上传与种子幂等**：上传落库先锁 `Meeting`，并发删会议时清理临时文件并返回 `404`；演示账号初始化采用 `ON CONFLICT DO NOTHING`。

### 3. 前端统一 `ApiError`、分层反馈与并发修复

- **双通道统一归一化**：
  - [apiError.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/lib/apiError.ts) 定义唯一异常类 `ApiError`（`status / code / message / fields / requestId / kind`）。
  - [http.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/lib/http.ts) 配置 `ky` `retry: 0`、`timeout: 30_000`（大文件上传放宽为 `timeout: false`），在 `beforeError` 中直接读取 `error.data` 构造 `ApiError`。
  - [sse.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/lib/sse.ts) 统一处理建连失败、`401`、非 `2xx` 信封、主动取消（`abort`）与无终态帧意外断流（`STREAM_EOF`）。
  - [queryClient.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/lib/queryClient.ts) 统一收敛查询重试：`4xx` 与 `abort` 不重试，其余最多重试 1 次。
- **会话代次隔离与三层 UI 反馈**：
  - [session.ts](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/lib/session.ts) 引入 `sessionEpoch` 与统一 `invalidateSession()`，在 `401`、登录与切号回调中按代次校验，防止跨账号污染。
  - 查询失败用 [QueryErrorState.tsx](file:///d:/Codes/Projects/Portfolio-Project/MEET/frontend/src/components/QueryErrorState.tsx)（已有缓存数据时保留编辑器仅展示局部重试条）；瞬时操作与 `409` 冲突用 `sonner` Toast（不依赖 `next-themes`）并刷新权威缓存；表单与 `422` 保留内联错误；音视频播放器监听 `onError` 就地刷新签名票据并恢复播放进度。
- **前端并发与草稿保护**：
  - 提交保存/归档期间通过 `<fieldset disabled>` 锁定表单；多文件并发转写按 `taskId` 追踪状态即时同步资料缓存；待办总览在 `onSettled` 中改用 `setTimeout(..., 0)` 调度最终刷新，确保避开 `isMutating() === 1` 的微任务窗口。

### 4. 回归验证

- 新增 [test_error_handling.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/tests/test_error_handling.py) 与 [test_concurrency.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/tests/test_concurrency.py)，覆盖统一信封、未捕获 `500` 的 CORS + `X-Request-Id`、上游 SDK 脱敏、超长待办归档 `422`、并发生成/归档快照/转写令牌/待办跨表同步与幂等种子，全套 64 项后端测试及前端 `vp check` / `tsc -b` / `vp build` 全部通过。

## 后续项目复盘清单（Day 1 自检）

1. **唯一信封优先**：项目初始化阶段即确定唯一错误 JSON 结构与 `X-Request-Id`，禁止混用框架默认错误体。
2. **检查中间件洋葱圈**：确认入口限流（`413`）、未捕获异常（`500`）均处于 `RequestId` 与 `CORS` 中间件内部。
3. **内外错误信息隔离**：所有上游第三方 SDK 与数据库错误在后端脱敏，堆栈仅带 `request_id` 写入日志。
4. **覆盖非 JSON 旁路通道**：SSE、文件上传、媒体直链播放均须纳入统一 `ApiError` 与失效恢复链路，并区分 `abort` / `timeout` / `EOF`。
5. **单一重试权与分层反馈**：HTTP 客户端禁重试、查询层仅重试非 `4xx`；加载失败占位重试（有缓存不卸载草稿）、动作失败 Toast、表单校验内联、`401` 必做会话代次隔离。
