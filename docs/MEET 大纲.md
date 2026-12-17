# MEET Agent 智能会议纪要与问答助手

## 项目概述

**MEET Agent** 是一个面向真实会议场景的 AI 全栈 Agent 应用，覆盖**音视频与 Markdown 会议资料接入 → 音视频转写与校对 → Agent 纪要生成与自检 → 人机协同修订 → 知识库沉淀 → Agentic RAG 对话问答 → 运行观测**的完整闭环。

项目聚焦 **Agent 工程能力、人机协同（Human-in-the-Loop）、混合检索问答与可观测性**，采用轻量鉴权方案，以“单场会议”为核心工作台组织业务流转。

---

## 技术栈

### 前端

- **核心框架**：React + TypeScript
- **构建与工具链**：Vite+（内置 Oxlint + Oxfmt）
- **包管理器**：pnpm
- **路由**：React Router
- **客户端状态管理**：Zustand
- **服务端状态管理**：TanStack Query
- **样式与组件**：Tailwind CSS + shadcn/ui（Base UI）
- **表单与校验**：React Hook Form + Zod
- **图表**：recharts（用于运行观测看板）
- **虚拟列表**：`@tanstack/react-virtual`（优化长逐字稿渲染性能）
- **Hooks 工具库**：ahooks（按需使用）
- **HTTP 请求**：ky
- **流式通信（SSE）**：Fetch `ReadableStream` / `@microsoft/fetch-event-source`（支持 `POST` 流式问答与任务进度推送）
- **类型检查与测试**：`tsc --noEmit` + Vitest

### 后端与基础设施

- **Web 框架**：Python + FastAPI + Uvicorn
- **包管理器**：uv
- **ORM 与迁移**：SQLAlchemy 2.0（async）+ Alembic
- **数据库与向量库**：PostgreSQL 17 + pgvector（关系数据、全文检索、向量检索一体化）
- **缓存、限流与异步任务**：Redis + ARQ（负责音视频转写、Markdown 解析切片与向量化等耗时任务，支持进度追踪与失败重试）
- **认证**：轻量 JWT 认证（支持基础登录与演示账号切换）
- **文件处理与转写**：
  - 文档解析：Markdown 原生解析
  - 音视频处理与转写：ffmpeg（音频抽取）+ 千问 ASR 模型
  - 存储：抽象文件存储层（本地磁盘 / MinIO S3 兼容）
- **后端测试**：pytest + pytest-asyncio + httpx

### Agent 与 RAG

- **Agent 编排框架**：LangGraph（配合 Postgres Checkpointer 实现状态持久化与人机协同中断恢复）
- **模型接入**：OpenAI 兼容接口（便于切换不同 LLM 与 Embedding 模型）
- **文本切分**：双层时序/章节切分（逐字稿按“说话人轮次 + 时间窗口”聚合并保留时间戳；Markdown 按标题层级切分）
- **结构化输出约束**：Structured Outputs + JSON Schema（保证纪要、行动项与引文溯源格式稳定）

---

## 项目架构

系统采用前后端分离 + 异步 Worker + 双核心 LangGraph 架构：

```mermaid
flowchart LR
    Web["React 前端工作台"] -->|REST / SSE| API["FastAPI 后端"]
    API --> PG["PostgreSQL 17 + pgvector"]
    API --> Redis["Redis"]
    Redis --> Worker["ARQ 异步 Worker"]
    Worker -->|音视频转写 / Markdown 解析 / 切分入库| PG
    API --> Graph1["LangGraph: 纪要生成与修订 Agent"]
    API --> Graph2["LangGraph: 智能助手对话 Agent"]
    Graph1 --> LLM["LLM / Embedding API"]
    Graph2 --> LLM
    Graph1 & Graph2 -->|Trace / Token / 耗时| PG
```

### 核心 Agent 工作流设计

