# Design: 纪要 HITL 人机协同与自然语言局部修订

## Context

参见 `proposal.md - Why`。当前后端已具备：
- 纪要初稿生成与双层 Critic 自检图（`backend/app/agents/minutes_graph/`），但未挂载 LangGraph Checkpointer；
- 纪要 1:1 模型 `MeetingMinutes`（带稳定短标识 `dec_*`、`sec_*`、`act_*` 与真值回填的原文引用快照）以及 `Meeting -> MeetingMinutes` 行锁互斥、后台任务令牌（`generation_id`）和三阶段快照归档机制（`backend/app/services/minutes_service.py`）；
- 前端 Tab 4（`MinutesTab.tsx`）双栏布局与右侧上方预留槽位 `data-slot="minutes-agent-revision-slot"`。

本设计在完全不破坏现有初稿生成、人工编辑与归档事务不变量的前提下，落地基于 `AsyncPostgresSaver` + `interrupt()` + `Command(resume=...)` 的单轮原子局部修订闭环。

## Goals / Non-Goals

### Goals
- **单一草稿真值源**：`meeting_minutes` 始终为草稿唯一权威存储；修订提案在用户显式 `accept` 前不修改 `meeting_minutes` 正文与 `updated_at`。
- **真持久化 HITL 挂起恢复**：待确认提案通过 LangGraph `AsyncPostgresSaver` 持久化在 PostgreSQL 中，服务重启或页面刷新后仍可通过 `Command(resume=...)` 正常执行 `accept` 或 `reject`。
- **按稳定 ID 寻址的最小局部 Patch**：仅输出变动项的增/改/删操作，零 LLM 成本完成确定性引用真值与结构底线校验。
- **严谨并发互斥与冷启动收敛**：复用 `Meeting -> MeetingMinutes` 行锁序与数据库部分唯一索引杜绝双活跃修订；冷启动仅收敛 `running` 为 `failed`，保留 `awaiting_confirmation`。
- **直观的前端原地 Diff 体验**：左栏直接原地展示增/改/删对比且保持引用溯源联动，右栏预留槽提供紧凑的指令输入与确认操作。

### Non-Goals
- 不支持单次修订会话内的多轮追改叠加、版本树、历史中间轮回溯或 `restore` 操作。
- 不支持逐条勾选部分采纳，统一整批 `accept` 或 `reject`。
- 不在局部修订中引入 LLM 语义 Critic。
- 不更改 `minutes_graph` 的生成流程或归档三阶段快照事务。

## Decisions

### 1. 独立局部修订 HITL Graph（方案 A）与单轮原子提案（克制版 1）

**决策**：新增独立的 `backend/app/agents/minutes_revision_graph/`，不将局部修订并入既有初稿生成图 `minutes_graph`。

```text
START
  |
  v
prepare_revision  (整理草稿上下文、引用快照表、资料片段真值表)
  |
  v
generate_patch <----------------------------------+
  |                                               |
  v                                               | (硬校验失败且 retry_count < max_retries)
deterministic_check (0 LLM 成本：ID/引用/底线校验) |
  |                                               |
  +-- 未通过且可重试 --> increment_retry ---------+
  |
  v (通过，或重试耗尽且存在可硬清洗合法候选)
build_preview     (合并补丁、分配新条目稳定 ID、真值回填引用快照、生成预览)
  |
  v
human_review      (纯节点：调用 interrupt(preview_summary)，根据 resume 决策路由)
  |
  +--- decision == "accept" ---> apply_patch     (输出最终待落库草稿快照) ---> END
  +--- decision == "reject" ---> cancel_revision (标记已放弃)               ---> END
```

**理由与替代方案**：
- *替代方案（全生命周期单一长 Graph）*：把生成、编辑、修订、归档放进一条常驻 `thread_id`。该方案会让 Checkpoint State 与 `meeting_minutes` 形成双真值源，人工编辑、解除归档及历史旧草稿均需额外同步或重建线程，且与现有三阶段归档锁高度耦合。
- *单轮原子提案 vs 会话内多轮叠加*：多轮叠加容易诱发模型复述漂移或“回溯到中间某一轮”的复杂度膨胀；单轮原子提案让每次修订小步快跑、独立确认、零状态泥潭，同时完整保留 `AsyncPostgresSaver` + `interrupt()` + `Command(resume=...)` 核心架构。

