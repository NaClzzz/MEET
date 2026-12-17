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
系统 SHALL 为每场会议维护至多一份纪要记录（1:1 关系），状态流转为 `generating -> draft / failed` 及 `draft <-> archived`；发起初次生成或覆盖重新生成时，系统 MUST 校验目标资料均属于当前会议且已就绪（已完成转写的音视频或含片段的 Markdown），受理后重置 `generation_stage` 与 `quality_report`、立即返回 `202` 并在后台异步执行双层自检闭环；对已处于 `generating` 状态的会议重复发起生成 MUST 返回 `409`；对已归档纪要发起重新生成时，受理事务 MUST 立即清空该会议原有结构化待办与向量切片以严格保持 `archived` 状态与归档数据一一对应；服务重启时 MUST 将遗留的 `generating` 记录收敛为 `failed`、`generation_stage` 置为 `FAILED` 并写入可读错误原因。

#### Scenario: 初次异步生成结构化纪要成功
- **WHEN** 会议所有者为包含已就绪资料的会议发起纪要生成（可选指定资料 ID 子集，未指定时默认使用全部已就绪资料）
- **THEN** 系统立即创建状态为 `generating`、`generation_stage = "PREPARING_INPUT"` 的纪要记录并返回 `202`，后台执行双层自检闭环完成后写入包含 `overview`（`summary` 与带 `id`、`text`、`citations` 的 `key_decisions`）、`sections`（`id`、`title`、`overview`、`detail`、`citations`）、`action_items`（`id`、`title`、`assignee`、`due_date`、`citations`）与 `quality_report` 的内容并将状态置为 `draft`

#### Scenario: 覆盖重新生成已归档纪要保持强一致不变量
- **WHEN** 会议所有者对处于 `archived` 状态的纪要再次发起重新生成
- **THEN** 系统在受理短事务内立即清空该会议的 `action_items` 与 `knowledge_chunks`、清除 `archived_at` 与旧 `quality_report`、重置 `generation_stage = "PREPARING_INPUT"` 并将状态置为 `generating` 后返回 `202`，待新纪要生成成功后覆盖写入并进入 `draft`

#### Scenario: 所选资料未就绪或并发重复生成被拒绝
- **WHEN** 会议所有者选择尚未完成转写的音视频资料或无可用资料发起生成，或在纪要处于 `generating` 状态时再次发起生成
- **THEN** 无可用或未就绪资料请求返回 `422`，并发重复生成请求返回 `409`

#### Scenario: 服务重启后自动收敛中断的纪要生成任务
- **WHEN** 后端服务启动初始化时存在状态为 `generating` 的历史纪要记录
- **THEN** 系统将其状态统一更新为 `failed`、`generation_stage` 更新为 `FAILED` 并写入可重试提示信息

### Requirement: 纪要草稿审阅、条目级编辑与只读锁定
系统 SHALL 允许会议所有者在 `draft` 状态下更新纪要内容并校验字段合法性：`overview.summary` 必填，允许 `key_decisions`、`sections`、`action_items` 整体为空数组，保存时自动剔除空白结论行，保留的每条分块 MUST 包含非空 `title` 与 `detail`（`overview` 允许留空），保留的每条待办 MUST 包含非空 `title`，缺失 `id` 的结论、分块或待办由服务端补齐稳定标识；编辑保存时系统 MUST 保留条目下经用户留存的合法引用并允许移除引用，且服务端 MUST 校验提交的引用 `segment_id` 仅保留合法快照或已存在于本会议的片段、过滤伪造引用；对 `archived` 或 `generating` 状态的纪要直接提交编辑 MUST 返回 `409`。

