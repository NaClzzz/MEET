# Design

## Context

变更动机与业务边界见 `proposal.md`，外部可观测行为契约见 `specs/minutes-generation/spec.md`。

当前代码基础与约束：
- **原子资料层已统一**：`material_segments` 表已同时承载音视频逐字稿（`start_ms`/`end_ms`/`speaker`）与 Markdown 章节（`heading`），每条均有自增主键 `id`。目前 `minutes_service._load_segments_for_materials()` 尚未将 `seg.id` 传入 `MaterialSegmentContext`。
- **纪要图现状**：`backend/app/agents/minutes_graph/graph.py` 仅为单节点 `START -> generate -> END`；`LLMProvider` 仅提供 `generate_structured_minutes()` 与 `stream_chat_completion()`。
- **持久化与读路径**：`meeting_minutes` 表将 `key_decisions`（现为 `list[str]`）、`sections`、`action_items_draft` 存为 JSONB；`rag/chunker.py` 与 `services/action_item_service.py` 也会读写这些字段。
- **前端工作台现状**：`MeetingsPage.tsx` 中 `TabsContent value="minutes"` 使用整页纵向滚动，`MinutesTab.tsx` 采用 `mx-auto max-w-4xl` 单栏居中布局，`useMinutesQuery` 在 `status === 'generating'` 时已每 2 秒自动轮询。

## Goals / Non-Goals

**Goals:**
- 在不改变 `material_segments` 表结构与 `action_items` 独立表结构的前提下，完成关键结论、分块纪要、待办事项三类条目的可验证引用绑定与后端真值回填。
- 将 `minutes_graph` 升级为确定性硬校验 + 基于资料的 LLM 语义审阅 + 有界定向重写 + 内存单槽防劣化择优的闭环，并在节点推进时更新 `generation_stage`、终态落库 `quality_report`。
- 保持历史 `meeting_minutes` JSONB 数据的零停机向后兼容读取，以及原始资料被删后的引用快照可读性。
- 重构 Tab 4 为左右独立滚动双栏（左纪要、右溯源+预留 HITL 上槽），保持阅读、编辑、归档主流程一致流畅。

**Non-Goals:**
- 不在本次变更中接入 `AsyncPostgresSaver` 或实现 HITL 中断/自然语言局部 Patch（但 `finalize` 保持独立收口节点以便后续顺接）。
- 不引入独立观测表、消息队列或新增前端推送通道（直接复用现有 2 秒轮询承载 `generation_stage`）。
- 不实现时间预算护栏、Critic 证据预展开对照块、零成本人名实体校验、停滞早停等额外扩展机制。

## Decisions

### 1. 引用契约与后端真值回填（Option B）

**方案选择**：
- 模型输出侧（`MINUTES_JSON_SCHEMA` 与 `GeneratedMinutesPayload`）：
  - `overview.key_decisions` 调整为对象数组 `{ text: string, citation_segment_ids: integer[] }`；
  - `sections[*]` 与 `action_items[*]` 各新增 `citation_segment_ids: integer[]`；
  - Prompt 明确要求每条关键结论、分块纪要与待办事项绑定 1~3 个来自输入 `[S{segment_id}]` 标记的真实片段 ID。
- 存储与响应侧（`MinutesCitation`）：
  ```python
  class MinutesCitation(BaseModel):
      segment_id: int
      material_id: int
      filename: str
      source_type: Literal["transcript", "markdown"]
      speaker: str | None = None
      start_ms: int | None = None
      end_ms: int | None = None
      heading: str | None = None
      quote: str = ""  # 原文截取约 80 字符快照，供原资料删除时降级展示
  ```
  - `overview.key_decisions` 存储与响应使用 `MinutesKeyDecisionItem`（`id: str` 稳定标识 `dec_<8hex>`、`text: str`、`citations: list[MinutesCitation]`）。
  - `sections[*]` 与 `action_items[*]` 新增 `citations: list[MinutesCitation]`。
- **真值回填机制**：模型只产 `segment_id`，后端在 `finalize` 中查 `valid_segment_map[segment_id]` 生成完整 `MinutesCitation` 并按原列表顺序去重、截断至最多 3 条。
- **历史与删除兼容**：
  - `_to_minutes_response()` 读取 `minutes.key_decisions` 时，若元素为 `str`，兼容转换为 `MinutesKeyDecisionItem(id=..., text=item, citations=[])`；缺失 `citations` 的旧 `section`/`action_item` 补空数组。
  - `rag/chunker.py` 改为读取 `decision.text`；`action_item_service.create_action_item()` 同步写入 `action_items_draft` 时附加 `"citations": []`。
