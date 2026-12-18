# 变更提案：V5-3 持久化任务队列与独立 Worker

> 状态：实施中（2026-12-18）。变更归属 memory-gateway，位于 `openspec/changes/v5-3-durable-task-queue/`。
> 前序：V5-2 生产就绪基线已完成；原第 3 项 aid-studio 最小接入按用户要求**暂缓，不是剔除**，不在本变更内。

## 摘要

在保留默认 `synchronous` 与既有进程内 `queue` 行为的前提下，新增 `MEMORY_GATEWAY_TASK_ENGINE=durable`：

- 新增数据库持久化队列表 `task_queue_job`（迁移 012），保存任务类型、payload、状态、尝试次数、可用时间、租约 owner/到期时间；
- 新增 `DurableQueueTaskEngine`：以数据库租约原子领取任务、多 Worker 互斥、租约过期恢复、重试退避、超时与取消语义；
- `VideoService` 在 durable 模式下将 `video_decompose`（含递归子任务）持久化为 job，`python -m app.worker` 或独立进程可重建业务 handler 并消费；
- 默认 local 路径、既有 `QueueTaskEngine` 和 `synchronous` 行为不变。

## 为什么

- 当前 `QueueTaskEngine` 使用进程内 `threading.Thread + queue.Queue`，`submit(task_id, run)` 依赖不可序列化的闭包；进程退出/崩溃后 queued/running 任务永久丢失，多个独立 Worker 无法共同消费，也无法恢复租约。
- 在真实生产环境中，视频拆解是长任务，需要跨进程/重启的至少一次执行、Worker 崩溃恢复、并发防重复，以及原有任务取消、重试和超时语义。
- 新增 durable 模式而不是就地改变旧 queue 引擎，可保持 V1–V5-1 既有本地回归与行为兼容，并让生产配置 preflight 可推荐 durable。

## 变更内容

### 1. 持久化队列表与迁移

- 新增 `task_queue_job`：主键 `task_id`；`job_type`、`payload_json`、`state`（queued/leased/completed/failed/canceled）、`attempts`、`max_attempts`、`available_at`、`lease_owner`、`lease_expires_at`、`last_error`、`created_at`、`updated_at`；为 claim 查询建立索引。
- SQLite `SCHEMA_SQL` 同步建表；新增 `migrations/012_v5_3_durable_task_queue.sql`，追加 schema_migration 记录 `012_v5_3_durable_task_queue`。只新增表/索引，无既有表或必需字段改动。

### 2. DurableQueueTaskEngine

- 新文件 `app/infrastructure/tasks/durable_queue_engine.py`，实现 `TaskEngine`：`enqueue(task_id, job_type, payload)`、`register_handler(job_type, handler)`、`start/stop/run_forever/wait_for_task/cancel/cancel_task/mark_polling`。
- `submit(task_id, run)` 在 durable 引擎上明确拒绝任意闭包提交，避免把不可持久化的回调伪装成持久任务；业务通过 `enqueue` + handler 提交。
- claim：读取 queued 且到达 available_at 或 leased 且租约过期的候选，使用条件 `UPDATE` + 唯一 lease token 回读确认，保证两 Worker 不能同时执行同一个 job。
- 租约：任务运行期间后台心跳续租；进程崩溃后租约到期，下一 Worker 自动 reclaim；重试/领取次数超过 `max_attempts` 则失败并审计。
- 结果：成功/部分结果写 task_run 终态与 output；异常按 `task_retry_max` 与 `task_retry_backoff_ms` 重新入队；超时写 timeout；取消按 task_run 条件更新与 queue 状态联动，运行中取消返回后的结果被丢弃并审计 `task.canceled_result_discarded`。
- 失败/不可重试、取消与完成的状态转换使用条件 UPDATE/回读，不使用跨进程无效的内存 `_canceled` 集合。

### 3. VideoService 持久化接入

- durable 模式下 `submit_decompose` 创建 queued task 后 `engine.enqueue(task_id, 'video_decompose', {'options': options, 'include_diff': ...})`；handler 注册为 `VideoService.run_durable_job(task, payload)`，从 task_run/video 表重建执行上下文。
- 递归子任务同样以持久 job 入队，携带 `options`（scope、recursive、max_depth）；旧 `queue` 模式的闭包路径原样保留。
- 所有 mode 判断支持 `queue|durable`：指纹延迟到 Worker、真实媒体节点要求队列（durable 也满足）、queued 响应仍返回 `status=queued` 且 `execution_mode=durable`。

