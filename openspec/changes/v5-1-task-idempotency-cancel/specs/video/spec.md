# video 能力域规格增量（V5-1）

> 本文件是现有能力域 **video** 的增量规格，不新建重复能力域。基线契约与既有行为见：[docs/v1-contracts.md](../../../../../memory-gateway/docs/v1-contracts.md)（video/decompose/tasks 契约）、[docs/v4-design.md](../../../../../memory-gateway/docs/v4-design.md) 第 9 节（V4-2 画布节点同步）、[docs/v3-design.md](../../../../../memory-gateway/docs/v3-design.md)（递归拆解/幂等）。
> 规格格式：`## ADDED Requirements` → `### Requirement:` → `#### Scenario:`；所有场景使用 GIVEN/WHEN/THEN。

## ADDED Requirements

### Requirement: 队列模式下的视频拆解任务可取消

新增 `POST /api/v1/tasks/{task_id}/cancel`，在 `MEMORY_GATEWAY_TASK_ENGINE=queue` 时取消租户内处于非终态的 `video_decompose` 任务，并确保取消后 Worker 的结果不会覆盖 `canceled`。

#### Scenario: 取消 queued 任务后不再执行且状态为 canceled
- GIVEN queue 模式下租户 A 的 `video_decompose` 任务处于 `queued` 且 Worker 尚未执行
- WHEN 租户 A 调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 200，响应包含 `task_id`、`status: canceled`、`previous_status: queued`、`idempotent_replay: false`
- AND `GET /api/v1/tasks/{task_id}` 的 `status` 为 `canceled`、`finished_at` 非空；后续该任务的 Worker 不执行、不产生拆解段/记忆

#### Scenario: 取消运行中任务后 Worker 成功结果被丢弃不覆盖
- GIVEN queue 模式下任务正在执行（状态为 `running`），其 `run` 在取消后返回 `{"status": "success"}` 或抛出异常或超时
- WHEN 调用取消端点得到 200 且状态置为 `canceled`
- THEN Worker 完成/异常/超时后 `task_run.status` 仍为 `canceled`，不会变回 `success`、`failed` 或 `timeout`
- AND 写审计 `task.canceled_result_discarded`，且该任务不进入重试队列；`wait_for_task` 观察到的是 `canceled`

#### Scenario: 重复取消与终态取消的幂等/拒绝语义
- GIVEN 任务已经是 `canceled`
- WHEN 再次调用取消端点
- THEN 返回 200，`status: canceled`、`idempotent_replay: true`，不重复发布 `task.canceled` 事件、不重复写终止审计

#### Scenario: 非 canceled 终态任务不可取消
- GIVEN 任务状态为 `success`、`succeeded`、`partial`、`failed` 或 `timeout`
- WHEN 调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 409，`error.code == 'task_not_cancelable'`，`details.status` 为当前终态
- AND 不修改任务状态、不写 `finished_at`、不发布 `task.canceled` 事件；审计写 `task.cancel.rejected`

#### Scenario: 默认同步引擎下不伪造取消成功
- GIVEN 默认 `MEMORY_GATEWAY_TASK_ENGINE=synchronous`（local 默认），任务已随同步响应结束为终态
- WHEN 调用取消端点
- THEN 返回 409（终态为 `task_not_cancelable`；若遇到非终态同步任务则返回 `task_cancel_unsupported`）
- AND 不修改任务、不写 `task.canceled` 事件，不声称已中断正在执行的同步调用

#### Scenario: Worker 完成与取消的并发竞态只保留一个终态
- GIVEN 同一任务同时有 Worker 即将写入结果与取消请求
- WHEN 两者竞争 `QueueTaskEngine` 的状态锁
- THEN 要么 Worker 先完成终态后取消返回 409 且终态保持 Worker 的结果，要么取消先成功且 Worker 结果被丢弃而终态保持 `canceled`
- AND 两种顺序都不会出现 `canceled` 被覆盖，也不会让已成功/失败/超时的任务变为 `canceled`

### Requirement: 视频拆解既有的 idempotency_key 契约保持不变

`DecomposeTaskRequest.idempotency_key` 的既有任务级去重与响应字段 `idempotent_replay` 不得被本次取消能力或生成幂等实现破坏。

#### Scenario: 相同 idempotency_key 的拆解重试仍返回 idempotent_replay
- GIVEN 租户 A 已用 `idempotency_key: demo-initial-1` 成功提交一次拆解任务
- WHEN 以相同请求体再次调用 `POST /api/v1/decompose-tasks`
- THEN 响应仍含 `idempotent_replay: true`、相同 `task_id`，既有 `result` 等必需字段存在
- AND 不新增拆解任务或复制记忆；既有递归/重跑/血缘流程与测试保持通过

#### Scenario: 其他租户不能取消或读取该任务
- GIVEN 租户 A 拥有一个 queued 的 `video_decompose` 任务
- WHEN 租户 B 以 `X-Tenant-Id: tenant_b` 调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 404 `not_found`，不泄露任务是否存在或状态，不修改任务，不发布租户 A 的事件