1. **纪要生成与修订 Agent（多步流水线 + 自检 + 人机协同）**
   - **资料汇聚与预处理**：汇总会议关联的已校对逐字稿与 Markdown 补充资料切片。
   - **结构化生成节点**：基于 Structured Outputs 生成主题摘要、核心结论、分块具体纪要与待办事项，并为关键结论附带原文时间戳/片段溯源。
   - **自检节点（Critic）**：组合确定性代码硬校验（时间戳/片段 ID 真实存在性、待办负责人与截止时间完整性）与 LLM 语义审阅（议程遗漏与幻觉检查）；不通过则触发自动修正（限制最大重试次数）。
   - **人机协同（HITL）**：借助 LangGraph Checkpointer 挂起等待用户审阅，支持**人工直接编辑**或输入自然语言指令触发 **Agent 局部修订**，确认无误后执行**归档入库**（写入结构化待办与向量知识库）。

2. **智能助手对话 Agent（Agentic RAG + Tool Calling）**
   - **意图路由与 Query 改写**：结合对话上下文与关联会议范围改写检索词，判断调用工具策略。
   - **多工具协同**：
     - `search_knowledge`：混合检索（pgvector 向量检索 + PostgreSQL 全文检索 + 会议/时间/说话人元数据过滤）。
     - `get_meeting_minutes`：读取指定会议的完整归档纪要。
     - `query_action_items`：通过结构化 SQL 查询待办事项（负责人、状态、截止时间等）。
   - **带溯源流式输出**：通过 SSE 实时推送工具调用状态、生成正文以及可点击跳转的原文引用卡片。

---

## 重要链路与实体

**主链路**：`创建会议 -> 上传资料（视频/音频/Markdown）-> 异步转写与说话人校对 -> Agent 多步生成与自检 -> 人工/Agent 协同修订 -> 归档沉淀入库 -> 全局 AI 对话问答`

- **会议（Meeting）**：主题、开始/结束时间、主持人、参会人、议程（会议简介）、关联资料；操作：`修改 / 删除`。
- **资料（Material）**：文件名、资料类型（视频/音频/Markdown）、大小、上传人、上传时间；操作：`发起转写（音视频）/ 查看 / 下载 / 删除`。
- **转写任务（TranscriptionTask）**：关联会议、文件名、状态（`排队中 / 转写中 / 已完成 / 失败`）、进度、发起人、重试次数、发起时间；操作：`重试 / 查看内容`。
- **音视频转写内容（Transcript）**：关联会议、文件名、时长、状态（`未转写 / 转写中 / 已完成 / 失败`）、带时间戳的逐字稿分段；支持 **AI 建议说话人**与**人工修订**。
- **会议纪要（Minutes）**：关联会议、关联资料、状态（`生成中 / 待修订 / Agent 修订中 / 已归档`）、结构化内容（主题摘要、核心结论、分块具体纪要、待办事项、原文溯源引用）；操作：`人工修订 / Agent 局部修订 / 归档并入知识库 / 删除`。
- **运行观测记录（AgentRunLog）**：调用类型（纪要生成 / Agent 修订 / 对话问答）、关联会议、执行状态、Prompt/Completion Token、总耗时与首字延迟（TTFT）、LangGraph 节点 Trace、失败错误信息。

---

## 页面分区

前端采用精简导航结构，包含 **3 个核心一级视图**：

### 1. 会议工作台（核心主视图）
以**单场会议**为中心组织完整处理链路，避免跨菜单频繁切换：
- **左侧**：会议列表（支持新建会议、搜索筛选、快速切换）。
- **右侧聚合详情区（按流转顺序分 Tab）**：
  - **信息编辑**：维护当前会议的主题、起止时间、主持人、参会人与议程。
  - **资料管理**：上传与管理当前会议的音视频及 Markdown 资料，对音视频发起转写。
  - **转写任务**：查看音视频转写任务进度与重试操作，点击已完成的任务进入虚拟列表逐字稿校对（支持采纳 AI 建议说话人、人工修订与时间戳定位）。
  - **会议纪要**：展示结构化纪要、待办事项与原文溯源引用；支持人工编辑、对话式发起 Agent 局部修订，以及一键归档入知识库。

