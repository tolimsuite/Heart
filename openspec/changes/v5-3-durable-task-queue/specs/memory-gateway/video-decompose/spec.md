# video-decompose 能力域规格增量（V5-3 持久化任务队列）

> 现有行为真相源：`openspec/specs/memory-gateway/video-decompose/spec.md`。本增量仅扩展 durable 执行模式的持久化、重试、取消语义。

## ADDED Requirements

### Requirement: durable 模式下视频拆解任务、递归子任务与取消/重试必须跨 Worker 正确

durable 模式下 `POST /api/v1/decompose-tasks` MUST 先把 `video_decompose` job 持久入队并返回 `status=queued`（execution_mode=durable）；Worker MUST 在无原进程闭包的情况下通过 task_id/payload 重建执行上下文并运行视频拆解，成功写回 task_run 输出与终态。递归子任务 MUST 同样作为持久 job 入队。队列重试 MUST 遵循既有 max_retries 与 backoff，超时写 timeout，取消 MUST 能阻止未执行任务并在运行任务返回后丢弃结果，不得覆盖 canceled。

#### Scenario: durable API 提交与恢复执行
- GIVEN Settings(task_engine=durable) 且无真实外部依赖的 local/mock 环境，已登记视频源
- WHEN 调用 POST /api/v1/decompose-tasks 获得 queued，然后（同一或新的）Worker 引擎领取执行
- THEN 响应 status=queued/execution_mode=durable，最终 task_run 为 success（或 partial）并有 segments/artifacts/counts；旧 synchronous/queue 的响应字段与流程不变

#### Scenario: 失败重试、超时与终止
- GIVEN durable job handler 第一次抛异常、第二次成功，max_retries>=1
- WHEN Worker 执行后
- THEN 第一次失败产生 task.retry 并重新可用，第二次成功产生 task.finished；attempts 与 max_attempts 恰当；超时不重试并写 timeout；attempts 超过 max_attempts 写 failed 且有 task.failed 审计

#### Scenario: 取消与完成竞态不覆盖
- GIVEN queued/运行中的 durable job
- WHEN 调用 cancel_task 或 API 取消后 Worker 返回成功/异常/超时
- THEN queued 不执行；运行中的 task_run 保持 canceled 且不写结果/finished，审计 task.canceled_result_discarded；终态任务取消返回 applied=false，不重复发 task.canceled

#### Scenario: 递归子任务也持久入队
- GIVEN durable job 的拆解结果含 recursive_plan 且 options.recursive=true
- WHEN handler 返回并调用 _spawn_recursive_children
- THEN 每个子任务创建 queued 的 task_run 与 `task_queue_job` 行（job_type=video_decompose，payload 含 scope/recursive/max_depth 等 options），不依赖原进程闭包；子任务 Workers 可独立领取并产出 child 结果

