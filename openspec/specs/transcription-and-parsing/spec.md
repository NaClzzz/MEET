# transcription-and-parsing Specification

## Purpose

为会议工作台提供音视频异步转写（媒体抽轨、阿里云百炼 `fun-asr-flash-2026-06-15` 临时文件上传与说话人分离、任务状态流转与失败重试）、Markdown 原生按标题切分解析，以及统一原子片段 `material_segments` 的查询与人工校对保存能力。

## Requirements

### Requirement: 可插拔 ASR Provider 与百炼临时文件上传
系统 SHALL 抽象统一的 `ASRProvider` 接口，支持通过配置（`ASR_PROVIDER`、`DASHSCOPE_API_KEY`、`DASHSCOPE_ASR_MODEL`、`DASHSCOPE_BASE_URL`）切换真实阿里云百炼 `DashScopeASRProvider`（默认模型 `fun-asr`）与测试用 `MockASRProvider`。真实转写 MUST 将 `DASHSCOPE_BASE_URL` 归一化为源站域名并以直连方式（禁用环境代理）调用 `getPolicy` 上传本地单声道音频至临时 OSS 获取 `oss://` 地址，再携带 `X-DashScope-Async: enable` 与 `X-DashScope-OssResourceResolve: enable` 提交开启说话人分离的异步转写任务并解析句级时间戳与说话人标识；总时长优先取 `original_duration_in_milliseconds`，遇到无有效人声或空文本异常时 MUST 落库可读失败原因。

#### Scenario: 使用百炼临时文件上传提交并轮询转写成功
- **WHEN** 系统使用 `DashScopeASRProvider`（默认模型 `fun-asr`）转写一份本地音频文件
- **THEN** 系统先直连调用 `getPolicy` 并将音频表单直传临时 OSS 获取 `oss://` 地址，随后提交开启 `diarization_enabled=true` 的异步转写任务并轮询至成功，返回包含 `speaker`、`start_ms`、`end_ms` 与 `text` 的分段列表，并优先以结果 JSON 中的 `properties.original_duration_in_milliseconds` 作为 `duration_ms`（缺失时回退至 `usage.duration` 与末句 `end_ms`）

#### Scenario: 兼容带路径后缀的 DASHSCOPE_BASE_URL 配置
- **WHEN** `DASHSCOPE_BASE_URL` 配置为 `https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`
- **THEN** 系统自动提取源站 `https://{workspace}.cn-beijing.maas.aliyuncs.com` 拼接 `/api/v1/...` 接口路径并正常完成上传、提交与轮询

#### Scenario: 无有效人声或空异常信息时返回可读失败原因
- **WHEN** 百炼任务返回 `ASR_RESPONSE_HAVE_NO_WORDS` 或底层抛出 `str(exc)` 为空的异常
- **THEN** 系统将任务置为 `failed` 并分别记录“音频中未检测到有效人声”可读提示或异常类名，不再仅显示孤立的“转写失败”

#### Scenario: 使用 MockASRProvider 离线完成转写
- **WHEN** 配置 `ASR_PROVIDER=mock` 时对音视频发起转写
- **THEN** 系统无需请求外网即可返回带时间戳与说话人标识的确定性模拟逐字稿分段

### Requirement: 音视频单声道抽轨预处理
系统 SHALL 在提交音视频转写前使用跨平台非阻塞子进程方式调用 `ffmpeg` 将音视频抽取为 16kHz 单声道 MP3 音频文件，以适配百炼说话人分离的单声道约束与 Windows 事件循环兼容性并压缩临时上传体积；无论处理成功或失败，系统 MUST 在结束后清理临时生成的抽轨文件。

#### Scenario: 视频文件抽轨与临时文件清理
- **WHEN** 后台任务在 Windows 或 Linux 环境下处理一份视频或双声道音频资料
- **THEN** 系统无需调用 `ffprobe`，直接通过 `ffmpeg` 导出单声道 16kHz MP3 送入 ASR，任务结束或失败后删除该临时 MP3 文件

### Requirement: 音视频转写任务状态机与禁止完成后重转写
系统 SHALL 为每份音视频资料维护至多一条转写任务记录，状态流转为 `queued -> running -> completed / failed`；对已处于 `queued`、`running` 或 `completed` 状态的音视频资料再次发起转写时，系统 MUST 返回 `409 Conflict`（转写完成后禁止重新转写，避免覆盖人工校对结果）；仅 `failed` 状态允许触发重试，复用原任务记录并递增 `retry_count`。

#### Scenario: 发起音视频转写进入排队并异步完成
- **WHEN** 会议所有者为尚未转写的音视频资料发起转写
- **THEN** 系统立即创建状态为 `queued` 的任务记录并返回 `202`，随后在后台依次更新为 `running` 与 `completed`（进度 100%）并写入逐字稿片段

#### Scenario: 转写完成后再次发起转写被拒绝
- **WHEN** 会议所有者对转写任务已为 `completed` 状态的音视频资料再次请求发起转写
- **THEN** 系统拒绝创建或覆盖任务，返回 `409` 状态码

#### Scenario: 失败任务重试并递增重试次数
- **WHEN** 会议所有者对状态为 `failed` 的转写任务发起重试
- **THEN** 系统复用原任务记录将状态重置为 `queued`、`progress` 置为 `0`、`retry_count` 加 `1`，返回 `202` 并重新调度后台转写

#### Scenario: 非音视频资料发起转写被拒绝
- **WHEN** 会议所有者尝试对 Markdown 资料发起音视频转写接口
- **THEN** 系统拒绝请求并返回 `422` 状态码