#### Scenario: 草稿态保存编辑并过滤空白结论行
- **WHEN** 会议所有者在 `draft` 状态下修改摘要、核心结论（含清空某行）、分块内容并增删待办事项、删除某条不再匹配的引用后提交保存
- **THEN** 系统自动剔除空白核心结论行、保留合法待办与分块并补齐缺失条目 `id`、持久化留存的合法引用并过滤伪造引用，更新数据库并返回最新纪要详情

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
前端会议工作台 Tab 4「会议纪要」SHALL 按纪要状态呈现空态选材生成、生成中每 2 秒自动轮询并展示当前 `generation_stage` 的骨架屏、失败重试卡片、以及「先总览速读、后分块详述」的文档化视图；阅读态下纪要总览与分块详情采用无 Card 的类 Markdown 干净排版，分块纪要概述采用每行两列 Card 网格并支持点击平滑定位到下方对应详情，待办事项采用轻量表格；`draft` 状态默认展示阅读态，点击「编辑」后进入编辑态，除待办事项支持新增与删除行及条目支持移除引用外，其余区块仅支持条目内编辑，提供「保存草稿」与「保存并归档」操作；`archived` 状态锁定只读并提供「解除归档」「重新生成」「删除」操作。

#### Scenario: 空态选材生成并自动轮询至草稿阅读态
- **WHEN** 用户在无纪要的会议 Tab 4 勾选已就绪资料并点击「生成纪要」
- **THEN** 界面切入生成中骨架屏并每 2 秒轮询状态、实时展示当前生成阶段，后端进入 `draft` 后自动停止轮询并在双栏布局中展示总览、两列分块概述 Card、待办表格、类 Markdown 分块详情及引用角标

#### Scenario: 点击分块概述卡片定位详情与草稿编辑保存归档
- **WHEN** 用户在阅读态点击某张分块概述卡片，或在 `draft` 状态点击「编辑」修改摘要与分块文本、移除某条引用并增删待办后点击「保存并归档」
- **THEN** 点击概述卡片平滑滚动定位至对应分块详情；编辑态校验通过后先保存最新内容与留存引用再执行归档，成功后切换为已归档只读态

### Requirement: 可验证原文溯源绑定与真值元数据回填
系统 SHALL 在纪要生成时为每条关键结论（`key_decisions`）、分块纪要（`sections`）与待办事项（`action_items`）绑定 1~3 个来自本次选中资料的真实 `segment_id`；后端 MUST 从数据库原子片段真值回填引用的 `material_id`、`filename`、`source_type`、`speaker`、`start_ms`、`end_ms`、`heading` 与摘要 `quote`，严禁信任模型直接输出的元数据；读取历史旧数据时 MUST 向后兼容无引用及纯字符串形态的关键结论；当原始资料事后被删除时，纪要内已回填的引用快照 MUST 得以保留。

#### Scenario: 生成纪要并按数据库真值回填三类条目引用
- **WHEN** 系统基于包含真实片段 ID 的音视频逐字稿或 Markdown 资料完成纪要生成
- **THEN** 返回的每条关键结论包含 `id`、`text` 与 `citations`，每条分块与待办包含 `citations`，每条引用的时间、说话人、文件名与章节标题均与对应原始片段一致且单条引用数量不超过 3 条

#### Scenario: 兼容读取历史旧版纪要记录
- **WHEN** 数据库中存在旧版 `key_decisions` 为字符串数组或条目缺失 `citations` 字段的纪要记录并发起查询或归档
- **THEN** 系统自动将其规范化为带稳定 `id` 与空 `citations` 数组的结构化条目，正常返回详情与归档切片而不报错

#### Scenario: 原始资料删除后保留纪要引用快照
- **WHEN** 某份参与纪要生成的原始资料在纪要生成后被用户删除
- **THEN** 纪要中的引用条目仍保留历史回填的 `filename`、`start_ms`、`speaker`、`heading` 与 `quote` 快照信息，查询纪要接口不报错

