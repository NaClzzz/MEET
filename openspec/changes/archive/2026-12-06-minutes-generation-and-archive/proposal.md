# Proposal

## Why

当前 MEET Agent 已完成阶段 1.1（会议与资料管理）和阶段 1.2（音视频转写与 Markdown 原生解析），统一将会议内容沉淀到 `material_segments` 表中，但会议工作台 Tab 4「会议纪要」仍为占位状态，缺少从原始会议资料自动提炼结构化纪要、人工审阅微调并归档入库（结构化待办表与 `pgvector` 向量知识库）的核心能力。实现最简版纪要生成与归档后，系统即可为阶段 1.4 的 AI 助手流式问答与阶段 2 的 Critic 自检、HITL 局部修订打下完整数据与编排基础。

## What Changes

- **数据库与迁移（Alembic `0004`）**：新增 `meeting_minutes`（与 `meetings` 1:1 关联）、`action_items`（归档后同步的结构化待办表）和 `knowledge_chunks`（`pgvector` `vector(1024)` + HNSW 余弦索引，支持 `material_id` 删除置空 `ON DELETE SET NULL` 与 `meeting_id` 级联删除）三张表。
- **可插拔 LLM 与 Embedding Provider**：在 `backend/app/providers/` 下基于官方 `openai` SDK（`AsyncOpenAI` + 直连 `httpx` `trust_env=False`）抽象 `LLMProvider` 与 `EmbeddingProvider`，默认对接百炼 OpenAI 兼容接口（`deepseek-v4.1-flash-1017` 开启思考模式 + 严格 `json_schema` 结构化输出、`qwen3.7-text-embedding-flash` `1024` 维分批向量化），留空自动回退 `DASHSCOPE_*` 配置，并配套 `mock` Provider 供离线测试。
- **单节点 LangGraph 纪要生成图**：在 `backend/app/agents/minutes_graph/` 构建 `START -> generate -> END` 状态图，汇总会议元信息与所选已就绪资料的 `material_segments`，输出「纪要总览 + 分块纪要（含概述与详情）+ 待办事项」固定 JSON，并由后端自动为分块与待办补齐轻量稳定 `id`。
- **纪要异步生成、编辑与同步归档 API**：新增 `/api/v1/meetings/{meeting_id}/minutes` 系列接口，覆盖查询、异步生成/覆盖重新生成（`202` + `BackgroundTasks` + `lifespan` 重启收敛，受理重生成时立即清理旧归档以保持强一致不变量）、草稿编辑保存、同步一键归档（事务外分批向量化 + 事务内原子写入 `action_items` 与 `knowledge_chunks`，待办仅入关系表不入向量库）、解除归档与删除，全链路严格按会议归属做跨用户 `404` 隔离。
- **会议工作台 Tab 4「会议纪要」前端实现**：替换 `MeetingsPage.tsx` 占位区，在 `frontend/src/features/meetings/minutes/` 实现空态选材生成、生成中 2s 轮询骨架屏、失败重试、交互模式 A 的清爽阅读态（总览无 Card -> 两列 Card 分块概述锚点导航 -> 待办轻量表格 -> 分隔线 -> 类 Markdown 分块详情）与草稿编辑态（除待办支持增删行外，其余区块仅支持条目内编辑，把结构性变动留给后续 Agent 修订），以及已归档只读态与解除归档/重新生成/删除操作。

## 不做范围（Out of Scope）

- **不做**全局 AI 助手流式问答界面与向量检索对话接口（留到阶段 1.4）。
- **不做** Critic 自检节点、自动打回重写循环与原文时间戳/片段 ID 溯源跳转（Citation）（留到阶段 2）。
- **不做** LangGraph `AsyncPostgresSaver` 持久化、`thread_id`、`interrupt()` / `Command(resume=...)`、`revising` 状态、自然语言指令触发 Agent 局部修订以及修订历史/Diff 对比（留到阶段 2）。
- **不做**待办事项进向量库（严格坚持结构化与非结构化检索分离）与待办勾选完成状态流转。
- **不做**编辑态分块/核心结论的新增删除、拖拽排序、富文本所见即所得编辑器（如 Tiptap）与定时自动保存。
- **不做** ARQ 异步任务队列迁移与运行观测（Token / TTFT / Trace）持久化看板（留到阶段 3）。

## Capabilities

### New Capabilities
- `minutes-generation`: 提供单场会议 1:1 结构化纪要的异步生成与覆盖重生成（LangGraph 单节点 + OpenAI 兼容 Structured Outputs）、草稿审阅与条目级编辑、同步一键归档入库（结构化待办表与 `pgvector` 语义切片分离存储）、解除归档与删除，以及前端会议工作台 Tab 4 的总览速读与分块详述交互能力。

### Modified Capabilities
<!-- 本次变更未修改现有 meeting-management、material-management 或 transcription-and-parsing 的既有规范需求 -->

## Impact

- **后端依赖**：`backend/pyproject.toml` 新增 `langgraph`、`openai`、`pgvector`。
- **后端配置**：`.env.example` 与 `backend/app/core/config.py` 新增 `LLM_*`（`LLM_PROVIDER`、`LLM_MODEL`、`LLM_ENABLE_THINKING`、`LLM_API_KEY`、`LLM_BASE_URL`）与 `EMBEDDING_*`（`EMBEDDING_PROVIDER`、`EMBEDDING_MODEL`、`EMBEDDING_DIMENSIONS`、`EMBEDDING_BATCH_SIZE`、`EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`）配置项。
- **后端代码**：新增 Alembic 迁移 `0004`、ORM 模型（`meeting_minutes` / `action_items` / `knowledge_chunks`）、`providers/llm.py`、`providers/embedding.py`、`agents/minutes_graph/`、`rag/chunker.py`、`schemas/minutes.py`、`services/minutes_service.py`、`api/v1/minutes.py`，并在 `main.py` lifespan 增加中断纪要生成任务收敛。
- **前端代码**：通过 shadcn/ui 新增 `checkbox` 与 `skeleton` 组件；新增 `frontend/src/features/meetings/minutes/` 模块及类型定义，替换 `MeetingsPage.tsx` Tab 4 占位。
- **测试**：新增后端单元测试与接口集成测试（基于 `mock` LLM/Embedding Provider 离线覆盖全状态机、切分入库、级联与跨用户隔离）。
