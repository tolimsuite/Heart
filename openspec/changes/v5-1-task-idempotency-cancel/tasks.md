# 实施任务：V5-1 生成任务幂等提交与可取消任务生命周期

> 每项任务均可独立验证，粒度 2–5 分钟。完成后勾选。测试与文档同步任务与功能任务同等必做。

## 1. 规格与设计文档

- [x] 1.1 创建 `openspec/changes/v5-1-task-idempotency-cancel/proposal.md`：列明影响能力域、契约字段/local/demo 影响、兼容性风险与回滚方案，并检查与 schema 规则逐条对应。
- [x] 1.2 创建 `specs/generation/spec.md`：至少覆盖首次执行、TTL 回放、无 key 基线、跨租户隔离、指纹冲突 409、in_progress 409、异常重试、非法 key 422、TTL 过期、开关关闭场景。
- [x] 1.3 创建 `specs/video/spec.md`：覆盖 queued 取消、running 取消结果丢弃、重复取消幂等、终态 409、同步引擎 409、并发竞态、既有 `idempotency_key` 不变、跨租户 404。
- [x] 1.4 创建 `specs/events/spec.md`、`specs/security/spec.md`、`specs/platform/spec.md`：覆盖 `task.canceled`/画布 canceled 映射/关闭退化/租户隔离、`task:cancel` RBAC 矩阵、迁移 011/回滚/契约登记/文档同步/审计指标。
- [x] 1.5 创建 `design.md`：写明目录落位、依赖方向、配置、迁移 DDL 与回滚、幂等状态机、取消状态机、QueueTaskEngine 修复、local/mock 保持与测试策略。
- [x] 1.6 复核 `specs/**/spec.md` 每个 `### Requirement:` 下至少一个 `#### Scenario:`，且所有场景使用 GIVEN/WHEN/THEN；引用现有能力域文档。

## 2. 数据与配置（platform）