### Requirement: 双层 Critic 自检、逻辑自洽修正与有界定向重写
系统 SHALL 在纪要生成闭环中串联「确定性硬校验」与「基于会议资料的 LLM 语义审阅」双层自检：确定性校验以零模型成本检查底线结构、引用 `segment_id` 真实性与资料归属、结论与待办引用覆盖以及必填字段；确定性校验通过后才进入默认关闭思考模式的语义审阅，仅以本次会议原始资料为准（不校验会议议程）检查重要内容遗漏、无依据幻觉与引用语义对齐；代码层 MUST 对语义审阅输出执行逻辑自洽修正（存在 `error` 时强制判定未通过，无 `error` 时不触发盲目重写）；任一层未通过且未达共享上限 `max_retries = 2` 时，基于上一轮草稿与结构化错误清单执行最小改动定向重写。

#### Scenario: 确定性硬校验拦截伪造引用并触发定向重写修复
- **WHEN** 初次生成结果包含不存在于本次选中资料中的 `segment_id`
- **THEN** 确定性硬校验跳过语义审阅并直接携带具体非法 ID 错误清单触发定向重写，重写修正为合法片段 ID 并通过语义审阅后以 `COMPLETED_AFTER_RETRY` 落库 `draft`

#### Scenario: 语义审阅输出自相矛盾时强制执行逻辑自洽修正
- **WHEN** 语义审阅返回 `passed = true` 但其 `issues` 列表中包含 `severity = "error"` 的问题项
- **THEN** 代码层强制将本次审阅结果修正为未通过、记录 `self_consistency_corrected = true`，并在未达重试上限时触发定向重写

#### Scenario: 语义审阅仅依据原始资料而不对未讨论议程报错
- **WHEN** 会议元信息填写了议程项但本次选中的原始资料未讨论该议程，且纪要准确完整覆盖了原始资料内容
- **THEN** 语义审阅不因议程差异触发重写，纪要直接通过自检

### Requirement: 防劣化择优、重试耗尽兜底与阶段可观测报告
系统 SHALL 在单次纪要生成内存中维护单槽 `best_candidate` 并在每轮校验后按惩罚分择优更新以防止重写劣化；当共享重写次数耗尽仍未通过时，若存在合法候选则选取最优候选并在落库前硬清洗任何残留非法 `segment_id`、正常落库 `draft` 且将结果记为 `COMPLETED_WITH_WARNINGS`（不阻塞后续人工归档），若连底线结构也不满足或模型调用异常则置 `failed`；系统 MUST 在生成过程中更新 `generation_stage` 供轮询展示，并在完成后持久化结构化 `quality_report`（含 `outcome`、`critic_rounds`、`retry_count`、`critic_passed`、`deterministic_passed`、`semantic_passed`、`exhausted`、`selected_attempt`、`sanitized_invalid_citations`、`self_consistency_corrected`、`stage_timings_ms` 与 `issues`）。

#### Scenario: 重写劣化并耗尽重试上限时回退采纳最优候选并硬清洗落库
- **WHEN** 第 0 轮草稿通过确定性校验仅存在 1 项语义错误，后续 2 轮重写均出现伪造引用导致惩罚分更高并触及重试上限
- **THEN** 系统在最终阶段回退采纳第 0 轮最优候选、硬清洗确保零非法引用，落库为 `draft` 且 `quality_report` 记录 `outcome = "COMPLETED_WITH_WARNINGS"`、`exhausted = true`、`selected_attempt = 0`、`critic_passed = false`，用户仍可审阅并归档

#### Scenario: 最终候选违反结构底线或模型调用失败时置为失败态
- **WHEN** 模型调用超时、返回非法 JSON 或重试耗尽后仍无满足非空摘要底线的候选
- **THEN** 系统将纪要状态置为 `failed`、将 `generation_stage` 置为 `FAILED` 并写入可读错误原因

#### Scenario: 生成过程中实时暴露阶段状态供轮询读取
- **WHEN** 纪要处于 `generating` 状态并依次经过准备输入、生成草稿、确定性校验、语义审阅、定向重写与落库阶段
- **THEN** 查询纪要详情接口实时返回当前 `generation_stage` 枚举值，完成后返回最终阶段与完整 `quality_report`

