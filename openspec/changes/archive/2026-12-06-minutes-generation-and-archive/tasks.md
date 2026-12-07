# Tasks

## 1. 后端依赖、配置与数据库模型

- [x] 1.1 在 `backend/` 中通过 `uv add langgraph openai pgvector` 安装依赖并验证 `uv run python -c "import langgraph, openai, pgvector"` 正常退出
- [x] 1.2 更新 `.env.example` 与 `backend/app/core/config.py`，新增 `LLM_*`（默认 `deepseek-v4.1-flash-1017`、`LLM_ENABLE_THINKING=true`）与 `EMBEDDING_*`（默认 `qwen3.7-text-embedding-flash`、`1024` 维、批大小 `16`）配置及 `DASHSCOPE_*` 自动回退解析器，并补充配置回退单元测试通过 `uv run pytest`
- [x] 1.3 新增 `backend/app/models/meeting_minutes.py`、`action_item.py`、`knowledge_chunk.py` 并更新 `models/__init__.py` 与 `Meeting` 关联关系；编写 Alembic 迁移 `0004_add_minutes_action_items_and_chunks.py`（含 `vector(1024)`、HNSW 余弦索引、`material_id ON DELETE SET NULL` 与 `meeting_id ON DELETE CASCADE`），执行 `uv run alembic upgrade head` 验证建表与索引成功

## 2. LLM / Embedding Provider、切片器与 LangGraph 纪要生成图

- [x] 2.1 实现 `backend/app/schemas/minutes.py`（LLM 严格输出模型、带稳定 `id` 的业务模型、请求/响应 DTO 及编辑校验规则，自动剔除空白核心结论行）并编写 Schema 校验单元测试通过 `uv run pytest`
- [x] 2.2 实现 `backend/app/providers/llm.py`（`LLMProvider` 抽象、`OpenAICompatibleLLMProvider` 使用 `AsyncOpenAI` + `trust_env=False` + 严格 `json_schema` + `enable_thinking`、及 `MockLLMProvider`）与 `backend/app/providers/embedding.py`（`EmbeddingProvider` 抽象、`OpenAICompatibleEmbeddingProvider` 按批大小调用 `/embeddings`、及 `MockEmbeddingProvider`），并补充 Provider 单元测试（覆盖请求参数、分批调用、自动回退与 Mock 输出）通过 `uv run pytest`
- [x] 2.3 实现 `backend/app/agents/minutes_graph/`（`state.py`、`graph.py`，构建 `START -> generate -> END` 单节点状态图与会议元信息/片段 Prompt 组装、稳定条目 `id` 补齐）并编写图执行单元测试通过 `uv run pytest`
- [x] 2.4 实现 `backend/app/rag/chunker.py`（生成纪要总览块、分块详情块与 `transcript`/`markdown` 原始片段聚合块并拼装轻量上下文前缀，确保不生成待办向量块），并编写切分与重叠窗口单元测试通过 `uv run pytest`

## 3. 纪要业务服务、REST API 与重启收敛

- [x] 3.1 实现 `backend/app/services/minutes_service.py`（查询、选材校验、异步生成与覆盖重生成、受理即清旧归档不变量、`BackgroundTasks` 后台执行、草稿更新、事务外分批向量化 + 事务内原子归档替换、解除归档、删除、以及 `recover_interrupted_minutes`）
- [x] 3.2 新增 `backend/app/api/v1/minutes.py` 并注册到 `backend/app/api/v1/router.py`，在 `backend/app/main.py` 的 `lifespan` 中接入 `recover_interrupted_minutes`
- [x] 3.3 新增 `backend/tests/test_minutes.py` 集成测试，覆盖空态查询、异步生成成功/失败与重启收敛、409/422 边界、编辑校验与空结论行过滤、归档原子落库（验证待办仅入 `action_items` 不入 `knowledge_chunks`）、缺失资料跳过、解除归档、覆盖重生成立即清旧归档、删除原始资料后切片保留且 `material_id` 置空、以及跨用户 `404` 隔离，验证 `uv run pytest -v` 全部通过

## 4. 前端会议工作台 Tab 4「会议纪要」实现

- [x] 4.1 在 `frontend/` 通过 shadcn/ui 添加 `checkbox` 与 `skeleton` 组件（按项目规范清理 `from "cn"` 导入并确认无多余依赖），在 `frontend/src/types/meeting.ts` 补充纪要相关类型定义，执行 `pnpm run build` 验证类型编译通过
- [x] 4.2 实现 `frontend/src/features/meetings/minutes/api.ts`（含 `generating` 状态每 2 秒自动轮询的 `useMinutesQuery`、以及生成/保存/归档 60s 超时/解除归档/删除 Mutation）与 `MinutesMaterialSelector.tsx`、`MinutesGenerateDialog.tsx`、`MinutesToolbar.tsx`
- [x] 4.3 实现 `MinutesReadView.tsx`（无 Card 总览 -> 两列 Card 分块概述并支持点击平滑滚动定位 -> 轻量待办表格 -> `Separator` -> 无 Card 类 Markdown 分块详情）与 `MinutesEditorView.tsx`（`react-hook-form` + `zod`，仅待办支持 `useFieldArray` 增删行，其余区块仅支持条目内编辑，支持「保存草稿」与「保存并归档」）
- [x] 4.4 实现 `MinutesTab.tsx`（整合空态选材、生成中骨架屏、失败重试、模式 A 阅读/编辑切换与已归档只读态）并接入 `frontend/src/features/meetings/MeetingsPage.tsx` Tab 4，执行 `pnpm run lint` 与 `pnpm run build` 验证零报错

## 5. 全链路集成验收

- [x] 5.1 运行后端全套测试（`Set-Location backend; uv run pytest -v`）与前端检查（`Set-Location frontend; pnpm run lint; pnpm run build`），并用真实百炼配置启动本地前后端验证单场会议「上传资料 -> 异步生成纪要 -> 阅读与条目编辑 -> 保存并归档 -> 确认数据库 `action_items` 与 `knowledge_chunks` 落库 -> 解除归档/重新生成」闭环畅通