### 4. 配置、Worker 与文档

- `MEMORY_GATEWAY_TASK_ENGINE` 新增值 `durable`；新增 `MEMORY_GATEWAY_TASK_LEASE_SECONDS`（默认 120）与 `MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS`（默认 200）；复用 `QUEUE_WORKERS`、`TASK_RETRY_MAX`、`TASK_RETRY_BACKOFF_MS`、`TASK_TIMEOUT_MS`。
- `app/container.py` 在 durable 模式创建并注册 video handler；`app/worker.py` 接受 durable 并把独立进程 Worker 入口落到数据库队列。生产 preflight 对 `task_engine=durable` 不再给非持久队列 warning。
- 同步更新 README、architecture、migrations/README、`.env.example`，新增验收记录；变更件包含 specs 增量及 tasks。

## 能力域

| 能力域 | 影响 |
|---|---|
| `video-decompose` | 新增 durable 模式：视频拆解任务跨重启持久化、多 Worker 互斥领取、租约恢复、递归子任务持久入队；旧模式不变。 |
| `platform-governance` | 新增 `task_queue_job` 表、迁移 012、配置项、Worker 入口与持久队列指标/审计。 |
| `generation`、`memory-service`、`dedup`、`quality-gate`、`routing-provider`、`events-webhooks`、`security-compliance`、`prompt-harness` | 无 API 契约变更。任务取消/事件回执与既有语义保持。 |
| `aid-studio` | 本变更不改 aid-studio；用户明确该接入暂缓。 |

## 是否影响既有契约字段、默认 local/mock 路径与 demo

- **既有契约字段**：无破坏性变更。`/api/v1/*` 无新增路由；`POST /api/v1/decompose-tasks` 在 `task_engine=durable` 时返回既有 `status=queued` 和 `result.execution_mode=durable`（新增枚举值，仅新配置下出现）；默认 `synchronous` 与旧 `queue` 响应不变。`ProviderRequest`、`QualityGate.evaluate`、`write_evaluate`、`dedup_relation` 冻结字段不变。
- **默认 local/mock 路径**：`MEMORY_GATEWAY_TASK_ENGINE` 默认仍 `synchronous`；`queue` 旧进程内引擎保持不变；durable 只在显式配置时启用，不要求外部 Broker。所有持久队列测试用本地 SQLite 或可选 PG，不要求外网。
- **demo**：`scripts/demo_flows.py` 既有步骤与断言不变；如新增 durable 演示使用临时 SQLite 目录，不影响既有 demo。

## 兼容性风险与回滚

| 风险 | 影响 | 缓解 |
|---|---|---|
| 新的 durable 引擎与旧 queue 语义差异 | 调用方可能依赖 submit 闭包 | 默认不切换；仅 `task_engine=durable` 使用新引擎；旧 queue 仍完整保留并测试通过 |
| Worker 意外退出后租约过期才恢复 | 任务至少延迟一个租约时间 | 运行中后台心跳续租；`task_lease_seconds` 可配；验收覆盖租约过期恢复 |
| 多 Worker 同时领取 | 可能重复执行 | 条件 UPDATE + 唯一 lease token 回读确认；测试验证 handler 只执行一次 |
| 任务取消与 Worker 完成竞态 | 取消后结果覆盖 canceled | 取消/完成均使用条件 UPDATE 与回读；运行中取消后审计丢弃，不写 task.finished |
| 重试会造成重复副作用 | 至少一次语义 | 任务内业务写入保持既有幂等/去重；文档明确 at-least-once；重试阶段受 max attempts 限制 |
| 新增表需要迁移 012 | 旧 PG 库找不到表 | 迁移 012 幂等可重跑；durable 仅在显式启用时访问新表；默认 local 不受影响 |

回滚方案：将 `MEMORY_GATEWAY_TASK_ENGINE` 改回 `synchronous` 或 `queue` 即可停止使用 durable 路径；保留/不删除 `task_queue_job` 表对旧路径无影响。需要清理时执行 `DROP INDEX IF EXISTS idx_task_queue_job_claim; DROP TABLE IF EXISTS task_queue_job;` 并回退 012 的 schema_migration 记录（仅删队列元数据，不影响 task_run 历史）。代码回滚新增模块/接线/测试与文档即可。