### 2. 数据建模：独立 `minutes_revisions` 表 + 部分唯一索引

**决策**：新增 Alembic 迁移 `0007_add_minutes_revisions.py`，创建 `minutes_revisions` 表，而不是在 `meeting_minutes` 表上追加 JSONB 字段。

关键字段：
- `id`: `Integer` 主键自增
- `revision_id`: `String(36)` 唯一索引（UUID，作为对外路由参数与后台任务所有权令牌）
- `meeting_id`: `ForeignKey("meetings.id", ondelete="CASCADE")`（索引）
- `minutes_id`: `ForeignKey("meeting_minutes.id", ondelete="CASCADE")`（索引）
- `thread_id`: `String(128)` 唯一索引（`f"minutes-rev-{meeting_id}-{revision_id}"`）
- `status`: `String(32)` — `running | awaiting_confirmation | applied | rejected | failed | superseded`
- `stage`: `String(32)` — `PREPARING_REVISION | GENERATING_PATCH | DETERMINISTIC_CHECKING | BUILDING_PREVIEW | AWAITING_CONFIRMATION | APPLIED | REJECTED | FAILED`
- `instruction`: `Text`（用户指令，校验 `1 <= len <= 2000`）
- `base_updated_at`: `DateTime(timezone=True)`（受理时 `meeting_minutes.updated_at` 快照）
- `change_summary`: `Text | None`
- `patch_payload`: `JSONB | None`（经校验的局部 Patch）
- `preview_payload`: `JSONB | None`（合并并回填真值引用后的完整预览 `{overview, sections, action_items}`）
- `validation_warnings`: `JSONB`（非阻断提示列表，默认 `[]`）
- `retry_count`: `Integer`（默认 `0`）
- `error_message`: `Text | None`
- `created_by`: `ForeignKey("users.id", ondelete="CASCADE")`
- `created_at` / `updated_at` / `resolved_at`: `DateTime(timezone=True)`

**数据库级并发不变量**：
```sql
CREATE UNIQUE INDEX uq_minutes_revisions_active_per_minutes
ON minutes_revisions (minutes_id)
WHERE status IN ('running', 'awaiting_confirmation');
```

**`MeetingMinutesResponse.active_revision` 返回策略**：
- 查询当前 `minutes_id` 最新一条修订记录（`ORDER BY id DESC LIMIT 1`）：
  - 若 `status in ('running', 'awaiting_confirmation')` → 返回该记录作为 `active_revision`（前端据此轮询或渲染 Diff，且进入并发互斥态）；
  - 若 `status == 'failed'` 且 `base_updated_at == minutes.updated_at` → 返回该记录作为 `active_revision`（让轮询中的前端看到失败原因与原指令，但 **`failed` 不触发任何写互斥**，用户仍可直接编辑、归档或重新发起修订；新修订/编辑/重生成后因新记录或 `updated_at` 推进自动自然清除）；
  - 其他状态（`applied` / `rejected` / `superseded`）→ 返回 `None`。

### 3. LangGraph `AsyncPostgresSaver` 生命周期与 Windows 事件循环兼容

**决策**：新增 `backend/app/core/checkpointer.py` 封装 `MinutesCheckpointerManager` 并提供 FastAPI 依赖 `get_minutes_checkpointer()`：
- 配置项：`MINUTES_CHECKPOINTER_BACKEND: Literal["postgres", "memory"] = "postgres"`（默认 `postgres`）。
- Postgres 模式：
  - 将 `settings.database_url`（`postgresql+asyncpg://...`）规范化为 psycopg3 兼容连接串 `postgresql://...`。
  - 在 `lifespan` 启动时检测 Windows 事件循环：若当前运行在 `ProactorEventLoop`（psycopg3 异步模式不支持），抛出可读的明确中文启动错误并指引使用 `uvicorn --reload`（Windows 默认 `SelectorEventLoop`）或配置 `SelectorEventLoop` / `MINUTES_CHECKPOINTER_BACKEND=memory`。
  - 使用 `psycopg_pool.AsyncConnectionPool(conninfo=..., open=False, kwargs={"autocommit": True, "prepare_threshold": 0})` 打开连接池，创建 `AsyncPostgresSaver(pool)` 并执行 `await checkpointer.setup()`（幂等建表，不干扰 Alembic 迁移）；应用关闭时 `await pool.close()`。
