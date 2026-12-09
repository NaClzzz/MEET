# Tasks

## 1. 后端配置与流式 LLM 提供器扩展

- [x] 1.1 在 `backend/app/core/config.py` 与 `.env.example` 新增 `CHAT_LLM_ENABLE_THINKING`（默认 `false`，支持空字符串解析为 `None`）与 `CHAT_RAG_TOP_K`（默认 `6`，正整数校验），验证 `Settings()` 能正确加载默认值并解析空白与合法环境变量
- [x] 1.2 在 `backend/app/providers/llm.py` 为 `LLMProvider` 新增 `stream_chat_completion(messages, enable_thinking=None)` 异步流式抽象方法，分别为 `OpenAICompatibleLLMProvider` 实现 `stream=True` 正文增量流式输出与取消/异常清理、为 `MockLLMProvider` 实现确定性分片流式输出，并验证 `MockLLMProvider` 流式迭代产出多段非空文本

## 2. 后端 pgvector 检索、RAG 服务、SSE 接口与测试

- [x] 2.1 新建 `backend/app/schemas/chat.py`，定义 `ChatMeetingScopeItem`、`ChatHistoryMessage`、`ChatStreamRequest`（校验 `query` 去空非空与 `meeting_ids` 去重）与 `ChatSourceItem` 等 Pydantic 模型并备注用途，验证合法与空白提问的 Schema 校验行为符合预期
- [x] 2.2 新建 `backend/app/rag/retriever.py`，实现基于 `pgvector` `cosine_distance` 的用户隔离 Top-K 切片检索函数（支持全量已归档会议或指定 `meeting_ids` 过滤，返回切片、会议标题与 `[0, 1]` 相似度分数），验证查询仅命中当前用户范围内切片
- [x] 2.3 新建 `backend/app/services/chat_service.py`，实现已归档会议范围列表查询、范围归属校验（越权或不存在抛 `404`）、防幻觉 Prompt 组装与最近 12 条历史截断、无切片直接兜底流及 SSE 帧生成器（依次推送 `sources` / `delta` / `done` / `error`，静默处理 `CancelledError`），验证各事件帧格式符合标准 `event:`/`data:` 协议
- [x] 2.4 新建 `backend/app/api/v1/chat.py` 并在 `backend/app/api/v1/router.py` 注册 `GET /api/v1/chat/meetings` 与 `POST /api/v1/chat/stream`（在进入 `StreamingResponse` 前完成鉴权、范围校验、向量化与检索并释放数据库会话，设置 `text/event-stream`、`Cache-Control: no-cache`、`X-Accel-Buffering: no` 响应头），验证接口在路由表正确挂载
- [x] 2.5 新建 `backend/tests/test_chat.py` 覆盖已归档范围查询与隔离、解除归档移出、未登录 `401`、空白提问 `422`、越权/不存在 `meeting_ids` `404`、指定范围精准过滤、SSE `sources -> delta -> done` 流式事件、多轮历史透传、空知识库兜底与上游异常 `error` 事件，并运行 `Set-Location backend; uv run pytest -v` 确认全部后端测试通过

## 3. 前端依赖、通用 SSE 客户端与缓存联动

- [x] 3.1 在 `frontend/` 安装 `use-stick-to-bottom`，通过 shadcn CLI 添加 `base-nova` 版 `frontend/src/components/ui/collapsible.tsx`（修正导入路径为 `@/lib/utils`，确认不引入 Radix UI 且 `package.json` 不残留 `cn`），验证依赖安装与类型编译正常
- [x] 3.2 新建 `frontend/src/types/chat.ts` 与 `frontend/src/lib/sse.ts`，定义聊天与参考来源前端类型（备注用途），基于原生 `fetch` + `ReadableStream` + `AbortSignal` 实现带 JWT 鉴权、`401` 自动登出与跨分包缓冲的通用 SSE POST 解析器，验证 `tsc` 零类型错误
- [x] 3.3 新建 `frontend/src/features/assistant/api.ts` 实现 `fetchChatMeetings`、`useChatMeetingsQuery` 与 `streamChat`，并在 `frontend/src/features/meetings/minutes/api.ts` 与 `frontend/src/features/meetings/api.ts` 的归档/解除归档/重生成/删除/更新会议 mutation 中失效 `['chat-meetings']` 缓存，验证相关模块类型与 lint 无告警

## 4. 前端「AI 助手」流式问答工作台

- [x] 4.1 新建 `frontend/src/features/assistant/ScopeSidebar.tsx`，实现左侧「新对话」按钮、默认全选的「全部已归档会议」切换、已归档会议多选列表及无已归档会议时的空态引导与 `/meetings` 跳转，验证交互状态切换完整
- [x] 4.2 新建 `frontend/src/features/assistant/ChatMessageList.tsx` 与 `ChatMessageItem.tsx`，基于 `use-stick-to-bottom` 实现流式自动贴底与一键回底按钮，使用 `react-markdown` + `remark-gfm` 渲染 AI 回复正文，并通过 `Collapsible` 实现默认折叠的「参考来源 (N)」卡片（支持展开预览摘要与跳转 `/meetings?meetingId=<id>&tab=minutes`），验证 Markdown 与折叠来源渲染无样式错乱
- [x] 4.3 新建 `frontend/src/features/assistant/ChatComposer.tsx`，实现自适应高度输入框（`Enter` 发送、`Shift+Enter` 换行、中文输入法组合态防误触）、无归档会议禁用状态与生成中切换「停止」按钮，验证键盘交互与禁用逻辑正确
- [x] 4.4 重写 `frontend/src/features/assistant/AssistantPage.tsx`，整合内存态单会话消息流、最近 6 轮历史截断、`AbortController` 停止与新对话中断、切换演示账号（`user?.id` 变更）自动清空会话与范围选择以及自动剔除失效勾选 ID，并运行 `Set-Location frontend; pnpm run lint; pnpm run build` 验证零告警零错误

## 5. 全链路集成校验

- [x] 5.1 运行 `Set-Location backend; uv run pytest -v`、`Set-Location frontend; pnpm run lint; pnpm run build` 与 `openspec validate "rag-chat-mvp"`，确认前后端测试、构建与规范校验全部通过