- **编辑态引用校验（`PUT /minutes`）**：
  - 允许客户端提交各条目留存的 `citations`（支持前端点 `x` 删除某条引用）；
  - 服务端按以下优先级核验提交的 `citations`：若 `segment_id` 当前仍存在于本会议的 `material_segments` 表，按数据库真值重新水合；若对应资料已删除但该 `segment_id` 原本存在于当前 `meeting_minutes` 已落库的引用快照中，保留原快照；其余未在库中也未在原快照中的伪造引用一律过滤剔除，且单条去重截断至 ≤ 3 条。

**备选方案与权衡**：
- *在 Markdown 正文中嵌入行内 `[S12]`*：会被弃用，因为在可编辑的 `MinutesEditorView` 中会暴露原始标签，人工修改正文极易破坏引用。
- *仅给结论和待办挂引用*：虽然更简，但阅读长分块详情时无法一键定位该议题对应的讨论片段；给 `sections` 挂 1~3 个代表性锚点片段与结论/待办完全复用同一套模型，几乎无额外复杂度。

### 2. 双层 Critic LangGraph 拓扑与逻辑自洽修正

**图结构**：

```text
  START
    |
    v
  prepare_input  (build valid_segment_map & [S{id}] tagged user_prompt)
    |
    v
  generate_minutes  <------------------------------------------+
    |   (attempt == 0: full generate;                          |
    |    attempt > 0 : minimal-edit rewrite w/ prev draft +    |
    |                  structured feedback_issues)             |
    v                                                          |
  deterministic_critic  (0 LLM cost)                           |
    |                                                          |
    +-- FAIL --> update best_candidate                         |
    |              +-- retry_count < max_retries --> increment_retry
    |              +-- retry_count >= max_retries -> finalize
    |                                                          |
    +-- PASS                                                   |
    v                                                          |
  llm_critic  (material-only, enable_thinking=False,           |
    |          code-level self-consistency fix)                |
    |  update best_candidate                                   |
    +-- has error & retry_count < max_retries ----> increment_retry
    +-- no error OR retry_count >= max_retries ---> finalize
                                                       |
                                                       v
                                                      END
```

**确定性硬校验规则（`deterministic_critic`，0 LLM 成本）**：
1. **底线结构检查**：`overview.summary` 去空白非空，且 `key_decisions`、`sections`、`action_items` 不得全部为空（违反则标记 `fatal_floor_violated = True`）。
2. **必填字段检查**：保留的 `sections` 每项 `title`/`detail` 非空，`key_decisions` 每项 `text` 非空，`action_items` 每项 `title` 非空。
3. **引用真伪与归属检查**：任意条目中的每个 `segment_id` 必须存在于 `valid_segment_map`（即属于本次选中的 `source_material_ids`），否则逐条产出 `invalid_segment_id` 错误。
4. **引用覆盖检查**：每条非空 `key_decision` 与每条 `action_item` 至少包含 1 个合法 `segment_id`（`sections` 若存在非空分块，也要求至少 1 个合法 `segment_id`），缺失则产出 `missing_citation` 错误。
5. **去重与数量规范化**：单条存在重复 ID 或超过 3 个合法 ID 时，在硬校验阶段不因单纯超量/重复直接判失败（由 `finalize` 统一去重截断至 3 条），仅在存在非法 ID、缺引用或必填缺失时判不通过并跳过 `llm_critic` 直接打回重写。

**LLM 语义审阅（`llm_critic`）**：
- **审阅依据**：仅输入本次带 `[S{id}]` 标记的会议原始资料与本轮生成的草稿 JSON（含 `citation_segment_ids`），**不将 `meeting.agenda` 作为遗漏校验标准**。
- **审阅维度**：
  1. `material_omission`：原始资料中实际重点讨论的议题、拍板结论或明确待办被纪要遗漏；
  2. `unsupported_claim`：摘要、结论、分块详情或待办（含 `assignee` / `due_date`）出现原始资料未提及的编造内容；
  3. `citation_mismatch`：条目绑定的合法 `segment_id` 与该条目正文无支撑关系（张冠李戴）。
- **模型配置**：`LLMProvider` 新增 `review_minutes_semantics(system_prompt, user_prompt)`（底层可与 `generate_structured_minutes` 共用 OpenAI Structured Outputs 私有辅助方法），调用时显式传 `enable_thinking=False`（当底层 provider 支持该参数时）以降低审阅延迟；`MockLLMProvider` 默认返回确定性通过结果，并允许测试通过子类/Fake 注入任意序列的生成与审阅响应。
- **代码层逻辑自洽修正**：
  - 计算 `has_errors = any(issue.severity == "error" for issue in issues)`；
  - 若 `raw_passed is True and has_errors`：强制 `semantic_passed = False`，置 `self_consistency_corrected = True`；
  - 若 `raw_passed is False and not has_errors`：强制 `semantic_passed = True`（保留 `warning`，不触发无目标重写），置 `self_consistency_corrected = True`。

