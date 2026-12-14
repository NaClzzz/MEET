# Proposal

## Why

当前 MEET 项目的会议纪要生成处于阶段 1 MVP 形态：LangGraph 仅有单个 `generate` 节点，单次大模型输出直接落库，既没有可核验的原文溯源引用，也缺少对模型幻觉、遗漏和编造引用的自动检查闭环。为了迈入阶段 2、显著提升纪要可信度与审阅效率，需要将纪要生成升级为「可验证原文溯源 + 双层 Critic 自检闭环」，并重构会议工作台 Tab 4 为左文档、右溯源双栏布局，同时为下一期的 HITL 自然语言局部修订预留侧栏空间。

## What Changes

- **可验证原文溯源（关键结论、分块纪要、待办事项全覆盖）**：
  - 将原子资料片段的真实数据库 `segment_id` 注入纪要生成上下文（`[S{segment_id}]`），模型为每条关键结论、分块纪要与待办事项输出 1~3 个支撑片段 ID。
  - 后端从 `material_segments` 表按真值回填引用的元数据快照（`segment_id`、`material_id`、`filename`、`source_type`、`speaker`、`start_ms`、`end_ms`、`heading`、`quote`），杜绝模型编造时间戳或说话人。
  - **BREAKING（响应结构演进，存储读层向后兼容）**：`overview.key_decisions` 的 API 契约由纯字符串数组 `string[]` 升级为结构化条目数组 `{ id, text, citations }`；`sections[*]` 与 `action_items[*]` 新增 `citations` 数组字段；服务端读取历史 JSONB 数据时向后兼容旧版 `string[]` 及缺少 `citations` 的条目。
- **双层 Critic 自检闭环与有界定向重写**：
  - 将 `minutes_graph` 升级为 `prepare_input -> generate_minutes -> deterministic_critic -> llm_critic -> (定向重写循环, max_retries=2) -> finalize` 的多节点有界自检图。
  - 第一层 `deterministic_critic`（0 LLM 成本）校验底线结构、引用 `segment_id` 真实性与会议资料归属、结论与待办引用覆盖以及必填字段完整性。
  - 第二层 `llm_critic`（默认关闭思考模式，仅以会议原始资料为准、不校验议程）审阅资料重要内容遗漏、无依据幻觉断言以及引用与正文的语义对齐，并在代码层强制执行逻辑自洽修正（存在 `error` 时强制 `passed=false`；无 `error` 时归一化为不触发盲目重写）。
  - 触发重试时基于上一轮草稿与结构化错误清单执行最小改动定向重写（共享重试上限 `max_retries=2`），在图内存中维护单槽 `best_candidate` 防劣化；重试耗尽后，底线不满足置 `failed`，可降级则经 `finalize` 硬清洗残留非法引用并落库 `draft` 与 `quality_report`（不阻塞人工归档）。
- **明确阶段状态与可观测埋点**：
  - `meeting_minutes` 新增 `generation_stage`（记录生成中实时阶段，供前端现有 2 秒轮询展示）与 `quality_report` JSONB（记录 `outcome`、`critic_rounds`、`retry_count`、`critic_passed`、`deterministic_passed`、`semantic_passed`、`exhausted`、`selected_attempt`、`sanitized_invalid_citations`、`self_consistency_corrected`、`stage_timings_ms` 与 `issues`）。
- **会议工作台 Tab 4 双栏重构与编辑态引用管理**：
  - Tab 4 改为左侧纪要正文左靠 + 右侧独立滚动协同/溯源栏：右侧上方预留后续 Agent 自然语言局部修订槽位（本期不展示冗余占位文案），下方统一展示被点击引用的原始资料片段列表并高亮定位（音视频附带顶部紧凑播放器并自动定位到 `start_ms`，Markdown 按章节列表定位；若原资料已被删除则展示引用快照并提示原资料已删除）。
  - 工具栏展示克制的自检状态徽章，点击可展开待复核问题清单；`draft` 编辑态保留原有引用并仅支持点击 `x` 移除不再匹配的引用（不要求编辑态手动挑选 `segment_id`）。

## 不做范围（Out of Scope）

- 不包含基于 `AsyncPostgresSaver` 的 HITL 挂起恢复、自然语言局部修订（Diff/Patch）及其输入框 UI（仅在 Tab 4 右侧栏布局上预留上方槽位，留待下一期独立变更）。
- 不包含阶段 3 独立的 `agent_run_logs` 运行观测表与 `recharts` 观测看板（本期仅将本次生成的核心观测字段沉淀在 `meeting_minutes.quality_report` 与结构化日志中）。
- 不做时间预算护栏（Deadline Guard）、Critic 证据预展开对照块、零成本人名实体校验、停滞早停（No-Progress Stop）及右侧原文双向高亮边条等额外发散优化。
- 不对会议议程（`meeting.agenda`）做遗漏校验；语义审阅严格以本次选中的会议资料内容为唯一依据。
- 不改动 `action_items` 独立关系表结构与待办总览页面交互，不引入新的外部组件库或队列中间件。

## Capabilities

### New Capabilities
<!-- 本次变更为既有纪要生成与工作台能力演进，不引入新的顶层 capability -->

### Modified Capabilities
- `minutes-generation`: 升级结构化纪要契约以支持关键结论、分块纪要与待办事项的可验证原文引用；将单节点纪要生成升级为双层 Critic 自检、逻辑自洽修正、防劣化择优与有界定向重写闭环；新增生成阶段状态与结构化质量报告持久化；升级 Tab 4 为左文档右溯源双栏布局及草稿编辑态引用保留/移除交互。

## Impact

- **数据库与迁移**：新增 Alembic 迁移 `0005_add_minutes_stage_and_quality_report.py`，为 `meeting_minutes` 表新增 `generation_stage`（`VARCHAR(32)`）与 `quality_report`（`JSONB`）可空列；兼容历史 `key_decisions`、`sections`、`action_items_draft` 数据。
- **后端核心模块**：
  - `backend/app/models/meeting_minutes.py`、`backend/app/schemas/minutes.py`
  - `backend/app/providers/llm.py`（扩展通用结构化 JSON 调用能力以支撑 `llm_critic`，并在 `MockLLMProvider` 中支持可控测试行为）
  - `backend/app/agents/minutes_graph/`（重构 `state.py`、`graph.py`，拆分确定性校验与语义审阅节点）
  - `backend/app/services/minutes_service.py`、`backend/app/services/action_item_service.py`、`backend/app/rag/chunker.py`
- **前端核心模块**：
  - `frontend/src/types/meeting.ts`
  - `frontend/src/features/meetings/MeetingsPage.tsx`
  - `frontend/src/features/meetings/minutes/`（`MinutesTab.tsx`、`MinutesToolbar.tsx`、`MinutesReadView.tsx`、`MinutesEditorView.tsx` 及新增右侧原文溯源面板与引用角标组件）
- **测试**：扩展 `backend/tests/test_minutes.py` 及图/校验单元测试，覆盖引用真值回填、双层 Critic 拦截与重写、自洽修正、防劣化择优、重试耗尽降级、编辑态引用删除与历史数据兼容；前端通过 `vp check`、`tsc --noEmit` 与 `vp build` 验证。