- [x] 2.1 在 `app/infrastructure/persistence/database.py` 的 `SCHEMA_SQL` 末尾追加 `idempotency_record` 表与 `idx_idempotency_record_expires_at` 索引（字段与 design §4.1 一致）。
- [x] 2.2 新建 `migrations/011_v5_1_task_idempotency.sql`：`CREATE TABLE IF NOT EXISTS idempotency_record (...)` + `CREATE INDEX IF NOT EXISTS`，可重复执行。
- [x] 2.3 在 `app/config/settings.py` 的 `Settings` 新增 `idempotency_enabled: bool = True`、`idempotency_ttl_hours: int = 24`，并在 `get_settings()` 读取 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED`（默认 true）与 `MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS`（clamp 1..168）。
- [x] 2.4 在 `.env.example` 末尾追加 V5-1 两行配置（默认 true / 24），确认未新增任何密钥项。

## 3. 幂等应用服务（generation）

- [x] 3.1 新建 `app/application/orchestration/idempotency.py`：定义 key 规范化/校验（1–128、`[A-Za-z0-9_.:-]`）、规范化 JSON、`sha256` 指纹（只保存摘要；不新增 raw_prompt 列）。
- [x] 3.2 实现 `IdempotencyService.execute(...)`：开关关闭直通 `call()`；有效期判断与过期删除；`in_progress` 占位 INSERT；冲突/进行中/重放分支；成功 `complete` 写响应/task_id/completed_at；异常 `abort` 删除占位后原样抛出。
- [x] 3.3 为 `IdempotencyService` 增加 best-effort 审计 `idempotency.replay`/`idempotency.conflict` 与指标 `idempotency.replay`/`conflict`/`in_progress`；detail 不含 raw_prompt/密钥。
- [x] 3.4 在 `app/container.py` 构造 `IdempotencyService(db=db, settings=settings, audit=audit, metrics=metrics)`，`Container` 追加 `idempotency_service` 字段并传入。

## 4. 生成 API 接入

- [x] 4.1 重构 `app/api/v1/generation.py`：把原端点主体抽为 `_execute_generation(...)`（orchestrator → watermark → `_publish_generation_events` 原顺序不变）。
- [x] 4.2 读取 `Idempotency-Key` 头：缺省/空白直接执行 `_execute_generation`（不读写幂等记录）；有值调用 `container.idempotency_service.execute(...)`，重放时设置响应头 `Idempotency-Replayed: true`。
- [x] 4.3 验证不携带 key 的生成响应字段、`provider_input.raw_prompt_passthrough`、事件发布与审计路径保持原样；首次带 key 响应不额外添加 body 字段。

## 5. 任务取消生命周期（video/security/events）

- [x] 5.1 新建 `app/application/orchestration/task_lifecycle_service.py`：`request_cancel` 完成 404/跨租户、`canceled` 幂等重放、终态 409 `task_not_cancelable`、非终态同步引擎 409 `task_cancel_unsupported`、调用引擎 cancel 后再次确认状态的逻辑。
- [x] 5.2 在 `app/container.py` 构造并挂载 `task_lifecycle_service`（db/task_repository/task_engine/audit）。
- [x] 5.3 在 `app/api/v1/tasks.py` 增加 `POST /api/v1/tasks/{task_id}/cancel`：调用服务，返回 `task_id/task_type/status/previous_status/canceled/idempotent_replay/finished_at/execution_mode`；成功状态变更时 best-effort `publish_event(task.canceled)` 并 `metrics.incr('task.canceled', task_type=...)`。
- [x] 5.4 在 `app/application/security/rbac.py` 追加 `task:cancel`（ALL_PERMISSIONS、editor），并在 `required_permission` 中将 `POST /api/v1/tasks/.../cancel` 映射到 `task:cancel`。
- [x] 5.5 在 `app/domain/models/events.py` 的 `EVENT_TYPES` 追加 `task.canceled`；在 `app/application/events/canvas.py` 的 `_SOURCE_EVENTS` 与 `_TASK_STATUS` 追加 `task.canceled` → `canceled`。
- [x] 5.6 修复 `app/infrastructure/tasks/queue_engine.py`：加 `_state_lock`；`cancel()` 终态返回原样、非终态置 canceled 并记 previous_status；Worker 完成/超时/异常/重试前检查取消标记并丢弃结果、不重试、审计 `task.canceled_result_discarded`。
- [x] 5.7 复核取消与 Worker 竞态：若 Worker 先写终态，取消必须 409 且不改状态；若取消先，Worker 不能覆盖 canceled。

## 6. 测试（unit / contract / integration / demo）

### 6.1 Unit
- [x] 6.1.1 新增 `tests/unit/test_v5_1_idempotency.py`：key 校验（空/超长/非法字符）、规范化指纹与 dict 顺序无关/字段变化敏感、settings 默认值与 env 解析、TTL 过期边界、开关关闭直通。
- [x] 6.1.2 在 `tests/unit/test_v5_1_idempotency.py` 覆盖 `IdempotencyService` 状态机：首次占位→completed→重放；同 key 不同指纹 409；in_progress 409；异常 abort 后可重试；过期重建；断言 idempotency_record 不新增 raw_prompt 列、指纹不含原文、审计 detail 不含 raw_prompt。
- [x] 6.1.3 新增 `tests/unit/test_v5_1_task_cancel.py`：QueueTaskEngine queued 取消后不执行；running 取消后正常结果/异常/超时不覆盖 canceled；不重试；重复取消/终态取消行为；用 threading.Event 构造 Worker 与 cancel 竞态。
- [x] 6.1.4 在 `tests/unit/test_v5_1_task_cancel.py` 覆盖 RBAC `task:cancel` 角色/权限映射、CanvasSyncService `task.canceled`→`canceled` 映射及 `canvas_sync_enabled=false` 不写入。

### 6.2 Contract
- [x] 6.2.1 新增 `tests/contract/test_v5_1_contracts.py`：OpenAPI 含 `/api/v1/tasks/{task_id}/cancel` POST；该路径在 docs 中登记；幂等 header 有文档描述。
- [x] 6.2.2 在 `tests/contract/test_v5_1_contracts.py` 断言 `ProviderRequest` 字段集合仍冻结且 `extra='forbid'`、无 raw_prompt；`QualityGate.evaluate`/`write_evaluate`/`dedup_relation` 既有必需字段不变；`EVENT_TYPES` 包含 `task.canceled`。
- [x] 6.2.3 运行 `tests/contract/test_v4_contract_registration.py`，确认新路由与既有 79 条路由全部在文档登记（漏登记会失败）。

### 6.3 Integration
- [x] 6.3.1 新增 `tests/integration/test_v5_1_idempotency_cancel.py`（默认 sync client）：带 `Idempotency-Key` 首次生成 → 重放同 task_id/同 trace/同结果且 `Idempotency-Replayed: true`；重放不新增 task_run/generation_task/generation 记录数，审计有 `idempotency.replay`。
- [x] 6.3.2 同测试：同 key 不同 raw_prompt/options → 409 idempotency_conflict 且不新增生成任务；非法 key → 422；跨租户同 key 各自执行并相互隔离；未带 key 两次各自新 task（既有行为）。
- [x] 6.3.3 同测试：RBAC 开启时 viewer 403 / editor 200；受限 scope API Key 无 `task:cancel` → 403，带 `task:cancel` → 通过；跨租户取消 → 404；未知 task → 404。
- [x] 6.3.4 新增 queue 模式 app 的 integration：queued 任务取消 → 200 canceled → GET 任务 canceled；重复取消 → 200 `idempotent_replay: true` 且不新增 `task.canceled` 事件；running 任务取消后结果不覆盖；终态取消 409/同步模式 409。
- [x] 6.3.5 同测试：取消产生 `task.canceled` 事件（含 tenant/project/canvas/task/trace）；`canvas_sync_enabled=true` 时 `canvas_node_status` 为 canceled、`canvas.node.status` 事件与 task-status API 可见；关闭时无画布记录；事件总线关闭时取消仍 200 且无伪造事件。

### 6.4 Demo
- [x] 6.4.1 在 `scripts/demo_flows.py` 追加生成幂等演示：同一请求带 `Idempotency-Key` 两次，打印同 task_id 与 `Idempotency-Replayed` 头并断言不新增任务。
- [x] 6.4.2 在 `scripts/demo_flows.py` 追加 queue 模式取消演示（临时目录 + `task_engine='queue'`）：创建 queue 占位任务/或停止 worker 后提交，调用取消端点打印 queued→canceled 并用 GET 验证；不影响既有 demo 步骤。
- [x] 6.4.3 运行 `python scripts/demo_flows.py`，确认原步骤与新步骤全部成功（默认 local/mock，无外网）。

## 7. 文档同步

- [x] 7.1 `docs/v1-contracts.md` 追加第 17 节「V5-1 生成幂等与任务取消可选增量」：路径、Header、409/422 错误码、响应字段、权限、事件、表、配置、local/demo 影响。
- [x] 7.2 `docs/architecture-overview.md` 末尾追加 V5-1 落地补充（文件落位/依赖方向/队列锁/事件映射/迁移 011）。
- [x] 7.3 `README.md` 末尾追加 V5-1 使用说明与示例（curl 带 `Idempotency-Key`、cancel），说明默认开关与取消为 queue 模式的 best-effort 语义。
- [x] 7.4 更新 `.env.example`（V5-1 两变量）与 `migrations/README.md`（011 说明、可空/默认策略、回滚 DROP）。
- [x] 7.5 确认四类文档（v1-contracts / architecture-overview / README / .env.example）与迁移说明均已覆盖 V5-1，并确认 tasks 勾选与实现一致。

## 8. 最终验证

- [x] 8.1 运行全量 `pytest -q`，既有测试 + 新增 unit/contract/integration 全绿（architecture 与 contract registration 均通过）。
- [x] 8.2 再运行 `python scripts/demo_flows.py` 并确认输出含幂等回放与取消演示，退出码 0。
- [x] 8.3 回归检查：`ProviderRequest` 未新增字段/仍有 extra=forbid/无 raw_prompt；QualityGate.evaluate、write_evaluate、dedup_relation 既有必需字段未动；未改既有响应必需字段。
- [x] 8.4 检查工作区 diff 仅含预期文件；所有任务勾选完成并更新 timeline 叶子状态。