- 测试与离线隔离：
  - 单测可通过 `app.dependency_overrides[get_minutes_checkpointer]` 或设置 `MINUTES_CHECKPOINTER_BACKEND=memory` 注入共享 `InMemorySaver`，实现零外部数据库依赖且完整覆盖 `interrupt()` / `Command(resume=...)`；
  - 另提供使用真实 PostgreSQL 的 `AsyncPostgresSaver` 集成测试，验证重启重建 graph 实例后按 `thread_id` 恢复 `Command(resume=...)` 成功。
- **State 可序列化铁律**：
  - 存入 LangGraph State 的所有字段均为纯 JSON/msgpack 可序列化基础类型（`dict` / `list` / `str` / `int` / `bool` / `None`），严禁将 `LLMProvider`、`AsyncSession` 或回调放入 State；外部依赖仅通过 `build_minutes_revision_graph(llm_provider, checkpointer, on_stage_change)` 闭包注入。
  - `human_review` 节点内严禁在 `interrupt(...)` 之前放置任何 LLM 调用或数据库副作用，确保 `Command(resume=...)` 重放节点头部时幂等安全。

### 4. 按稳定 ID 寻址的领域局部 Patch 契约与确定性硬校验

**决策**：新增严格 `json_schema`（OpenAI Structured Outputs `strict: true`）模型 `MinutesRevisionPatchPayload`：

```text
MinutesRevisionPatchPayload:
  change_summary: str                         # 简明概括本次局部修订内容
  summary_update: str | null                  # 非 null 时覆写 overview.summary，null 保持不变
  key_decisions_ops: [
    {
      op: "add" | "update" | "delete",
      target_id: str | null,                  # update/delete 必填现有 dec_*；add 为 null
      text: str | null,                       # add/update 必填非空文本；delete 为 null
      citation_segment_ids: int[] | null      # add 必填；update 为 null 表示沿用原快照，传数组则替换；delete 为 null
    }
  ]
  sections_ops: [
    {
      op: "add" | "update" | "delete",
      target_id: str | null,                  # update/delete 必填现有 sec_*；add 为 null
      title: str | null,                      # add 必填；update 为 null 保持不变；delete 为 null
      overview: str | null,                   # add 可空串；update 为 null 保持不变，"" 清空；delete 为 null
      detail: str | null,                     # add 必填；update 为 null 保持不变；delete 为 null
      citation_segment_ids: int[] | null      # add 必填；update 为 null 沿用原快照，传数组则替换；delete 为 null
    }
  ]
  action_items_ops: [
    {
      op: "add" | "update" | "delete",
      target_id: str | null,                  # update/delete 必填现有 act_*；add 为 null
      title: str | null,                      # add/update 必填；delete 为 null
      assignee: str | null,                   # add/update 完整提交该条最新值（允许 null）；delete 为 null
      due_date: str | null,                   # add/update 完整提交该条最新值（允许 null）；delete 为 null
      citation_segment_ids: int[] | null      # add 必填；update 为 null 沿用原快照，传数组则替换；delete 为 null
    }
  ]
```

**为何 `action_items_ops` 的 `update` 完整提交单条 `title/assignee/due_date`**：
`assignee` 和 `due_date` 本身可为 `null`（如“清除该待办负责人”），完整提交单条待办的 3 个短字段可彻底消除“`null` 究竟是清空还是保持不变”的歧义；而 `sections_ops` 的 `title/overview/detail` 均为非空或空串字符串，`null` 语义唯一代表“保持不变”。

