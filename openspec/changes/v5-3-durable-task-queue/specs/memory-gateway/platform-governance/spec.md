# platform-governance 能力域规格增量（V5-3 持久化任务队列）

> 现有行为真相源：`openspec/specs/memory-gateway/platform-governance/spec.md`。本增量不新建重复能力域。

## ADDED Requirements

### Requirement: durable 任务队列必须可持久化、可恢复并以数据库租约互斥

`MEMORY_GATEWAY_TASK_ENGINE=durable` MUST 使用数据库 `task_queue_job` 表保存 `task_id`、`job_type`、payload、state、attempts、max_attempts、available_at、lease_owner、lease_expires_at 与时间戳，且在进程重启后仍可由新的 Worker 重新领取。多个 Worker 同时消费同一队列时，每个 job MUST 至多被一个 Worker 同时执行；崩溃进程留下的过期租约 MUST 在到期后被重新领取（attempts 超过 max_attempts 时按失败处理，不得无限重试）。

#### Scenario: 新的 Worker 进程恢复 queued 任务
- GIVEN 一个数据库中的 `task_queue_job` 为 queued，且有对应 task_run 与 job handler
- WHEN 原 enqueue 引擎从未启动或已停止，新的 DurableQueueTaskEngine 在同一 DB 上启动
- THEN 新 Worker 领取该 job（attempts 自增）、把 task_run 置 running，handler 以持久 payload 执行，成功后 task_run status=success 与 queue state=completed

#### Scenario: 租约过期自动 reclaim 且多 Worker 不重复执行
- GIVEN 同库一个租约已过期且 attempts<max_attempts 的 leased job，两个 Worker 引擎同时启动
- WHEN 两者尝试 claim
- THEN 只有一个 lease token 回读成功执行 handler，另一个跳过；最终 attempts 正确递增，handler 只执行一次
- AND 若 attempts 已超过 max_attempts，claim 不再执行 handler，task_run 与 queue 转 failed 并记录 lease_expired

#### Scenario: 默认与旧引擎不回归
- GIVEN 默认 local（task_engine 默认 synchronous）或显式 task_engine=queue 的配置
- WHEN 启动应用/运行既有测试
- THEN 不要求 task_queue_job 新表的持久路径，不改变旧同步/旧进程内队列响应；只有显式 durable 才使用新引擎

### Requirement: durable 队列配置与迁移必须可同步并可回滚

`MEMORY_GATEWAY_TASK_ENGINE=durable` MUST 复用既有 queue_workers/task_retry_max/task_retry_backoff_ms/task_timeout_ms 并新增可配置的 `MEMORY_GATEWAY_TASK_LEASE_SECONDS`（默认 120）与 `MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS`（默认 200）。新增迁移 MUST 为 `migrations/012_v5_3_durable_task_queue.sql` 并在 SQLite `SCHEMA_SQL` 同步 `task_queue_job` 表；迁移只新增表/索引，必须幂等并登记 schema_migration。

#### Scenario: 迁移 012 可重复执行且默认 local 不要求 PG
- GIVEN 全新 SQLite 或已迁移 001–011 的 PostgreSQL 库
- WHEN 应用初始化 SQLite 或对 PG 执行 012 迁移
- THEN `task_queue_job` 表及 claim 索引存在，`schema_migration` 含 `012_v5_3_durable_task_queue`；重复执行不报错
- AND 默认 local 路径不因新增可选 durable 配置而要求真实 PG 或外部 broker

#### Scenario: 配置默认值与文档一致且无外部强制依赖
- GIVEN 未设置新变量
- WHEN 读取 Settings、.env.example 与 README
- THEN task_engine 默认仍 synchronous，lease_seconds=120，poll_interval_ms=200 且文档登记；旧 queue 测试及 demo 继续通过

