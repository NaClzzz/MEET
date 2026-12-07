# minutes-generation Specification

## Purpose

为会议工作台提供单场会议 1:1 结构化纪要的异步生成与覆盖重生成、草稿审阅与条目级人工编辑、同步一键归档（分离写入结构化待办表与 `pgvector` 语义知识库）、解除归档与删除，以及前端「先总览速读、后分块详述」的文档化交互体验。

## Requirements

### Requirement: 可插拔 OpenAI 兼容 LLM 与 Embedding 能力配置
系统 SHALL 抽象可插拔的 LLM 与 Embedding 能力，支持通过配置在 OpenAI 兼容接口（默认对接百炼 `deepseek-v4.1-flash-1017` 并默认开启思考模式，以及 `qwen3.7-text-embedding-flash` `1024` 维向量模型）与离线 `mock` 模式间切换；独立 `LLM_*` 与 `EMBEDDING_*` 凭证和端点留空时 MUST 自动回退至已配置的百炼基础凭证与兼容端点，且默认直连不依赖系统代理。

#### Scenario: 使用离线 mock 模式生成与向量化
- **WHEN** 配置为 `mock` LLM 与 `mock` Embedding 模式并执行纪要生成与归档
- **THEN** 系统无需访问外网即可返回符合目标结构化契约的确定性纪要内容与 `1024` 维浮点向量

#### Scenario: 留空独立模型端点与密钥时自动回退百炼配置
- **WHEN** 仅配置 `DASHSCOPE_API_KEY` 与 `DASHSCOPE_BASE_URL` 而未单独设置 `LLM_API_KEY`、`LLM_BASE_URL`、`EMBEDDING_API_KEY` 或 `EMBEDDING_BASE_URL`
- **THEN** 系统自动复用百炼密钥与 `/compatible-mode/v1` 兼容端点完成结构化生成与批量向量化请求

### Requirement: 单场会议 1:1 纪要异步生成与覆盖重生成
系统 SHALL 为每场会议维护至多一份纪要记录（1:1 关系），状态流转为 `generating -> draft / failed` 及 `draft <-> archived`；发起初次生成或覆盖重新生成时，系统 MUST 校验目标资料均属于当前会议且已就绪（已完成转写的音视频或含片段的 Markdown），受理后立即返回 `202` 并在后台异步执行；对已处于 `generating` 状态的会议重复发起生成 MUST 返回 `409`；对已归档纪要发起重新生成时，受理事务 MUST 立即清空该会议原有结构化待办与向量切片以严格保持 `archived` 状态与归档数据一一对应；服务重启时 MUST 将遗留的 `generating` 记录收敛为 `failed` 并写入可读错误原因。

#### Scenario: 初次异步生成结构化纪要成功
- **WHEN** 会议所有者为包含已就绪资料的会议发起纪要生成（可选指定资料 ID 子集，未指定时默认使用全部已就绪资料）
- **THEN** 系统立即创建状态为 `generating` 的纪要记录并返回 `202`，后台执行完成后写入包含 `overview`（`summary` 与 `key_decisions`）、`sections`（`id`、`title`、`overview`、`detail`）与 `action_items`（`id`、`title`、`assignee`、`due_date`）的结构化内容并将状态置为 `draft`

#### Scenario: 覆盖重新生成已归档纪要保持强一致不变量
- **WHEN** 会议所有者对处于 `archived` 状态的纪要再次发起重新生成
- **THEN** 系统在受理短事务内立即清空该会议的 `action_items` 与 `knowledge_chunks`、清除 `archived_at` 并将状态置为 `generating` 后返回 `202`，待新纪要生成成功后覆盖写入并进入 `draft`

#### Scenario: 所选资料未就绪或并发重复生成被拒绝
- **WHEN** 会议所有者选择尚未完成转写的音视频资料或无可用资料发起生成，或在纪要处于 `generating` 状态时再次发起生成
- **THEN** 无可用或未就绪资料请求返回 `422`，并发重复生成请求返回 `409`

#### Scenario: 服务重启后自动收敛中断的纪要生成任务
- **WHEN** 后端服务启动初始化时存在状态为 `generating` 的历史纪要记录
- **THEN** 系统将其状态统一更新为 `failed` 并写入可重试提示信息

### Requirement: 纪要草稿审阅、条目级编辑与只读锁定
系统 SHALL 允许会议所有者在 `draft` 状态下更新纪要内容并校验字段合法性：`overview.summary` 必填，允许 `key_decisions`、`sections`、`action_items` 整体为空数组，保存时自动剔除空白结论行，保留的每条分块 MUST 包含非空 `title` 与 `detail`（`overview` 允许留空），保留的每条待办 MUST 包含非空 `title`，缺失 `id` 的分块或待办由服务端补齐稳定标识；对 `archived` 或 `generating` 状态的纪要直接提交编辑 MUST 返回 `409`。

#### Scenario: 草稿态保存编辑并过滤空白结论行
- **WHEN** 会议所有者在 `draft` 状态下修改摘要、核心结论（含清空某行）、分块内容并增删待办事项后提交保存
- **THEN** 系统自动剔除空白核心结论行、保留合法待办与分块并补齐缺失条目 `id`，更新数据库并返回最新纪要详情

