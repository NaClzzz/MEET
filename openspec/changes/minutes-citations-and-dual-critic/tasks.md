# Tasks

## 1. 数据模型、迁移与结构化契约升级

- [ ] 1.1 在 `backend/app/models/meeting_minutes.py` 新增 `generation_stage`（可空 `VARCHAR(32)`）与 `quality_report`（可空 `JSONB`）字段，并创建 Alembic 迁移脚本 `backend/alembic/versions/0005_add_minutes_stage_and_quality_report.py`（基于 `0004_minutes_action_chunks`）；执行 `cd backend && uv run alembic upgrade head` 验证迁移与回滚无报错
- [ ] 1.2 升级 `backend/app/schemas/minutes.py`：新增 `MinutesCitation`、`MinutesKeyDecisionItem`、`MinutesGenerationStage`、`CriticIssue`、`MinutesQualityReport`、`SemanticReviewPayload` 及对应 JSON Schema（`MINUTES_JSON_SCHEMA` 与 `SEMANTIC_CRITIC_JSON_SCHEMA`），为 `overview.key_decisions`、`sections`、`action_items` 补充 `citations` / `citation_segment_ids` 与更新校验模型；编写 Schema 单测覆盖旧版 `list[str]` 兼容、缺失 `id` 补齐与必填拦截并通过 `uv run pytest`
- [ ] 1.3 更新 `backend/app/agents/minutes_graph/state.py` 为 `MaterialSegmentContext` 补齐 `segment_id: int`，扩展 `MinutesGraphState`（含 `valid_segment_map`、`retry_count`、`max_retries`、`feedback_issues`、`best_candidate`、`stage_timings_ms`、`quality_report` 等字段），并同步适配 `backend/app/rag/chunker.py`（读取 `decision.text`）与 `backend/app/services/action_item_service.py`（新增待办写入 `"citations": []`）；运行 `cd backend && uv run pytest tests/test_minutes.py -v` 确认现有切片与待办测试通过

## 2. LLM Provider 扩展与双层 Critic LangGraph 闭环

- [ ] 2.1 在 `backend/app/providers/llm.py` 中抽象通用 OpenAI Structured Outputs 调用辅助方法，扩展 `LLMProvider.review_minutes_semantics(system_prompt, user_prompt)`（`OpenAICompatibleLLMProvider` 审阅调用显式关闭 `enable_thinking=False`），并在 `MockLLMProvider` 中补齐从 `[S{id}]` 提取真实片段 ID 的确定性纪要生成与确定性语义审阅实现；补充 Provider 单元测试验证结构化解析与 mock 行为并通过 `uv run pytest`
- [ ] 2.2 在 `backend/app/agents/minutes_graph/` 实现完整多节点自检闭环（`prepare_input -> generate_minutes -> deterministic_critic -> llm_critic -> increment_retry -> finalize -> END`）：实现 `[S{id}]` 提示词构建、0 成本确定性硬校验（底线结构、合法 `segment_id` 归属、引用覆盖、必填校验）、仅基于会议资料的 `llm_critic`（不校验议程）及双向逻辑自洽修正（`self_consistency_corrected`）、Way 1 最小改动定向重写（共享 `max_retries = 2`）、内存单槽 `best_candidate` 惩罚分择优、`finalize` 硬清洗与真值元数据回填以及 `on_stage_change` 阶段回调
- [ ] 2.3 为 `minutes_graph` 编写核心单元测试（新建或扩充 `backend/tests/test_minutes_graph.py`），使用脚本化 Fake `LLMProvider` 覆盖：首轮直通 `COMPLETED_PASSED`、伪造 ID 被确定性校验拦截并跳过 `llm_critic` 重写修复（`COMPLETED_AFTER_RETRY`）、语义审阅 `passed=true` 含 `error` 触发逻辑自洽修正、重写劣化触及上限时回退采纳 `best_candidate` 并硬清洗输出 `COMPLETED_WITH_WARNINGS`、以及空壳底线不满足抛出失败；运行 `cd backend && uv run pytest tests/test_minutes_graph.py -v` 全部通过