**确定性硬校验规则（`evaluate_revision_patch`）**：
1. **非空有效变更**：`summary_update` 与三类 `*_ops` 不能全为空，且合并后的预览与原草稿至少存在 1 处实质差异（否则记 `empty_patch` 触发重试）。
2. **目标 ID 与冲突检查**：
   - `update`/`delete` 必须提供真实存在于原草稿的 `target_id`（否则记 `invalid_target_id`）；
   - `add` 的 `target_id` 必须为空；
   - 同一 `target_id` 在同一组操作中只能出现一次（否则记 `duplicate_target_id`）。
3. **必填字段与长度规范**：
   - `summary_update` 若非 `null` 必须去空后非空；
   - `key_decision` 的 `add`/`update` 必须 `text` 非空；
   - `section` 的 `add` 必须 `title` 与 `detail` 非空，`update` 若提供 `title`/`detail` 必须非空；
   - `action_item` 的 `add`/`update` 必须 `title` 非空；`assignee`/`due_date` 沿用 `_clamp_action_meta` 截断至 `<= 64` 字符。
4. **原文引用真值校验**：
   - 当 `citation_segment_ids` 为非 `null` 列表时，每个 ID 必须存在于本次会议选中资料的现存片段集合 `valid_segment_map`（或当 `update` 保留原已删资料的既有快照 ID 时，允许命中 `existing_snapshots`）；非法 ID 记 `invalid_segment_id`；
   - `add` 操作（当资料存在有效片段时）或 `update` 显式传空列表 `[]` 导致无有效引用时，记 `missing_citation`。
5. **合并后结构底线**：
   - 合并后 `overview.summary` 非空，且 `key_decisions` / `sections` / `action_items` 至少保留一项实质内容（否则记 `fatal_floor_violated`）。
6. **重试与择优兜底（`max_retries = 2`）**：
   - 校验未通过且未达上限时，把错误清单与上一轮 Patch 回传 `generate_patch` 做定向修正；
   - 内存中维护单槽 `best_candidate`（按是否满足结构/ID 底线 + 惩罚分择优）；重试耗尽时，若最优候选满足结构底线与全部 ID/字段合法性（仅残留非法引用），则硬清洗非法引用并写入 `validation_warnings` 后正常进入 `interrupt()` 挂起供人工审阅；否则抛出受控业务错误并将修订记录置为 `failed`（原草稿无损）。

### 5. REST API、并发锁序与冷启动恢复

新增 3 个端点（全部归属 `backend/app/api/v1/minutes.py`，跨用户访问返回 `404`）：
1. `POST /api/v1/meetings/{meeting_id}/minutes/revisions` → `202 Accepted`，返回最新 `MeetingMinutesResponse`（携带 `status="running"` 的 `active_revision`）。
   - 受理短事务按 `Meeting -> MeetingMinutes` 加行锁：
     - 校验 `minutes.status == "draft"`（否则 `409`）；
     - 校验当前无 `status in ('running', 'awaiting_confirmation')` 的活跃修订（否则 `409`）；
     - 创建 `MinutesRevision(status="running", stage="PREPARING_REVISION", base_updated_at=minutes.updated_at, ...)`，`flush` 组装 DTO 后 `commit`，再投递 `BackgroundTasks`。
   - 后台任务 `run_minutes_revision` 在启动加载前、阶段更新回调、挂起落库前、失败落库前均校验 `(revision_id, status='running')` 所有权令牌，且在调用 LLM 前关闭读事务（绝不在模型调用期间持锁）。
   - 后台运行 Graph 至 `interrupt()` 挂起后，于独立短事务按 `Meeting -> MeetingMinutes -> MinutesRevision` 行锁复核令牌与 `minutes.status == "draft"` 且 `minutes.updated_at == base_updated_at`，写入 `preview_payload`、`patch_payload`、`change_summary`、`validation_warnings` 并置 `status="awaiting_confirmation"`、`stage="AWAITING_CONFIRMATION"`。