#### Scenario: 已归档纪要直接编辑被拒绝
- **WHEN** 会议所有者对状态为 `archived` 的纪要直接提交内容更新请求
- **THEN** 系统拒绝修改并返回 `409` 状态码

#### Scenario: 编辑内容不满足必填校验被拒绝
- **WHEN** 会议所有者提交空的 `overview.summary`、缺少 `title` 或 `detail` 的分块，或缺少 `title` 的待办
- **THEN** 系统拒绝保存并返回 `422` 校验错误

### Requirement: 同步一键归档、结构化待办与向量知识库分离入库
系统 SHALL 提供同步归档接口将 `draft` 状态纪要入库：归档时 MUST 仅将待办事项写入结构化待办表（默认状态 `pending`），绝不将待办写入向量库；同时仅将「纪要总览块」「分块纪要详情块」与本次纪要所选 `source_material_ids` 对应的原始资料切片（逐字稿按约 500 字窗口重叠聚合、Markdown 按标题章节切分，若期间有资料被删除则自动跳过）在数据库事务外完成分批 `1024` 维向量化，随后在单个短事务内原子替换该会议的待办与向量切片并将纪要状态置为 `archived`。

#### Scenario: 一键归档分离落库待办与语义向量切片
- **WHEN** 会议所有者对 `draft` 状态纪要发起归档请求
- **THEN** 系统先在事务外分批计算纪要总览块、各分块详情块及所选原始资料聚合块的 `1024` 维向量，再于单事务内原子写入 `action_items` 与 `knowledge_chunks`（不包含任何待办切片）并将状态更新为 `archived` 后返回 `200`

#### Scenario: 归档时部分关联资料已删除仍可平滑归档
- **WHEN** 草稿纪要所记录的 `source_material_ids` 中某份资料在归档前已被删除
- **THEN** 系统自动跳过已删除资料并正常归档纪要正文与其余有效资料切片，不因单份资料缺失报错失败

#### Scenario: 非草稿状态发起归档被拒绝
- **WHEN** 会议所有者对 `generating`、`failed` 或已 `archived` 状态的纪要发起归档请求
- **THEN** 系统拒绝请求并返回 `409` 状态码

### Requirement: 解除归档、纪要删除、资料删除保留与跨用户隔离
系统 SHALL 允许会议所有者对 `archived` 纪要执行解除归档（事务内清空该会议的 `action_items` 与 `knowledge_chunks` 并退回 `draft`）或删除非生成中的纪要（级联清空关联待办与向量切片）；当用户删除某份原始资料时，已归档到 `knowledge_chunks` 的切片 MUST 保留且仅将其 `material_id` 置空（删除整场会议时仍级联清理全部纪要、待办与切片）；所有纪要读写与操作接口 MUST 校验当前用户为所属会议所有者，跨用户访问返回 `404`。

#### Scenario: 解除归档退回草稿并清空索引与待办
- **WHEN** 会议所有者对 `archived` 状态纪要发起解除归档请求
- **THEN** 系统在同一事务内删除该会议的 `action_items` 与 `knowledge_chunks`、清空 `archived_at` 并将纪要状态更新为 `draft`

#### Scenario: 删除原始资料后保留已归档知识库切片
- **WHEN** 会议所有者删除了一份曾参与纪要归档的原始资料
- **THEN** 该会议已归档的 `knowledge_chunks` 记录依然保留供检索使用，仅对应切片的 `material_id` 置为 `NULL`

#### Scenario: 跨用户访问或操作他人会议纪要返回 404
- **WHEN** 用户 A 请求查询、生成、编辑、归档、解除归档或删除用户 B 会议下的纪要
- **THEN** 系统返回 `404` 状态码而不泄露目标数据

### Requirement: 会议工作台 Tab 4 总览速读与分块详述交互
前端会议工作台 Tab 4「会议纪要」SHALL 按纪要状态呈现空态选材生成、生成中每 2 秒自动轮询的骨架屏、失败重试卡片、以及「先总览速读、后分块详述」的文档化视图；阅读态下纪要总览与分块详情采用无 Card 的类 Markdown 干净排版，分块纪要概述采用每行两列 Card 网格并支持点击平滑定位到下方对应详情，待办事项采用轻量表格；`draft` 状态默认展示阅读态，点击「编辑」后进入编辑态，除待办事项支持新增与删除行外，其余区块仅支持条目内编辑，提供「保存草稿」与「保存并归档」操作；`archived` 状态锁定只读并提供「解除归档」「重新生成」「删除」操作。

#### Scenario: 空态选材生成并自动轮询至草稿阅读态
- **WHEN** 用户在无纪要的会议 Tab 4 勾选已就绪资料并点击「生成纪要」
- **THEN** 界面切入生成中骨架屏并每 2 秒轮询状态，后端进入 `draft` 后自动停止轮询并展示总览、两列分块概述 Card、待办表格与类 Markdown 分块详情

#### Scenario: 点击分块概述卡片定位详情与草稿编辑保存归档
- **WHEN** 用户在阅读态点击某张分块概述卡片，或在 `draft` 状态点击「编辑」修改摘要与分块文本并增删待办后点击「保存并归档」
- **THEN** 点击概述卡片平滑滚动定位至对应分块详情；编辑态校验通过后先保存最新内容再执行归档，成功后切换为已归档只读态