### 2. AI 助手（全局对话视图）
- 面向已归档知识库的流式问答界面，支持选择**全局范围**或**关联特定一场/多场会议**。
- 展示 Agent 的思考/工具调用过程（检索知识库、查询待办等）与可点击的原文引用来源。

### 3. 运行观测（全局观测视图）
- 使用 `recharts` 展示 AI 调用量、成功率、Token 消耗趋势、平均耗时与首字延迟（TTFT）。
- 提供调用日志列表与失败记录排查，支持查看单次执行的 LangGraph 节点耗时与输入输出 Trace。

---

## 设计决策

1. **聚焦核心业务，精简鉴权**：采用轻量 JWT 鉴权，不做复杂组织架构与 RBAC 后台，将工程精力集中于 Agent 编排、RAG 检索与流式交互体验。
2. **PostgreSQL + pgvector 一体化存储**：同时承担关系业务表、待办结构化查询、全文检索与向量检索，降低运维复杂度，并天然支持按会议 ID、时间范围、说话人做精确元数据过滤。
3. **ARQ + Redis 解耦长耗时任务**：将音视频转写、文件解析与切片入库全部放入异步 Worker，避免阻塞 FastAPI 主进程，并支持任务进度推送与失败重试。
4. **结构化数据与非结构化检索分离**：语义问答走混合检索（向量 + 全文），待办事项统计与筛选走结构化 SQL Tool，避免用向量检索硬查结构化列表导致的召回失真。
5. **多步自检 + HITL 保障纪要质量**：通过“生成 → Critic 自检 → 人工/Agent 局部修订 → 归档”的显式状态机，降低长文本幻觉风险，同时让 LangGraph 的状态持久化与循环编排能力真正落地。
6. **ASR 与存储接口抽象**：对外部 ASR 服务与文件存储进行 Provider 抽象，开发期可低成本接入云端 ASR API 与本地存储，后续可平滑切换本地模型或对象存储（MinIO / S3）。
7. **聚焦音视频时序主链路 + 轻量 Markdown 补充**：以音视频统一时序数据模型与时间戳溯源体验，以 Markdown 承担轻量文字补充与快速调试/评测输入，避免多套文档渲染与解析体系分散精力。

---

## 项目结构

采用前后端同仓（Monorepo）结构，按业务特性与技术职责分层组织：