### Requirement: 会议工作台 Tab 4 右侧原文溯源面板与自检状态展示
前端会议工作台 Tab 4 在 `draft` 与 `archived` 状态下 SHALL 采用左文档右溯源双栏独立滚动布局（右侧上方在 `draft` 非编辑态承载 Agent 自然语言局部修订面板，`archived` 与编辑态不展示冗余占位文案，下方展示原文溯源面板）；关键结论、待办与分块标题旁展示可点击的原文引用角标，点击后右侧立即切换并高亮目标片段（音视频带顶部紧凑播放器自动定位至 `start_ms`，Markdown 定位对应章节，原资料已删除时展示引用快照提示）；工具栏展示自检状态徽章并可展开查看待复核问题列表；编辑态下右侧面板保持可用，条目保留既有引用并仅支持点击移除按钮删除引用。

#### Scenario: 点击引用角标在右侧原文面板高亮定位与联动播放
- **WHEN** 用户在纪要阅读态或待确认 Diff 视图点击某条关键结论、待办事项或分块标题旁的原文引用角标
- **THEN** 无需切换 Tab，右侧原文溯源面板立即加载并定位高亮目标片段；音视频引用自动将顶部紧凑播放器定位到对应 `start_ms`，Markdown 引用滚动高亮对应章节片段；若原资料已被删除则展示引用快照并提示原资料已删除

#### Scenario: 工具栏查看自检状态徽章与待复核问题列表
- **WHEN** 纪要生成完成后带有 `quality_report` 并进入草稿阅读态
- **THEN** 工具栏展示对应的自检状态徽章，点击徽章可展开查看自检轮次、结果摘要与未消除的问题清单

### Requirement: 纪要全写路径并发互斥、后台任务所有权与待办同步一致性
系统 SHALL 在所有纪要写操作（首次生成、覆盖重生成、草稿编辑、局部修订发起/应用/放弃、归档提交、解除归档、删除）与跨会议待办增删写操作的短事务内统一先按所属 `Meeting` 加行锁互斥，且严禁在外部模型调用或向量化期间持有数据库锁；系统 MUST 为每轮纪要生成分配唯一 `generation_id`、为每轮局部修订分配唯一 `revision_id` 并在数据库层限制同一纪要至多存在一条 `running`/`awaiting_confirmation` 活跃修订，在后台任务启动加载前、阶段回调、完成落库与失败落库时均校验所有权令牌与状态；存在活跃修订期间 MUST 拒绝并发发起新修订、人工编辑与一键归档（返回 `409`），`running` 期间同时拒绝覆盖重新生成与删除（返回 `409`），`awaiting_confirmation` 期间发起覆盖重新生成时 MUST 将旧待确认修订标记为 `superseded`。

#### Scenario: 首轮进行期间并发发起纪要生成严格互斥
- **WHEN** 同一场尚无纪要或处于 `draft` 状态的会议收到两个并发生成请求，且第二个请求检查状态时第一轮任务仍处于 `generating`
- **THEN** 仅有一个请求受理并返回 `202`，另一个请求因行锁排队后检测到 `generating` 状态稳定返回 `409`，不触发数据库唯一约束 `500` 或启动双份后台任务

#### Scenario: 迟到的旧纪要生成任务提前退出且无法覆盖新结果
- **WHEN** 后台任务 A 携带旧 `generation_id` 在新任务 B 已启动或纪要已进入 `draft`/`archived` 时才开始执行、回调阶段、完成生成或抛出异常
- **THEN** 尚未启动的旧任务 A 在调用大模型前直接退出；已执行的旧任务 A 其阶段更新、成功写回与失败标记均因令牌或状态不匹配而被丢弃，不影响当前纪要与归档数据

#### Scenario: 活跃局部修订期间并发写操作互斥与重生成覆盖清理
- **WHEN** 会议纪要存在 `running` 或 `awaiting_confirmation` 的活跃局部修订时，客户端尝试再次发起修订、保存人工编辑或发起归档，或发起覆盖重新生成
- **THEN** 并发修订、人工编辑与归档均稳定返回 `409` 拒绝写入；`running` 期间覆盖重新生成与删除亦返回 `409`；`awaiting_confirmation` 期间覆盖重新生成将旧待确认修订标记为 `superseded` 并阻止其继续被应用