#### Scenario: 服务重启后自动收敛遗留中断任务
- **WHEN** 后端服务启动执行 `lifespan` 初始化时存在状态为 `queued` 或 `running` 的历史任务
- **THEN** 系统将这些中断任务统一更新为 `failed` 并写入可重试提示信息

### Requirement: 统一原子片段模型与跨用户隔离
系统 SHALL 使用统一的 `material_segments` 表按序号（`seq`）保存音视频逐字稿片段（`source_type='transcript'`，含 `speaker`、`start_ms`、`end_ms`、`text`）与 Markdown 章节片段（`source_type='markdown'`，含 `heading`、`text`），并在资料或会议删除时级联清理；所有转写、解析与片段接口 MUST 校验当前用户为所属会议所有者，跨用户访问返回 `404`。

#### Scenario: 跨用户发起转写或读写片段返回 404
- **WHEN** 用户 A 请求用户 B 会议下的转写任务列表、发起转写/重试、或查询/保存片段
- **THEN** 系统返回 `404` 状态码

### Requirement: Markdown 原生按标题层级切分与字数上限兜底
系统 SHALL 使用原生 Markdown 解析器按标题层级（`#` 至 `######`）切分 Markdown 资料为原子片段并写入 `material_segments`（保留标题路径 `heading` 与正文 `text`；若全文无标题则按空行分段；空内容容错为 0 段），并在所有场景下（有标题超长章节、无标题超长段落、无空行纯文本、超长代码块与前置段落）对单条片段执行默认 `600` 字符上限的零重叠逐级兜底切分（空行段落 → 单换行 → 句末标点 → 次级标点/空白 → 硬字数上限），保证每条入库片段长度均不超过上限。

#### Scenario: 按标题层级切分 Markdown 文本
- **WHEN** 系统解析包含多级 `#` 标题的 Markdown 文件
- **THEN** 系统按章节顺序生成对应 `seq` 的 `markdown` 类型片段，每条片段记录所属标题 `heading` 与对应正文 `text`

#### Scenario: 超长章节或无空行纯文本按字数上限无重叠兜底切分
- **WHEN** 系统解析单章节超过 `600` 字符的 Markdown 文档，或不含任何标题与空行的超长纯文本
- **THEN** 系统在保留所属 `heading` 路径（无标题时为 `null`）的前提下，按空行、单换行、标点与硬字数逐级无重叠拆分为多条连续片段，且每条片段正文长度均不超过 `600` 字符

### Requirement: 逐字稿查询、人工校对保存与前端轮询联动
系统 SHALL 提供按资料查询片段列表与批量保存人工校对结果（`speaker` 与 `text`）的接口；前端会议工作台 Tab 3「转写任务」SHALL 在存在 `queued` 或 `running` 任务时每 2 秒自动轮询任务列表并在全部进入终态后停止，点击已完成任务进入逐字稿校对视图支持编辑说话人与文本并保存，且支持点击片段时间戳联动内嵌音视频播放器跳至对应秒数播放。

#### Scenario: 批量保存逐字稿人工校对修改
- **WHEN** 会议所有者在逐字稿校对视图修改若干片段的 `speaker` 或 `text` 并提交保存
- **THEN** 系统在校验片段属于该资料后更新数据库记录并返回最新片段列表

#### Scenario: 点击逐字稿时间戳联动播放器定位
- **WHEN** 用户在逐字稿校对视图点击某条片段的时间戳
- **THEN** 页面内嵌音视频播放器跳转至该片段的 `start_ms` 对应秒数并继续播放

### Requirement: 转写任务并发受理互斥、后台所有权校验与转写期编辑拦截
系统 SHALL 在发起转写、失败重试、终态写回与批量保存逐字稿片段的短事务内统一按 `Meeting → Material → TranscriptionTask` 顺序加行锁互斥以消除隐式外键死锁，并为每次调度生成唯一 `run_id`（重试时清空旧 `external_task_id` 与 `duration_ms`）；后台转写任务的启动切态、进度更新、终态替换片段与失败标记 MUST 校验 `(task_id, run_id)` 与合法状态；转写处于 `queued`/`running` 时提交片段编辑 MUST 返回 `409`。

#### Scenario: 首轮进行期间并发发起或重试转写严格互斥
- **WHEN** 两个并发请求同时为同一份未转写音视频发起转写，或同时重试同一条 `failed` 转写任务（且第二请求检查状态时首轮仍未终态）
- **THEN** 仅有一个请求受理成功并返回 `202`（重试时 `retry_count` 仅加 1 并清空旧 `external_task_id` 与 `duration_ms`），另一个请求稳定返回 `409`，不触发唯一约束 `500`

#### Scenario: 迟到的旧转写任务与删除会议交错均无死锁且不覆盖新结果
- **WHEN** 持有旧 `run_id` 的转写协程在新一轮重试已启动、任务已恢复失败或会议被并发删除时才返回进度、片段结果或异常
- **THEN** 并发删除与转写创建/终态写回经统一 `Meeting` 先锁协议无死锁；旧协程因 `run_id` 或状态不匹配放弃写入，不影响当前任务与已有逐字稿片段

#### Scenario: 转写进行中拒绝并发编辑逐字稿片段
- **WHEN** 音视频资料的转写任务正处于 `queued` 或 `running` 状态时收到片段批量修改请求
- **THEN** 系统拒绝写入并返回 `409` 冲突错误
