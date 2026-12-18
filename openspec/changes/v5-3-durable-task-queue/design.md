# 设计：V5-3 持久化任务队列与独立 Worker

## 1. 目录与依赖

- 新增 `app/infrastructure/tasks/durable_queue_engine.py`（基础设施层，只依赖 domain、task_engine、observability；不依赖 application/api）。
- 修改 `app/application/orchestration/video_service.py` 支持 `queue|durable` 分支与 `run_durable_job` handler。
- 修改 `app/container.py` 创建 durable 引擎并在 VideoService 创建后注册 handler；`app/worker.py` 支持 durable Worker。
- 修改 `app/config/settings.py` / `preflight.py` / `app/infrastructure/media/{adapters,fingerprint}.py` 的 queue 判定为 queue|durable；新增设置与解析仍走 `MEMORY_GATEWAY_*`。
- 新迁移 `migrations/012_v5_3_durable_task_queue.sql`；SQLite `SCHEMA_SQL` 同步 `task_queue_job` 与索引。

## 2. 任务队列表

```sql
CREATE TABLE IF NOT EXISTS task_queue_job (
    task_id TEXT PRIMARY KEY, job_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 1,
    available_at TEXT, lease_owner TEXT, lease_expires_at TEXT, last_error TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_queue_job_claim
    ON task_queue_job(state, available_at, lease_expires_at);
```

- 状态：`queued`（可领取）→ `leased`（运行中）→ `completed|failed|canceled`；`attempts` 每次 claim 自增，`max_attempts = task_retry_max + 1`。
- `payload_json` 是执行上下文（如 video options/scope），不是用户 raw prompt；不得放密钥。

## 3. 领取与租约

1. 查询 `state='queued' AND (available_at IS NULL OR available_at <= now)` 或 `state='leased' AND lease_expires_at <= now` 的候选（按 created_at/task_id）。
2. 对每个候选生成唯一 `lease_owner = worker_id:uuid`，以条件 UPDATE 设置 state=leased、attempts=attempts+1、lease_owner、lease_expires_at=now+task_lease_seconds、available_at NULL。
3. 回读同一行并确认 `state='leased' AND lease_owner=token` 才算 claimed；未确认则跳过。
4. claim 后 `attempts > max_attempts` 的过期租约任务标记 `failed`（last_error=`worker_lease_expired`），task_run 转 failed（若仍非终态），审计 `task.lease_expired`；不再次运行。
5. 运行中每 lease/3 秒续租（条件 state=leased/owner 不变时更新 lease_expires_at）；停止/异常退出后租约过期即自动可被其他 Worker 领取。

## 4. 状态转换与取消

- 准备执行：仅当 task_run 为 pending/queued/running/polling 时推进到 running 并写 started_at；若已 terminal，清理队列状态为 completed/canceled 并不执行。
- 成功：条件 UPDATE task_run SET status=result status, output_json, finished_at WHERE status IN (running,polling)；若更新后的状态仍是结果状态，再条件 UPDATE queue 为 completed（state=leased AND lease_owner=token），审计 task.finished；若 task_run 已 canceled，则审计 task.canceled_result_discarded，不覆盖 canceled。
- 异常：解析同旧 QueueTaskEngine（ProviderFailure 保留 error payload；其他为 task_worker_error）。attempts < max_attempts 时条件将 task_run 回 queued、队列回 queued 并设置 available_at=now+retry_backoff_ms，审计 task.retry；否则终态 failed 并审计 task.failed。取消已赢的竞态只审计丢弃。
- 超时：`_run_with_timeout` 使用线程池 future timeout；超时不重试，条件写 task_run timeout 与 queue failed，审计 task.timeout；若 task_run 已 canceled 则丢弃。
- 取消：`cancel_task` 先读取 task，terminal 返回 applied=False；否则条件 UPDATE task_run 为 canceled（仅 pending/queued/running/polling）并回读，成功后再条件将 queue 置 canceled（queued/leased→canceled，清 lease），审计 task.canceled；不覆盖已完成的成功。金丝雀取消时 worker 丢弃结果。
- `mark_polling` 保留旧引擎方法；不改变当前 video pipeline 的行为。

## 5. Handler 与 VideoService

- `DurableQueueTaskEngine.register_handler(job_type, handler)`：容器构建 VideoService 后注册 `video_decompose` -> `video_service.run_durable_job(task, payload)`。Worker 线程只持有该 handler 引用，重启后的新进程通过同一容器构建重建。
- `VideoService.run_durable_job(task, payload)`：按 task.video_id 读视频；从 payload.options 取 options（含 scope/recursive/max_depth）；执行 `_run_task(task, video, options)`；若 recursive 则 `_spawn_recursive_children`；根任务有 parent 时补 diff_summary。
- `submit_decompose` 在 durable 模式：task 初态 queued；调用 `engine.enqueue(task_id,'video_decompose',{'options':options,'include_diff':bool(parent_task_id)})`；返回既有 queued 结果形态，execution_mode=durable。
- `_spawn_recursive_children` 对 durable 引擎用 enqueue 同一 handler 与 payload options；旧的闭包 `engine.submit` 路径保持不变。
- `app/worker.py` 在 settings task_engine in {queue,durable} 时通过容器执行 `run_forever()`；独立进程与 API 进程都可创建引擎，以数据库租约互斥。API 进程仍默认创建本地 Worker（queue_workers），可通过部署独立进程扩展。

## 6. 配置与 preflight

- `MEMORY_GATEWAY_TASK_ENGINE=synchronous|queue|durable`（默认 synchronous，保持不变）。
- 新增 `MEMORY_GATEWAY_TASK_LEASE_SECONDS` 默认 120（>=1）；`MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS` 默认 200（>=10）。
- `MEMORY_GATEWAY_QUEUE_WORKERS`、`MEMORY_GATEWAY_TASK_RETRY_MAX`、`MEMORY_GATEWAY_TASK_RETRY_BACKOFF_MS`、`MEMORY_GATEWAY_TASK_TIMEOUT_MS` 继续复用；durable 模式下为本地 Worker 数/重试/退避/超时。
- `preflight`：`task_engine=durable` 不再报 non-durable warning；synchronous 与旧 queue 仍报 `synchronous_task_engine`（message 说明非 durable，生产用 durable）；mock provider/media 等 warning 不变。

## 7. 测试策略

1. unit/integration（SQLite `Database`）：durable 持久化 enqueue→新引擎恢复；两个 Worker 同库互斥只执行一次；租约过期 reclaim；重试/超时/失败；取消 queued/running 与结果丢弃；持久队列表与迁移清单（012）。
2. API 集成：`Settings(task_engine='durable')` + `create_app` + TestClient 提交 video decompose，轮询 wait_for_task 成功并检查执行模式 durable。
3. PG 可选：V5-2 的迁移/真实 PG 测试复跑 001–012（新表 schema 在 PG 上 apply 成功）；不强求新增全 PG durable 多 Worker 测试，但用相同 SQL 路径。
4. 回归：`pytest -q` 默认（新 durable 测试应在不依赖外网下通过；PG skip 保持）与 `scripts/demo_flows.py` exit 0，既有一队列测试全通过。
5. 文档同步：README/architecture/migrations README/.env.example/新增 V5-3 验收记录。