2. `POST /api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/accept` → `200 OK`，返回应用变更后的 `MeetingMinutesResponse`（`active_revision` 为 `None`）。
   - 按 `Meeting -> MeetingMinutes -> MinutesRevision` 行锁复核：
     - `minutes.status == "draft"`、`revision.status == "awaiting_confirmation"`、`minutes.updated_at == revision.base_updated_at`（任一不满足返回 `409`）；
     - 通过 `checkpointer` 获取该 `thread_id` 状态并执行 `await graph.ainvoke(Command(resume={"decision": "accept"}), config=...)`（`human_review -> apply_patch -> END` 纯内存计算，无 LLM 调用，耗时毫秒级）；
     - 将确认后的草稿内容写入 `MeetingMinutes`（`summary`、`key_decisions`、`sections`、`action_items_draft`、`updated_at`），若存在 `quality_report` 则标记 `stale_after_edit = True`；将 `MinutesRevision` 置为 `status="applied"`、`stage="APPLIED"`、`resolved_at=now`，单事务原子 `commit`。
3. `POST /api/v1/meetings/{meeting_id}/minutes/revisions/{revision_id}/reject` → `200 OK`，返回原草稿 `MeetingMinutesResponse`（`active_revision` 为 `None`）。
   - 按 `Meeting -> MeetingMinutes -> MinutesRevision` 行锁复核 `revision.status == "awaiting_confirmation"`（否则 `409`）；
   - 调用 `await graph.ainvoke(Command(resume={"decision": "reject"}), config=...)`（`human_review -> cancel_revision -> END`）；
   - 将 `MinutesRevision` 置为 `status="rejected"`、`stage="REJECTED"`、`resolved_at=now`，`MeetingMinutes` 正文与 `updated_at` 保持不变，事务 `commit`。

**既有写接口的并发互斥调整**：
- `update_meeting_minutes`、`archive_meeting_minutes`（阶段一与阶段三）：检测到存在 `status in ('running', 'awaiting_confirmation')` 的活跃修订时返回 `409`（提示先等待或处理当前待确认的 AI 修订）。
- `start_minutes_generation`（覆盖重生成）：若存在 `running` 修订拒绝并返回 `409`；若存在 `awaiting_confirmation` 修订则在受理短事务内将其置为 `superseded`，阻止旧提案继续被应用。
- `delete_meeting_minutes`：级联删除 `minutes_revisions` 记录（若存在 `running` 修订拒绝删除，返回 `409`；`awaiting_confirmation` 允许删除并级联清理）。
- **冷启动恢复（单应用 Worker 模型）**：`recover_interrupted_minutes` 在启动时额外将历史遗留的 `minutes_revisions.status == 'running'` 收敛为 `status='failed'`、`stage='FAILED'` 并写入可重试提示；**严禁触碰 `status='awaiting_confirmation'`**，确保挂起提案跨重启完好保留。

### 6. 前端交互、原地 Diff 算法与极简组件组织

- **轮询复用**：`useMinutesQuery` 的 `refetchInterval` 扩展为 `current?.status === 'generating' || current?.active_revision?.status === 'running' ? 2000 : false`。
- **右侧修订面板（`MinutesRevisionPanel.tsx`）**：挂载在 `MinutesTab.tsx` 既有 `<div data-slot="minutes-agent-revision-slot" />` 中，仅在 `minutes.status === 'draft' && !editingActive` 时渲染：
  - 空闲 / 失败态：简洁输入框（`Textarea`）+「发起修订」按钮（支持 `Ctrl/Cmd + Enter`）；失败态在上方展示紧凑红色提示并保留原指令便于修改重发；
  - `running` 态：展示加载图标、当前修订阶段中文文案与提交的指令摘要；
  - `awaiting_confirmation` 态：展示原指令、`change_summary`、变更统计标签（如 `修改 2` / `新增 1` / `删除 1`）、可选 `validation_warnings` 提示条，以及主按钮「应用变更」与次按钮「放弃」（放弃成功后自动把原 `instruction` 写回输入框草稿）。
- **左侧原地 Diff（`diff.ts` + `MinutesDiffView.tsx`）**：
  - 当 `minutes.status === 'draft' && !editingActive && minutes.active_revision?.status === 'awaiting_confirmation' && minutes.active_revision.preview` 时，左栏由 `MinutesReadView` 切换为 `MinutesDiffView`；
  - `diff.ts` 纯函数按稳定 `id` 精确对齐 `base` 与 `preview`；
  - `MinutesDiffView` 复用与 `MinutesReadView` 一致的五段式排版与 `MinutesCitationChips`，对未改动条目保持清爽常态，对变更条目采用原地语义色标识（新增绿、删除红删除线、修改琥珀并仅对比实际改动字段），保持分块概述卡片平滑跳转与新旧引用角标联动右侧 `MinutesSourcePanel`。
