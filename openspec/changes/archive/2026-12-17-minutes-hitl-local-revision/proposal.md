# Proposal

## Why

当前会议纪要模块已完成「可验证原文溯源 + 双层 Critic 自检闭环」，但用户拿到 `draft` 草稿后只能逐字段手工编辑或整篇覆盖重新生成，缺乏基于自然语言指令的 Agent 局部修订与人机协同审阅（HITL）能力。引入基于 LangGraph `AsyncPostgresSaver`、`interrupt()` 与 `Command(resume=...)` 的单轮原子局部修订闭环，可让用户精准调整摘要、关键结论、分块纪要与待办事项，并在左侧原地 Diff 确认无误后再原子落库，同时保持 `meeting_minutes` 作为唯一草稿真值源。

## What Changes

- **独立纪要局部修订 HITL LangGraph（方案 A + 克制版 1）**：
  - 新增独立的 `minutes_revision_graph`，挂载 Postgres Checkpointer（`AsyncPostgresSaver`，单测可注入 `InMemorySaver`），以单轮原子提案模式执行：`prepare_revision -> generate_patch <-> deterministic_check (max_retries=2) -> build_preview -> human_review (interrupt) -> [accept | reject] -> END`。
  - 后端服务重启时，仅将处于 `running`（生成 Patch 中）的修订收敛为 `failed`（不污染原草稿）；处于 `awaiting_confirmation`（已挂起在 `interrupt()`）的待确认修订借助 Postgres Checkpointer 跨重启与跨刷新无损恢复。
- **按稳定 ID 寻址的局部 Patch 与确定性引用硬校验**：
  - 定义严格 JSON Schema 的领域局部 Patch（`MinutesRevisionPatch`），支持对 `overview.summary` 更新及对 `key_decisions`、`sections`、`action_items` 的**增 / 改 / 删**。
  - 仅执行零 LLM 成本的确定性硬校验（非空有效变更、目标 ID 存在性与无冲突校验、新增/更新引用 `segment_id` 真值校验与 `update` 沿用既有引用快照、底线结构与待办元信息 64 字符校验）；校验失败时有界定向重试（`max_retries=2`），重试耗尽仅对残留非法引用择优硬清洗并带提示挂起，否则置失败并保留原草稿无损。
- **异步修订接口、并发互斥与基线防冲突**：
  - 新增 3 个纪要修订端点：`POST /api/v1/meetings/{meeting_id}/minutes/revisions`（202 异步受理）、`POST /api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/accept`（`Command(resume=...)` 恢复并原子合并草稿）、`POST /api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/reject`（`Command(resume=...)` 放弃提案）。
  - 在 `MeetingMinutesResponse` 中透出当前活跃修订状态与预览数据（`active_revision`），复用现有 `Meeting -> MeetingMinutes` 行锁与 `revision_id` 令牌机制；存在活跃修订（`running` 或 `awaiting_confirmation`）期间锁定人工编辑、一键归档与并发新修订（返回 `409`），允许覆盖重新生成或删除纪要时清理旧修订；`accept` 提交前复核草稿基线 `base_updated_at` 防止脏写。
- **前端 Tab 4 右栏 Agent 局部修订面板与左侧原地 Diff 预览**：
  - 复用 `useMinutesQuery` 2 秒轮询（在 `active_revision.status === 'running'` 时自动轮询）。
  - 在右侧预留槽位（`data-slot="minutes-agent-revision-slot"`）落地紧凑的 Agent 局部修订面板，支持输入自然语言指令、展示运行阶段进度、展示本轮变更摘要与校验提示，并提供整批「应用变更 / 放弃」（放弃时保留原指令在输入框便于微调重发；失败时展示错误并保留原指令）。
  - 在左侧纪要阅读视图中原地渲染 `Base vs Preview` 的增 / 改 / 删 Diff 对比（摘要、关键结论、分块概述卡片、待办表格、分块详情），且 Diff 视图中的新旧原文引用角标均可点击联动右侧下方原文溯源面板。

## 不做范围（Out of Scope）

- 不做单次修订会话内的多轮追改叠加、不做版本树、不做 `restore` 或历史中间轮回溯（用户可通过“应用后继续下一条修订”或“放弃后调整指令重发”完成迭代）。
- 不做逐条勾选局部采纳（挂起预览统一采用整批「应用变更」或「放弃」）。
- 不做局部修订阶段的 LLM 语义 Critic（仅保留确定性硬校验以保证速度与低幻觉）。
- 不改造既有归档三阶段快照事务与向量切片策略，也不改动既有 `minutes_graph` 的初稿生成与双层自检流程。
- 不在本变更内接入运行观测看板（Token / TTFT / Trace 埋点）或 ARQ 异步任务队列。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `minutes-generation`: 新增基于 LangGraph `AsyncPostgresSaver` + `interrupt()`/`Command(resume=...)` 的纪要单轮原子 HITL 局部修订能力、按稳定 ID 寻址的增/改/删局部 Patch 与确定性引用硬校验、活跃修订并发互斥与跨重启恢复，以及 Tab 4 右栏修订面板与左栏原地 Diff 交互。

## Impact

- **后端依赖与基础设施**：
  - `backend/pyproject.toml` 新增 `langgraph-checkpoint-postgres`、`psycopg[binary,pool]`；
  - `backend/app/core/checkpointer.py` 与 `backend/app/main.py` lifespan 管理 `AsyncPostgresSaver` 连接池生命周期与 `setup()`（含 Windows 事件循环兼容与单测 `InMemorySaver` 注入点）；
  - 新增 Alembic 迁移 `0007_add_minutes_revisions.py`（创建 `minutes_revisions` 表存储活跃及最近修订会话状态、令牌、基线时间、Patch 与预览数据）。
- **后端核心代码**：
  - `backend/app/agents/minutes_revision_graph/`（状态、Prompt、确定性合并与校验、HITL Graph）；
  - `backend/app/providers/llm.py`（新增局部 Patch 结构化生成方法与 `MockLLMProvider` 确定性实现）；
  - `backend/app/schemas/minutes.py`、`backend/app/models/minutes_revision.py`、`backend/app/services/minutes_service.py`、`backend/app/api/v1/minutes.py`。
- **前端核心代码**：
  - `frontend/src/types/meeting.ts`、`frontend/src/features/meetings/minutes/api.ts`；
  - 新增 `MinutesRevisionPanel.tsx`（接入 `data-slot="minutes-agent-revision-slot"`）与 `MinutesDiffView.tsx`（或增强 `MinutesReadView.tsx` 原地 Diff 展示），同步调整 `MinutesTab.tsx` 与 `MinutesToolbar.tsx` 的互斥禁用态与轮询条件。
- **自动化测试**：
  - 新增后端局部 Patch 合并与确定性校验单测、HITL `interrupt()`/`Command(resume=...)` 生命周期与并发/冷启动恢复测试，并运行前端 `vp check`、`tsc -b` 与 `vp build` 验证。