#### Scenario: 待办总览并发增删与解除归档不发生 JSONB 丢失更新或孤立待办
- **WHEN** 对同一已归档会议并发执行多条待办新增/删除，或与解除归档/重新生成并发执行
- **THEN** 同一会议下的并发写操作经 `Meeting` 行锁串行化，`action_items` 表与 `minutes.action_items_draft` 同步一致且不发生 JSONB 丢失更新；若会议已退回 `draft`/`generating`，新增待办返回 `409` 且不残留孤立记录

### Requirement: 归档三阶段输入快照复核与已删资料平滑跳过
系统 SHALL 在同步归档阶段一记录输入快照基线（会议标题、纪要标识与 `updated_at`、参与归档的资料标识及片段指纹）后立即释放读事务执行外部向量化，并在阶段三锁定 `Meeting → MeetingMinutes` 复核快照：期间若参与资料被删除，系统 MUST 成对过滤对应切片与向量并平滑完成归档；若纪要、会议标题或现存资料片段发生变化，系统 MUST 返回 `409` 拒绝写入脏归档。

#### Scenario: 向量化期间删除参与资料时成对过滤并平滑归档
- **WHEN** 归档请求正在锁外执行 Embedding 期间，另一请求删除了某份参与归档的原始资料
- **THEN** 归档在阶段三行锁复核时自动成对剔除该已删资料对应的切片与向量，正常将其余纪要块与有效资料切片写入知识库并置为 `archived`，不触发外键 `500`

#### Scenario: 向量化期间草稿、会议标题或逐字稿变更时拒绝脏归档
- **WHEN** 归档向量化期间另一请求保存了修改后的纪要草稿、更新了会议标题或保存了校对后的逐字稿片段
- **THEN** 归档最终提交因快照复核不通过而回滚并返回 `409`，不产生正文与待办/向量切片脱节的脏归档

### Requirement: 纪要自然语言局部修订异步受理与 LangGraph HITL 挂起恢复
系统 SHALL 为 `draft` 状态的会议纪要提供独立的单轮原子局部修订工作流：发起修订时以 `202` 异步受理并分配唯一 `revision_id` 与 `thread_id`，在后台执行挂载 `AsyncPostgresSaver`（测试可注入 `InMemorySaver`）的修订 LangGraph，生成局部变更预览后通过 `interrupt()` 挂起进入 `awaiting_confirmation` 等待人工确认，期间不修改原草稿；用户可通过 `accept` 或 `reject` 接口经 `Command(resume=...)` 整批应用或放弃提案，且服务冷启动时仅将 `running` 修订收敛为 `failed`、`awaiting_confirmation` 提案 MUST 跨重启保持可恢复。

#### Scenario: 异步发起局部修订并挂起等待人工确认
- **WHEN** 会议所有者在 `draft` 状态提交非空自然语言修订指令
- **THEN** 系统在短事务内校验状态与并发互斥、创建 `running` 修订记录并立即返回 `202`，后台执行局部修订图完成后在 `interrupt()` 处挂起、持久化预览快照并将修订状态更新为 `awaiting_confirmation`，原草稿正文与 `updated_at` 保持不变

#### Scenario: 整批确认应用与放弃局部修订提案
- **WHEN** 会议所有者对 `awaiting_confirmation` 状态的修订提案分别调用 `accept` 或 `reject` 接口
- **THEN** 调用 `accept` 时系统通过 `Command(resume=...)` 恢复图执行、在行锁内复核草稿基线未变更后原子写入修订后的摘要/结论/分块/待办并将修订置为 `applied`；调用 `reject` 时恢复图放弃提案并将修订置为 `rejected`，原草稿保持不变