```text
MEET/
├── docker-compose.yml              # 本地基础设施（PostgreSQL 17 + pgvector、Redis）
├── .env.example                    # 环境变量模板
├── README.md
├── docs/                           # 项目文档与问题记录
│   ├── MEET 大纲.md
│   └── issues/
├── frontend/                       # React + TypeScript + Vite+ 前端
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── tests/                      # Vitest 前端测试
│   └── src/
│       ├── main.tsx
│       ├── app/                    # 路由、全局 Provider 与三视图主布局
│       ├── components/
│       │   └── ui/                 # shadcn/ui（Base UI）基础组件
│       ├── features/               # 按一级视图划分业务模块
│       │   ├── auth/               # 轻量登录与演示账号切换
│       │   ├── meetings/           # 会议工作台（列表、信息编辑、资料管理、转写任务与虚拟列表逐字稿、纪要修订与溯源）
│       │   ├── assistant/          # 全局 AI 助手（范围选择、SSE 流式对话、工具与引用卡片）
│       │   └── observability/      # 运行观测看板（recharts 趋势图、日志列表、Trace 抽屉）
│       ├── lib/                    # ky HTTP 封装、SSE 流式解析封装、通用工具
│       ├── stores/                 # Zustand 客户端状态
│       └── types/                  # 共享类型与 Zod Schema
└── backend/                        # Python + FastAPI + LangGraph 后端
    ├── pyproject.toml              # uv 依赖管理
    ├── alembic.ini
    ├── alembic/                    # 数据库迁移脚本
    ├── evals/                      # RAG 与纪要质量评测脚本及测试集
    ├── tests/                      # pytest + httpx 后端测试
    └── app/
        ├── main.py                 # FastAPI 入口与 lifespan（初始化 Postgres Checkpointer）
        ├── core/                   # 配置、轻量 JWT 鉴权、异步数据库会话、日志
        ├── models/                 # SQLAlchemy ORM 表模型（会议/资料/转写/纪要/待办/切片/观测日志）
        ├── schemas/                # Pydantic DTO 与 Structured Outputs Schema
        ├── api/
        │   └── v1/                 # REST & SSE 接口路由（auth/meetings/materials/transcripts/minutes/chat/observability）
        ├── services/               # 业务编排服务（会议、资料、转写调度、归档、观测聚合）
        ├── agents/                 # 双核心 LangGraph 编排
        │   ├── minutes_graph/      # 纪要生成 + Critic 自检 + HITL 局部修订与归档图
        │   ├── chat_graph/         # Agentic RAG 意图改写 + 多工具调用对话图
        │   └── callbacks.py        # Token、TTFT、耗时与节点 Trace 统一埋点
        ├── rag/                    # Markdown 解析、时序与章节差异化切分、Embedding、混合检索
        ├── providers/              # 外部能力抽象（OpenAI 兼容 LLM、千问 ASR、本地/S3 文件存储）
        └── workers/                # 异步长任务（MVP 由 BackgroundTasks 调用，后续可平滑接 ARQ Worker）
```

---

## 开发阶段

### **阶段 0：项目骨架与环境打通（1~2 天）**

**目标**：跑通前后端联调与数据库，后续不再被环境问题打断。

- `docker-compose.yml` 一键启动 **PostgreSQL 17（`pgvector/pgvector:pg17` 镜像）**。
- 后端搭好 FastAPI + SQLAlchemy 2.0 async + Alembic，完成轻量 JWT 登录（内置 1~2 个演示账号）。
- 前端用 Vite+ + React + Tailwind + shadcn/ui 搭好 3 个一级导航的空壳：**会议工作台 / AI 助手 / 运行观测**。

---

### **阶段 1：MVP 核心闭环（1~2 周，先跑通不求完美）**

**目标**：走通 `创建会议 → 上传音视频/Markdown → 生成结构化纪要 → 归档入库 → 流式问答` 全链路。

**只做这些（坚决做减法）**：

- [x] **会议与资料管理**：会议增删改查；支持上传 **音视频** 与 **Markdown**。
- [x] **最简转写与解析**：直接用 **FastAPI `BackgroundTasks`** 调用 `ffmpeg` 抽音轨 + 云端 ASR API 与 Markdown 解析，状态写数据库，前端用 TanStack Query 轮询展示进度（**先不上 ARQ、不做说话人 AI 建议**）。
- [x] **最简版纪要生成**：LangGraph 先只写一个 `generate` 节点，用 **Structured Outputs** 输出固定 JSON（主题摘要、核心结论、分块纪要、待办事项）；前端支持基础编辑 + **一键归档**（简单切分后写入 `pgvector` 和待办表）。
- [x] **最简版 AI 对话**：基于 `pgvector` 基础向量检索，用 FastAPI SSE 实现流式回答（支持按会议筛选）。

> **MVP 验收标准**：上传一份 Markdown 会议记录或 2 分钟音视频，点一下能出结构化纪要，归档后去 AI 助手里提问，能流式答出会议内容。做到这里，项目就已经“活了”。

------

### **阶段 2：Agent 深度与核心亮点（1~2 周，简历拉开差距的关键）**

**目标**：把 MVP 的“普通流水线 + 基础 RAG”，升级成真正的 **Agent 工程项目**。

