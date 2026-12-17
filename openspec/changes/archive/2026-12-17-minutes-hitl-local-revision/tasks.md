# Tasks

## 1. 后端依赖、数据模型与 Checkpointer 基础设施

- [x] 1.1 在 `backend/pyproject.toml` 新增 `langgraph-checkpoint-postgres` 与 `psycopg[binary,pool]` 依赖并同步 `uv.lock`，运行 `cd backend && uv sync` 验证依赖安装成功
- [x] 1.2 在 `backend/app/core/config.py` 新增 `minutes_checkpointer_backend` 配置（默认 `"postgres"`，可选 `"memory"`）与 `.env.example` 注释说明，并编写配置解析校验
- [x] 1.3 新增 ORM 模型 `backend/app/models/minutes_revision.py`（并在 `backend/app/models/__init__.py`、`meeting_minutes.py` 注册关联）及 Alembic 迁移 `backend/alembic/versions/0007_add_minutes_revisions.py`（含 `minutes_revisions` 表与 `uq_minutes_revisions_active_per_minutes` 部分唯一索引），运行 `cd backend && uv run alembic upgrade head` 验证迁移与回滚无误
- [x] 1.4 新增 `backend/app/core/checkpointer.py` 实现 `MinutesCheckpointerManager`（支持 `AsyncPostgresSaver` + `AsyncConnectionPool` 生命周期管理、Windows `ProactorEventLoop` 显式检测与可读报错、以及 `InMemorySaver` 模式与 `get_minutes_checkpointer` 依赖），并接入 `backend/app/main.py` lifespan；编写单测验证连接串转换与内存/PG 工厂行为并通过 `uv run pytest`

## 2. 局部 Patch 契约、确定性校验与 HITL LangGraph

- [x] 2.1 在 `backend/app/schemas/minutes.py` 新增局部修订状态/阶段枚举、`MINUTES_REVISION_PATCH_JSON_SCHEMA`（OpenAI strict JSON Schema）、`MinutesRevisionPatchPayload`、增删改操作 DTO、`MinutesRevisionCreateRequest` 与 `MinutesActiveRevisionResponse`（并扩展 `MeetingMinutesResponse.active_revision`），备注全部类型用途并通过 Pydantic 校验单测
- [x] 2.2 在 `backend/app/providers/llm.py` 为 `LLMProvider`、`OpenAICompatibleLLMProvider` 与 `MockLLMProvider` 新增 `generate_minutes_revision_patch(...)` 方法（默认关闭思考模式，Mock 模式下基于当前草稿稳定 ID 与真实片段 ID 返回确定性增/改/删局部 Patch），验证离线 Mock 单测通过
- [x] 2.3 新增 `backend/app/agents/minutes_revision_graph/`（`state.py`、`patch_engine.py`、`graph.py`、`__init__.py`），实现按稳定 ID 寻址的增/改/删合并引擎、`evaluate_revision_patch` 确定性硬校验（非空变更、ID 合法与无冲突、必填字段、待办 64 字符截断、引用真值回填与 `update` 沿用快照、底线结构）、单槽 `best_candidate` 择优与最多 2 轮定向重试，以及带 `interrupt()`/`Command(resume=...)` 的 HITL `StateGraph`
- [x] 2.4 新增 `backend/tests/test_minutes_revision_graph.py`，覆盖增/改/删合并、非法 `target_id` 与伪造 `segment_id` 拦截重试、重试耗尽仅非法引用硬清洗挂起与违反底线失败、`interrupt()` 挂起后经 `Command(resume={"decision": "accept" | "reject"})` 恢复（含 `InMemorySaver` 与真实 `AsyncPostgresSaver` 跨图实例重建恢复验证），运行 `cd backend && uv run pytest tests/test_minutes_revision_graph.py -v` 全部通过

## 3. 后端局部修订服务、并发互斥与 API 端点