#### Scenario: 服务重启后收敛运行中修订并保留挂起待确认提案
- **WHEN** 后端服务冷启动时数据库中同时存在 `running` 与 `awaiting_confirmation` 的历史修订记录
- **THEN** 系统将 `running` 记录收敛为 `failed` 并写入可读错误提示，同时完整保留 `awaiting_confirmation` 记录及其 Postgres Checkpointer 状态，重启后用户仍可正常执行 `accept` 或 `reject`

### Requirement: 按稳定 ID 寻址的局部 Patch 与确定性引用硬校验
系统 SHALL 在局部修订中要求模型输出按稳定条目 ID 寻址的结构化局部 Patch（支持更新 `overview.summary` 及对 `key_decisions`、`sections`、`action_items` 执行 `add`/`update`/`delete`），并仅执行零模型成本的确定性硬校验（非空有效变更、目标 ID 存在且无重复冲突、必填字段与待办元信息 64 字符上限、引用 `segment_id` 真值校验与 `update` 沿用既有快照、合并后结构底线），未通过时最多定向重试 2 轮；重试耗尽时仅对残留非法引用择优硬清洗并附提示挂起，否则置失败并保留原草稿无损。

#### Scenario: 确定性硬校验拦截非法目标 ID 或伪造引用并定向重试修复
- **WHEN** 首轮局部 Patch 包含不存在的 `target_id` 或不属于本次资料的 `segment_id`
- **THEN** 确定性校验跳过挂起并携带结构化错误清单触发定向重试，重试修正合法后按数据库真值回填新增或更新条目的引用快照并进入 `awaiting_confirmation`

#### Scenario: 更新既有条目时沿用原引用快照并支持增删改合并
- **WHEN** 模型输出包含 `summary_update`、保留原引用（`citation_segment_ids = null`）的 `update` 操作、带合法片段 ID 的 `add` 操作与指向现存条目的 `delete` 操作
- **THEN** 合并引擎准确应用全部增删改操作，为新增条目分配新稳定 ID 并真值回填引用，为 `update` 条目完整保留原引用快照（含已删资料的历史快照）

#### Scenario: 重试耗尽后按底线决定硬清洗挂起或无损失败
- **WHEN** 局部修订耗尽 2 轮重试后，最优候选仅残留非法引用或仍不满足目标 ID / 非空结构底线
- **THEN** 仅残留非法引用的合法候选经硬清洗并写入非阻断提示后正常挂起供人工审阅；不满足底线的修订标记为 `failed` 且原草稿保持无损

### Requirement: 会议工作台 Tab 4 右栏 Agent 局部修订面板与左栏原地 Diff 交互
前端会议工作台 Tab 4 SHALL 在 `draft` 非编辑态的右侧预留槽位渲染 Agent 局部修订面板（输入指令、轮询展示运行阶段进度、展示变更摘要与非阻断提示、提供整批「应用变更」与「放弃」并在放弃或失败后保留原指令便于调整重发）；当存在 `awaiting_confirmation` 预览提案时，左侧文档区 MUST 原地渲染当前草稿与预览提案的增/改/删 Diff 对比，保持分块概述卡片平滑跳转且新旧原文引用角标均可点击联动右侧原文溯源面板。

#### Scenario: 发起局部修订轮询至左栏原地 Diff 预览并联动原文溯源
- **WHEN** 用户在 Tab 4 右侧局部修订面板输入指令并提交
- **THEN** 界面以每 2 秒轮询更新修订阶段进度，进入 `awaiting_confirmation` 后右侧展示本轮变更摘要与「应用变更 / 放弃」按钮，左侧原地高亮展示摘要、关键结论、分块概述卡片、待办表格与分块详情的增/改/删对比，且点击新旧引用角标均可立即定位右侧原文片段

#### Scenario: 放弃修订后还原阅读态并保留原指令便于微调重发
- **WHEN** 用户在待确认 Diff 预览态点击「放弃」按钮
- **THEN** 系统结束当前挂起提案，左侧立即还原为原草稿阅读态，右侧输入框保留刚才提交的修订指令供用户微调重发
