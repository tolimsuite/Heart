# Tasks: V5-3 持久化任务队列与独立 Worker

> 状态：已完成（2026-12-18）；行为增量已合并进 openspec/specs，验收记录见 memory-gateway/docs/v5-3-durable-task-queue.md。原第 3 项 aid-studio 最小接入仍暂缓（不是剔除）。

## 1. 审计与方案
- [x] 读现有 QueueTaskEngine、TaskRepository、VideoService 队列分支、取消服务与现有测试
- [x] 确认采用新增 `task_engine=durable` 模式，保留 synchronous 与旧 in-process queue
- [x] 建立 proposal/design/specs/tasks 变更件

## 2. 持久队列表与迁移
- [x] SQLite SCHEMA_SQL 新增 task_queue_job 表与索引
- [x] 新增 migrations/012_v5_3_durable_task_queue.sql + schema_migration 记录
- [x] 更新迁移清单与版本测试期望

## 3. DurableQueueTaskEngine
- [x] 新增 app/infrastructure/tasks/durable_queue_engine.py
- [x] enqueue + job handler 注册 + 启动/停止/worker loop
- [x] 条件 UPDATE + lease token 的 claim；租约心跳、过期 reclaim 与 max attempts
- [x] 成功/失败/重试/超时/取消状态转换与审计
- [x] container 接入 durable 与 worker.py 支持

## 4. VideoService durable 接线
- [x] 扩展 queue 判定为 queue|durable（video service/media adapter/fingerprint/preflight）
- [x] submit_decompose durable enqueue + execution_mode
- [x] run_durable_job 重建执行上下文；递归子任务 enqueue

## 5. 配置与测试
- [x] Settings 增加 task_lease_seconds/task_poll_interval_ms 及 .env.example
- [x] 新增 durable 队列测试：重启恢复、多 Worker 互斥、租约过期、重试/超时、取消竞态
- [x] 新增 API durable video_decompose 测试；更新旧迁移数量测试为动态
- [x] 运行 pytest（默认/local）、demo_flows；可选设置 PG env 复跑 V5-2 PG 测试（001–012）

## 6. 文档与收口
- [x] 更新 README、docs/architecture-overview.md、migrations/README.md、.env.example
- [x] 新增 docs/v5-3-durable-task-queue.md 验收记录
- [x] 合并规格到 openspec/specs 并由 tasks 标记完成