1. 纪要 Graph 升级（亮点 1）
   - [x] 加上 **可验证原文溯源**：  
结论与待办绑定真实 `segment_id` / `start_ms`（并经过 Critic 代码校验杜绝伪造引用），前端点击可高亮定位到具体逐字稿片段。  
   - [x] 加上 **「确定性硬规则 + LLM 语义」双层 Critic 自检闭环**  
在 LangGraph 中将 Critic 拆成两级：
     - **确定性代码校验（0 成本）**：校验时间戳 / `segment_id` 是否真实存在于数据库、待办字段完整性、JSON 结构合法性；
     - **LLM 语义审阅**：对照会议议程（`meeting.agenda`）检查是否漏掉关键议题、是否存在原文无依据的幻觉结论；
     - **有界定向重写**：不通过时把具体错误清单回传生成节点做定向修正，限制 `max_retries <= 2`，防止死循环和成本失控。  
   - [x] 加上 **HITL 人机协同 + 自然语言局部修订**  
基于 LangGraph `AsyncPostgresSaver` + `interrupt()` / `Command(resume=...)` 实现可恢复的挂起审阅态；自然语言指令触发后，Agent 只对受影响的 `section` 或 `action_items` 输出**局部变更（Diff / Patch）**，前端展示变更并由用户确认后再原子归档。

2. 对话升级为 Agentic RAG（亮点 2）  
**PostgreSQL 原生 Hybrid Search（向量 + 中文关键词 + RRF 融合 + 可选 Rerank）**
**多轮指代消解与条件式 Query 改写（Conditional Query Rewrite）**
**结构化与非结构化双轨路由（Router / 轻量 Tool Calling）**
**多粒度检索与上下文窗口扩展（Window Expansion）**
**小模型 / decision 模型：路由 / 重排序**

2. Eval 落地  
   - [ ] 步骤 1（Eval 基础设施 + 基线跑分）：补 llm.py 轻量 usage/耗时采集 → 建 backend/evals/（固定 Seed 数据 + RAG 评测集 + Graph 评测集 + 报告生成脚本）→ 跑完并锁定基线结果。
   - [ ] 步骤 2（开发 Agentic RAG）：按你列的方向落地 PG Hybrid Search + 条件改写 + 邻域扩展 + Decision/路由/门控 + Tool Calling + 前端 SSE 状态展示。
   - [ ] 步骤 3（优化 minutes_graph）：落地重试复用 patch_engine + Prefix Cache 前缀对齐 + 紧凑 JSON + httpx.AsyncClient 连接池复用。
   - [ ] 步骤 4（复测 & 产出对比报告）：用同一套 Eval 脚本跑优化后版本，自动生成 Baseline vs Optimized 对比表。

3. **逐字稿体验打磨**：补上 AI 建议说话人、人工修订说话人、以及 `@tanstack/react-virtual` 长列表虚拟滚动。

------

### **阶段 3：可观测性、评测与工程收尾（4~7 天，面试加分收口）**

**目标**：补齐 AI 工程化视角和可量化的数据，直接写进简历。

- [ ] **运行观测看板（亮点 3）**：在 LangGraph / LLM 调用外层统一记录 Token、总耗时、首字延迟（TTFT）、成功率、失败报错和节点 Trace；前端用 `recharts` 画出看板与单次 Trace 详情。
- [ ] **轻量 Eval 评测脚本（隐藏加分项）**：整理 15~20 道典型问题（单场细节、跨会议对比、查待办），写个脚本对比“纯向量检索（MVP）”与“混合检索 + Tool Calling（阶段 2）”的召回率/回答准确率，得出**可写进简历的量化提升数据**。
- [ ] 按需收尾
   - 如果你另一个全栈项目没用过队列，此时花半天把 `BackgroundTasks` 平滑迁到 **ARQ + Redis**；
   - 补关键接口的 `pytest` 测试，写好带架构图和演示 GIF 的 `README.md`。