- **工具栏互斥（`MinutesToolbar.tsx`）**：存在活跃修订（`running` / `awaiting_confirmation`）时禁用「编辑」「一键归档」按钮，运行中同时禁用「删除」「重新生成」。

### 实现铁律备忘
1. **Checkpointer State 纯数据化**：所有写入 `MinutesRevisionGraphState` 的数据均使用 `dict` / `list` / 基础类型，避免 msgpack 序列化失败；`human_review` 在 `interrupt()` 前绝无副作用。
2. **锁外调模型、短事务写库**：`run_minutes_revision` 读完上下文即退出读事务，调用 LLM 期间不持有 DB 连接/行锁；所有写事务统一遵循 `Meeting -> MeetingMinutes -> MinutesRevision` 锁序并带 `populate_existing=True`。
3. **无多余 refresh**：`flush()` 后直接组装响应 DTO 再 `commit()`。
4. **前端组件克制与规范**：不增加冗余副标题与解释性文案；全部复用既有 shadcn/ui（Base UI）组件与 `sonner` toast，不引入 Radix UI 或 `next-themes`；修改完成后使用 `pnpm exec vp check`、`pnpm exec tsc -b` 与 `pnpm run build` 验证。

## Risks / Trade-offs

- **[Risk] Windows 下以非 `--reload` 方式直接运行 `uvicorn` 时可能启用 `ProactorEventLoop`，导致 `psycopg` 异步连接池初始化失败** → Mitigation：在 `checkpointer.py` 启动阶段显式校验事件循环类型并给出清晰中文排障指引；开发文档与启动命令沿用 `uvicorn --reload`（`SelectorEventLoop`），同时保留 `MINUTES_CHECKPOINTER_BACKEND=memory` 兜底与单测隔离。
- **[Risk] 用户在 `awaiting_confirmation` 期间关闭页面、重启服务，或长时间未处理挂起提案** → Mitigation：因为 Postgres Checkpointer + `minutes_revisions` 双持久化，重新打开页面即可继续「应用变更」或「放弃」；且允许通过「重新生成」或「删除纪要」随时破除阻塞。
- **[Risk] LLM 在局部修改时忽略原有引用或编造不存在的 `target_id` / `segment_id`** → Mitigation：Prompt 显式注入带 ID 的草稿与 `[S数字]` 资料并强调 `update` 可传 `citation_segment_ids: null` 沿用原引用；确定性硬校验层严格拦截非法 ID 与引用并最多定向重试 2 轮，落库前真值回填绝不信任模型元数据。
- **[Risk] 待确认的 `preview_payload` 存在但后端意外丢失 Postgres checkpoint 记录（如手工清库）导致 `accept`/`reject` 时 `Command(resume=...)` 无法恢复** → Mitigation：在 `accept`/`reject` 前先通过 `await graph.aget_state(config)` 检查是否存在挂起中断；若 checkpoint 缺失，`reject` 允许优雅降级直接标记 `rejected` 解锁，`accept` 返回可读 `409` 并提示用户放弃后重新发起修订，避免卡死草稿。

## Migration Plan

1. 安装后端新增依赖 `langgraph-checkpoint-postgres`、`psycopg[binary,pool]` 并更新 `backend/uv.lock`。
2. 执行 Alembic 迁移 `uv run alembic upgrade head` 创建 `minutes_revisions` 表与活跃修订部分唯一索引。
3. FastAPI 启动 `lifespan` 自动调用 `checkpointer.setup()` 幂等初始化 LangGraph Postgres checkpoint 相关表。
4. 回滚策略：可先 `uv run alembic downgrade -1` 删除 `minutes_revisions` 表（不触及 `meeting_minutes` 既有字段与数据）；LangGraph 自动创建的 `checkpoints*` 表独立存在且不影响既有业务查询。