- [x] 3.1 在 `backend/app/services/minutes_service.py` 实现 `start_minutes_revision`、`run_minutes_revision`、`accept_minutes_revision`、`reject_minutes_revision` 以及 `active_revision` 聚合逻辑：严格遵循 `Meeting -> MeetingMinutes -> MinutesRevision` 行锁序、锁外调用大模型、所有权令牌校验、`base_updated_at` 复核、checkpoint 缺失保护及 `quality_report.stale_after_edit` 同步
- [x] 3.2 更新 `backend/app/services/minutes_service.py` 既有写路径与冷启动恢复：`update_meeting_minutes` / `archive_meeting_minutes` 在存在活跃修订（`running` / `awaiting_confirmation`）时返回 `409`，`start_minutes_generation` / `delete_meeting_minutes` 在 `running` 修订期间返回 `409`、在 `awaiting_confirmation` 期间允许覆盖（重生成将旧提案置为 `superseded`，删除级联清理），`recover_interrupted_minutes` 冷启动仅收敛 `running` 修订为 `failed` 并完整保留 `awaiting_confirmation` 提案
- [x] 3.3 在 `backend/app/api/v1/minutes.py` 注册 `POST /meetings/{meeting_id}/minutes/revisions`（202）、`POST /meetings/{meeting_id}/minutes/revisions/{revision_id}/accept`（200）与 `POST /meetings/{meeting_id}/minutes/revisions/{revision_id}/reject`（200）三个路由，校验跨用户返回 `404`
- [x] 3.4 新增 `backend/tests/test_minutes_revisions_api.py`（并补充 `test_concurrency.py`），覆盖完整异步发起 → 挂起预览 → `accept`/`reject`、并发重复发起/编辑/归档 `409`、重生成覆盖清理与迟到任务丢弃、跨用户 `404`、`base_updated_at` 冲突 `409` 与冷启动恢复区分 `running`/`awaiting_confirmation`，运行 `cd backend && uv run pytest -v` 全部通过

## 4. 前端原地 Diff 引擎、右栏修订面板与 Tab 4 集成

- [x] 4.1 更新 `frontend/src/types/meeting.ts` 与 `frontend/src/features/meetings/minutes/api.ts`，新增局部修订类型、3 个请求函数与 Mutation Hooks（支持 `sessionEpoch` 隔离与冲突刷新），并扩展 `useMinutesQuery` 在 `active_revision?.status === 'running'` 时自动 2 秒轮询
- [x] 4.2 新增 `frontend/src/features/meetings/minutes/diff.ts` 纯函数 Diff 引擎（按稳定 `id` 精确比对 `base` 与 `preview` 的摘要、关键结论、分块、待办与引用变化并统计变更数）及 `frontend/src/features/meetings/minutes/MinutesDiffView.tsx` 左侧原地 Diff 视图（沿用五段式文档排版、语义色标出增/改/删、保持概述卡片跳转与新旧引用角标联动溯源）
- [x] 4.3 新增 `frontend/src/features/meetings/minutes/MinutesRevisionPanel.tsx` 并挂载到 `MinutesTab.tsx` 的 `data-slot="minutes-agent-revision-slot"` 槽位（仅 `draft` 非编辑态渲染），实现指令输入（`Ctrl/Cmd + Enter`）、运行阶段展示、待确认变更摘要与提示条、整批「应用变更 / 放弃」（放弃与失败后保留原指令便于调整重发），同时更新 `MinutesTab.tsx` 视图切换与 `MinutesToolbar.tsx` 活跃修订期间的按钮互斥禁用
- [x] 4.4 运行前端质量门禁 `cd frontend && pnpm exec vp check --fix && pnpm exec vp check && pnpm exec tsc -b && pnpm run build`，确保 0 警告、0 类型错误且生产构建成功

## 5. 全链路联调验证与文档检查

- [x] 5.1 启动本地后端与前端（或通过完整回归测试套件）验证全链路：生成草稿 → 输入自然语言修订指令 → 2 秒轮询至左侧原地 Diff 预览 → 点击新旧引用角标定位原文 → 放弃并保留指令微调重发 → 后端重启后恢复待确认 Diff → 应用变更落库并成功一键归档，确认 `cd backend && uv run pytest -v` 与 `cd frontend && pnpm exec vp check && pnpm exec tsc -b && pnpm run build` 全部通过

## Workflow follow-up

- 实现并经用户评审确认后，再按需执行 `/openspec-archive-change` 同步主规格并归档变更。