**定向重写策略（Way 1）**：
- 复用同一套 `MINUTES_JSON_SCHEMA`，`retry_count > 0` 时在系统提示中追加最小改动约束（仅修复清单所列问题，未报错条目与合法引用尽量保持不变），用户提示仅拼接「原始资料 + 上一轮草稿 JSON + 本轮结构化错误清单（带坐标、问题描述与修正要求）」，不累加多轮对话历史。
- `increment_retry` 作为独立轻量节点递增 `retry_count` 并写入 `feedback_issues`，保证 LangGraph 条件边函数纯粹无副作用。

### 3. 内存单槽 `best_candidate` 防劣化与重试耗尽兜底

- **内存驻留**：`best_candidate` 仅存在于单次 `graph.ainvoke()` 的 `MinutesGraphState` 中，不落独立数据库表；图执行返回后自动随函数栈释放。
- **惩罚分计算**：
  - 若本轮未通过确定性校验：`score = 100 + deterministic_error_count * 10`（确保任何通过硬校验的版本永远优于未通过硬校验的版本）；
  - 若本轮通过确定性校验：`score = semantic_error_count * 3 + semantic_warning_count * 1`。
- **更新条件**：仅当本轮候选满足结构底线（`not fatal_floor_violated`），且 `best_candidate is None` 或 `current_score <= best_candidate["score"]`（同分取较新版本）时原地覆盖 `best_candidate`。
- **终态分流（`finalize`）**：
  - 若本轮 `critic_passed == True`：直接采用本轮候选；
  - 若 `retry_count >= max_retries` 仍未通过：取出 `best_candidate`；若 `best_candidate is None`（说明全部尝试均违反结构底线）则抛出异常由 `minutes_service` 置 `status = "failed"`、`generation_stage = "FAILED"`；
  - 对最终选中的候选执行**最终硬清洗**：剔除所有不在 `valid_segment_map` 的 `segment_id`（累计 `sanitized_invalid_citations`）、去重并截断至 ≤ 3 条，随后从 `valid_segment_map` 回填 `MinutesCitation` 元数据并补齐稳定 `dec_`/`sec_`/`act_` ID。
  - 按结果构建 `quality_report` 并落库 `status = "draft"`（不阻塞后续人工归档）。

### 4. 阶段状态与 `quality_report` 可观测契约

- **`generation_stage` 枚举**：
  - 进行中：`PREPARING_INPUT`、`GENERATING_DRAFT`、`DETERMINISTIC_CHECKING`、`SEMANTIC_REVIEWING`、`REWRITING_DRAFT`、`FINALIZING`
  - 终态：`COMPLETED`、`COMPLETED_WITH_WARNINGS`、`FAILED`
- **进度更新方式**：`run_minutes_generation()` 传入一个轻量异步回调 `on_stage_change(stage: str)` 给 `invoke_minutes_graph()`，每个节点入口触发一次独立短事务更新 `meeting_minutes.generation_stage`（若更新失败仅记录 warning 日志，不中断主生成链路）。
- **`quality_report` 结构**：
  - `outcome`: `"COMPLETED_PASSED"`（首轮通过且无 warning）| `"COMPLETED_AFTER_RETRY"`（经重写通过且无 warning）| `"COMPLETED_WITH_WARNINGS"`（存在 warning，或重试耗尽择优兜底）
  - `critic_rounds`: int（1..3）
  - `retry_count`: int（0..2）
  - `critic_passed`: bool（`= deterministic_passed and semantic_passed`）
  - `deterministic_passed`: bool
  - `semantic_passed`: bool
  - `exhausted`: bool
  - `selected_attempt`: int（0..2）
  - `sanitized_invalid_citations`: int
  - `self_consistency_corrected`: bool
  - `stage_timings_ms`: `{ generate_ms, deterministic_ms, llm_critic_ms, total_ms }`
  - `issues`: `list[{ layer, severity, code, target_type, target_id, message }]`（记录最终采纳版本的未消除 error/warning 与兜底清洗提示）
- **状态重置**：每次重新生成受理时清空 `quality_report = None` 并重置 `generation_stage = "PREPARING_INPUT"`；服务启动恢复中断任务时同步将 `generation_stage` 置为 `"FAILED"`。

### 5. 前端 Tab 4 左文档右溯源双栏布局与交互