## 3. 后端纪要服务与 API 集成

- [ ] 3.1 更新 `backend/app/services/minutes_service.py`：`_load_segments_for_materials()` 注入 `segment_id`；`start_minutes_generation()` 初始化 `generation_stage = "PREPARING_INPUT"` 并清空旧 `quality_report`；`run_minutes_generation()` 接入阶段回调短事务更新、持久化 `quality_report` 与终态 `generation_stage`（异常/重启收敛置 `FAILED`）；`_to_minutes_response()` 兼容旧版 `key_decisions: list[str]` 与缺失 `citations` 记录
- [ ] 3.2 更新 `backend/app/services/minutes_service.py` 的 `update_meeting_minutes()`，支持草稿态保存留存的 `citations` 与删除引用，并对提交的引用执行服务端校验（优先按现存 `material_segments` 真值水合，原资料已删除时仅保留当前纪要既有快照，过滤伪造引用并限制单条 ≤ 3 条）
- [ ] 3.3 扩展 `backend/tests/test_minutes.py` 集成测试，覆盖带引用真值回填的完整生成与归档流程、`generation_stage` 与 `quality_report` 返回、旧版 `list[str]` 数据读取与归档兼容、原资料删除后引用快照保留、以及草稿编辑移除引用与过滤伪造引用；运行 `cd backend && uv run pytest tests/test_minutes.py -v` 全部通过

## 4. 前端类型、Tab 4 双栏重构与原文溯源交互

- [ ] 4.1 更新 `frontend/src/types/meeting.ts`，新增 `MinutesCitation`、`MinutesKeyDecisionItem`、`MinutesGenerationStage`、`MinutesCriticIssue`、`MinutesQualityReport` 类型，并同步更新 `MinutesOverview`、`MinutesSectionItem`、`MinutesActionItem`、`MeetingMinutesDetail`、`MinutesUpdateInput`；运行 `cd frontend && pnpm exec tsc --noEmit` 确认类型定义无误
- [ ] 4.2 重构 `frontend/src/features/meetings/MeetingsPage.tsx`（Tab 4 改为全高无外层滚动容器）与 `frontend/src/features/meetings/minutes/MinutesTab.tsx`：草稿/归档态升级为桌面端左纪要右溯源双栏独立滚动布局（右侧栏上方预留无冗余占位的 HITL 挂载槽位，下方渲染原文溯源面板，窄屏降级上下布局）；生成中骨架屏实时展示 `generation_stage` 中文阶段文案
- [ ] 4.3 新增原文引用角标组件与右侧原文溯源面板组件（`frontend/src/features/meetings/minutes/MinutesCitationChips.tsx`、`MinutesSourcePanel.tsx`）：支持点击关键结论、待办事项与分块标题旁的引用角标联动右侧切换对应资料、加载片段列表并滚动高亮目标 `segment_id`；音视频资料附带顶部紧凑播放器自动定位至 `start_ms` 并提供跳转 Tab 3 校对入口；原资料已删除时展示引用快照并提示原资料已删除
- [ ] 4.4 升级 `frontend/src/features/meetings/minutes/MinutesReadView.tsx`、`MinutesToolbar.tsx` 与 `MinutesEditorView.tsx`：阅读态渲染三类条目引用角标并触发右侧定位；工具栏展示克制的自检状态徽章与可展开 `quality_report` / 待复核问题 Popover；编辑态兼容结构化 `key_decisions`、保留各条目原有引用并支持点击 `x` 删除单条引用（不提供手动选片段）

## 5. 跨端集成校验

- [ ] 5.1 运行完整后端测试套件 `cd backend && uv run pytest -v`，确认全部测试通过且无回归
- [ ] 5.2 运行完整前端检查与构建 `cd frontend && vp check && pnpm exec tsc --noEmit && vp build`，确认格式、Lint、TypeScript 类型与生产构建全部通过

