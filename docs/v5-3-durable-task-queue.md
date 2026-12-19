# V5-3 持久化任务队列与独立 Worker 验收记录

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。范围：后续路线第 4 项。aid-studio 最小接入仍按用户要求暂缓（不是剔除），目前仅为规划占位、没有具体实现。
> 变更件：v5-3-durable-task-queue。

## 1. 结果摘要

- 新增 `MEMORY_GATEWAY_TASK_ENGINE=durable` 模式：任务存于 `task_queue_job`，租约领取、多 Worker 互斥、心跳续租、过期 reclaim、重试退避、超时与取消语义均走数据库状态，不再依赖进程内闭包。
- 保留默认 `synchronous` 与旧进程内 `queue` 引擎；`task_engine=durable` 时生产 preflight 不再报非持久队列 warning。
- `video_decompose`（含递归子任务）已接入 durable：`VideoService.run_durable_job` 根据 task_run + 持久 payload 重建执行上下文，容器注册 handler；API 返回 `status=queued`、`result.execution_mode=durable`。
- 本地 SQLite 与真实 PostgreSQL/pgvector 的 durable 主链路均验证成功。

## 2. 代码与配置落点

- `app/infrastructure/tasks/durable_queue_engine.py`：`DurableQueueTaskEngine`；`task_queue_job` 队列行、lease token、attempts/max_attempts、available_at、heartbeat、过期任务处理、hashless 审计。
- `app/infrastructure/persistence/database.py`：SQLite `SCHEMA_SQL` 新增 `task_queue_job` 与 `idx_task_queue_job_claim`。
- `migrations/012_v5_3_durable_task_queue.sql`：PostgreSQL 同表 + 版本记录 `012_v5_3_durable_task_queue`。
- `app/capabilities/generation/orchestration/video_service.py`：`queue|durable` 模式判断、`submit_decompose` durable enqueue、递归子任务持久入队、`run_durable_job` handler。
- `app/core/container.py`：按 `task_engine=durable` 构建引擎并注册 `video_decompose` handler；`app/core/worker.py`：独立 Worker 进程支持 durable。
- 设置新增：`MEMORY_GATEWAY_TASK_LEASE_SECONDS=120`、`MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS=200`；复用 `MEMORY_GATEWAY_QUEUE_WORKERS`、`TASK_RETRY_MAX`、`TASK_RETRY_BACKOFF_MS`、`TASK_TIMEOUT_MS`。

## 3. 验证结果

### 默认 local / SQLite 全量回归

```powershell
.\.venv\Scripts\python.exe -m pytest -o addopts='' -q
# 276 passed, 3 skipped in 39.20s (exit 0)
```

### 新增 durable 队列测试

`tests/integration/test_v5_3_durable_task_queue.py`（8 个用例）：

- 持久 queue → 新引擎从同一 DB 恢复执行与 payload 校验；
- 两个 Worker 并发领取同一 job 时 handler 只执行一次；
- 瞬时异常重试后成功、永久异常耗尽重试后 failed；
- timeout 为终态且不重试；
- 过期租约被新 Worker reclaim，attempts 达上限后 fail + `task.lease_expired`；
- 取消 queued 任务不执行，运行中取消后丢弃结果且不覆盖 canceled；
- durable API 的 `video_decompose` 与 recursive 子任务都经数据库队列执行（SQLite）。
- durable 配置默认值（lease=120s、poll=200ms）及 preflight 对 durable 不再报 `synchronous_task_engine` warning。

```powershell
.\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/integration/test_v5_3_durable_task_queue.py
# 8 passed; 修复测试自身的队列终态观察竞态后，并发相关用例连续 10 次执行全部通过
```

### 真实 PostgreSQL/pgvector

- 重置 `public` schema 后运行 `scripts/migrate_postgres.py`：`total=12`，`applied` 含 `001_v2_3_postgres`、…、`012_v5_3_durable_task_queue`，`skipped=[]`。
- `$env:MEMORY_GATEWAY_TEST_POSTGRES_URL=...` 后运行 `tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py`：**4 passed**；`task_queue_job` 表存在。
- 真实 PG + pgvector + `task_engine=durable` 手工 smoke：`/health.degraded=false`，提交 `decompose-tasks` 返回 queued，最终 task `success`、counts.segments=6、queue job `completed`、attempts=1。
- 设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后运行全量 pytest：**279 passed in 37.89s**（exit 0）。

### Demo

```powershell
.\.venv\Scripts\python.exe scripts\demo_flows.py
# Demo completed successfully (exit 0)
```

## 4. 语义边界与已知限制

- 投递语义为**至少一次**：Worker 崩溃或异常可能重跑已执行到一半的 job，任务内业务副作用仍依赖既有幂等/去重。
- 运行中取消是状态层面的 best-effort；不会抢占已发起的线程/外部调用，只保证取消后不把结果写回并审计丢弃。
- timeout 用线程池 future timeout 实现，与旧 QueueTaskEngine 一样不会被强制终止后台线程；超时后该 job 不会被本引擎再次领取。
- 多进程 Worker 通过数据库租约互斥，不依赖外部 Broker；它不是替代 Kafka/RabbitMQ 的高吞吐消息队列。默认 `queue_workers` 仍会在 API 进程启动本地 Worker 线程；独立 Worker 进程可同时启动并竞争消费，不会重复执行。
- 如需在生产使用 `task_engine=durable`：PostgreSQL 先执行迁移 012；生产 preflight 的其它 warning（mock provider、本地对象存储等）仍按原策略逐项处理。
- aid-studio 原第 3 项仍暂缓（不是剔除）：接入仅为规划占位，当前没有具体实现/接线代码，不在本变更范围。