- **滚动容器调整**：
  - `MeetingsPage.tsx` 中 `TabsContent value="minutes"` 调整为 `flex min-h-0 flex-1 flex-col overflow-hidden p-0`（仅 Tab 4 下沉滚动到内部，避免干扰其余 Tab）。
  - 空态 / 选材生成 / 生成中 / 失败态保持居中有界容器；进入 `draft` / `archived` 后渲染全高分栏布局：
    - 顶部固定 `MinutesToolbar`（新增极简自检徽章：通过/修正通过/N 项待复核，点击 Popover 查看 `quality_report` 摘要与 `issues` 列表）。
    - 下方主区在桌面端（`lg:flex-row`）分为**左栏（`flex-1 min-w-0 overflow-y-auto`，纪要内容左靠 `max-w-3xl`）**与**右栏（`w-[380px] xl:w-[420px] shrink-0 border-l flex flex-col min-h-0`）**；窄屏降级为上下堆叠。
- **右栏上下分区**：
  - **上部预留槽位**：保持干净可扩展的容器挂载点，本期无 HITL 内容时不渲染任何多余占位卡片或文字。
  - **下部原文溯源面板（`MinutesSourcePanel`）**：
    - 管理当前激活的引用状态 `activeCitation: MinutesCitation | null`（以及可选的手动切换资料列表，默认跟随当前会议 `source_material_ids` 中的首份有效资料或最近点击引用）。
    - 点击左侧任意引用角标（如 `[03:12]`、`[议程 §2]`）：设置 `activeCitation` → 若目标 `material_id` 仍存在于 `materials` 中，调用既有 `useMaterialSegmentsQuery(meetingId, materialId)` 加载片段列表，滚动并高亮 `segment_id`；若为音视频，顶部挂载紧凑 `<audio>`/`<video>`（复用 `requestMaterialAccessToken`）并在媒体就绪后 `currentTime = start_ms / 1000`（不强制自动播放以免打扰，或定位后可一键播放），同时提供轻量「前往校对」链接跳 Tab 3。
    - 若目标 `material_id` 不存在于当前会议资料列表（说明原资料已被删除），面板直接展示 `activeCitation` 里的快照信息（文件名、时间戳/章节、说话人、`quote`）并清晰提示「原资料已删除，当前展示归档快照」。
- **编辑态（`MinutesEditorView`）**：
  - 表单值携带每条 `key_decisions`、`sections`、`action_items` 的 `citations` 数组；
  - 条目下方以轻量芯片展示既有引用，仅提供 `x` 移除按钮，不提供手动添加/选择片段 UI；保存时原样提交留存的 `citations` 数组。

## Risks / Trade-offs

- **[多轮 LLM 调用导致总耗时上升]** → `llm_critic` 默认关闭思考模式（`enable_thinking=False`），共享重试上限锁定 `max_retries = 2`，并在生成中通过 `generation_stage` 实时展示当前进度缓解等待焦虑。
- **[`overview.key_decisions` 响应结构变更影响前端与旧测试]** → 后端 `_to_minutes_response()` 兼容读取历史 `list[str]`；前后端类型与测试在同一次变更内同步更新，避免半切换状态。
- **[LLM 偶发持续编造非法 `segment_id`]** → `deterministic_critic` 在重试期拦截并反馈精准错误清单；重试耗尽时 `finalize` 通过 `best_candidate` 择优并强制剔除残留非法 ID，确保落库引用 100% 合法不坏链。
- **[编辑态保存时原始资料恰好已被删除]** → 服务端对提交的 `citations` 同时校验“现存 `material_segments`”与“当前纪要已有快照”，既防止伪造新引用，又避免误删已保留的历史快照。
- **[节点阶段写回 DB 增加少量写请求]** → 每次生成最多 6~10 次单行主键更新，耗时可忽略；阶段回调捕获异常仅记日志，确保不影响主生成任务。

## Migration Plan

1. 新增 Alembic 迁移脚本 `backend/alembic/versions/0005_add_minutes_stage_and_quality_report.py`（`revision = "0005_minutes_stage_quality"`，`down_revision = "0004_minutes_action_chunks"`）：
   - `upgrade()`：为 `meeting_minutes` 新增可空列 `generation_stage VARCHAR(32)` 与 `quality_report JSONB`。
   - `downgrade()`：删除 `quality_report` 与 `generation_stage` 两列。
2. 历史行无需数据迁移脚本：新增列默认 `NULL`，旧 JSONB 中的 `key_decisions: list[str]` 与无 `citations` 条目由后端读取层自动规范化。
3. 本地部署执行 `uv run alembic upgrade head` 即可平滑升级；若需回滚代码，执行 `alembic downgrade 0004_minutes_action_chunks` 即可。
