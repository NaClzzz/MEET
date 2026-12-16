# Spec Delta

## ADDED Requirements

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
