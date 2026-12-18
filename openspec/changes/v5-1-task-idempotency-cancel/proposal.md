# 变更提案：V5-1 生成任务幂等提交与可取消任务生命周期

> 路径约定：本变更件位于仓库根 `openspec/changes/`；文中 `app/`、`docs/`、`tests/`、`migrations/` 等相对 `memory-gateway/`，`openspec/` 相对仓库根。
> 归档状态：已完成（V5-1）；本次规范收口只搬迁目录并修复相对链接，未改行为。

## 摘要

在既有 successful 的生成主链路与 V2 队列任务引擎之上，补齐两件生产级可靠性能力：

1. **生成任务幂等提交**：`POST /api/v1/generation/tasks` 接受可选 `Idempotency-Key` 请求头；同一租户、同一 key、同一请求在 TTL 内重试时直接回放首次成功响应，不重复执行 Prompt 增强、Harness、模型调用、记忆写入与质量门禁；同 key 不同请求明确 409 拒绝。
2. **可取消的任务生命周期**：新增 `POST /api/v1/tasks/{task_id}/cancel`。队列模式（`MEMORY_GATEWAY_TASK_ENGINE=queue`）下可取消 queued/running/polling 的 `video_decompose` 任务；修复 `QueueTaskEngine` 中取消后仍被 Worker 终态覆盖的竞态；新增 `task.canceled` 事件与画布节点 `canceled` 状态的同步映射。

## 为什么

- 当前 `POST /api/v1/generation/tasks` 没有幂等保护：客户端超时重试会重复执行增强、路由、Provider 调用、记忆写入并产生多条 `task_run`/`generation_task` 记录，且现有 V1–V4 契约没有可回放的请求键。
- `QueueTaskEngine.cancel()` 已存在，但既没有对外 HTTP 入口，也没有阻止运行中的任务在结束后写回 `success`/`failed`/`timeout` 覆盖 `canceled` 的竞态保护；V4-2 的事件类型与画布同步也没有 `canceled` 语义。
- 依赖真实外部服务前，必须先在默认 local/mock 路径上把重试与取消这类基础可靠性语义固化，且不能破坏 V1–V4 既有契约。

## 变更内容

### 1. 生成任务幂等提交

- `POST /api/v1/generation/tasks` 新增可选请求头 `Idempotency-Key`（1–128 个 `[A-Za-z0-9_.:-]` 字符；空白视为未提供，非法值 422）。不传该头时行为与 V1–V4 完全一致。
- 新增 `idempotency_record` 表：主键 `(tenant_id, operation, idempotency_key)`，保存规范化请求的 SHA-256 指纹、状态 `in_progress|completed`、首次响应 JSON 快照、过期时间；不新增 raw_prompt 列（响应快照可能与返回客户端的既有响应一致，含 enhanced_prompt 派生文本）。默认 TTL 24 小时，由 `MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS` 控制。
- 首次请求成功后保存完整响应；TTL 内相同租户、相同 key、相同规范化请求再次提交时，返回同一 JSON 响应并带响应头 `Idempotency-Replayed: true`，不再执行 orchestrator。
- 相同 key 但请求指纹不同：`409 idempotency_conflict`；相同 key 的首次请求尚未完成：`409 idempotency_in_progress`；执行异常时撤销 `in_progress` 占位，允许客户端用同一 key 重试。
- 开关 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED` 默认 `true`（只在带 key 时生效）；置 `false` 时忽略该头，显式回退到 V1–V4 无幂等行为。
- 审计新增 `idempotency.replay` / `idempotency.conflict`，指标新增对应计数；审计与指标不包含 raw_prompt 或密钥。

### 2. 任务取消与队列竞态修复

- 新增 `POST /api/v1/tasks/{task_id}/cancel`：租户内当前任务为 `pending|queued|running|polling` 且执行引擎支持取消（queue 模式）时返回 200，任务状态置为 `canceled` 并写完成时间。
- 已经 `canceled` 的重试返回 200（`idempotent_replay: true`），不重复发事件；其他终态（`success|succeeded|partial|failed|timeout`）返回 `409 task_not_cancelable`；同步引擎不可取消时返回 `409 task_cancel_unsupported`；不存在或跨租户返回 404。
- `QueueTaskEngine`：取消标记与 Worker 状态写回使用同一把锁；被取消的 queued 任务不再执行；运行中的任务返回后不再覆盖 `canceled`（结果被丢弃并审计 `task.canceled_result_discarded`）；被取消任务不进入重试。
- 新增 RBAC 权限 `task:cancel`（owner/admin/editor 拥有；viewer/auditor 没有）。跨租户拒绝，路由权限由既有 SecurityContextMiddleware 统一校验。
- 新增事件类型 `task.canceled`（成功取消时发布一次）；`CanvasSyncService` 订阅并把 `task.canceled` 映射为画布节点状态 `canceled`。`task.canceled` 事件发布 best-effort，失败不改变已持久化的取消状态。
- 审计新增 `task.canceled`（含 previous_status、execution_mode）与 `task.cancel.rejected`；`/metrics` 自动带出取消/幂等计数。

### 3. 数据、迁移与文档

- 新增 `migrations/011_v5_1_task_idempotency.sql`，并在 `Database.init_schema()` 的 `SCHEMA_SQL` 中同步 `idempotency_record` 表及 `expires_at` 索引；不修改任何既有表/列。
- 契约登记：`docs/v1-contracts.md` 新增第 17 节；`docs/architecture-overview.md`、`README.md`、`.env.example`、`migrations/README.md` 同步；`openspec/changes/v5-1-task-idempotency-cancel/` 保存本提案、规格增量 `specs/`、`design.md` 与本 `tasks.md`。
- `scripts/demo_flows.py` 追加幂等回放演示与 queue 模式取消演示，默认 local/mock 路径仍一键可跑。

## 变更影响的能力域

| 能力域 | 影响 |
|---|---|
| generation | `POST /api/v1/generation/tasks` 新增可选 `Idempotency-Key` 语义、响应头与幂等记录；不带 key 的既有行为不变；生成主链路内部步骤不删减、不绕过 Harness。 |
| video | queue 模式下的 `video_decompose` 任务可通过新端点取消；既有 `DecomposeTaskRequest.idempotency_key` 语义和拆解响应不变。 |
| events | 新增 `task.canceled` 事件类型；CanvasSync 新增 `canceled` 节点状态映射与订阅。既有事件字段不变。 |
| security | 新增 RBAC 权限 `task:cancel`；新端点强制租户隔离；幂等记录按租户隔离；不新增任何密钥配置。 |
| platform | 新增 `idempotency_record` 表、迁移 011、2 个配置项、审计与指标计数、任务生命周期服务。 |
| prompt / routing / quality / memory / dedup | 无接口或字段变更。幂等重放不重新执行增强/Harness/路由/质量门禁/记忆写入；首次执行仍完整经过既有链路。ProviderRequest、QualityGate.evaluate 必需字段、write_evaluate 既有字段、dedup_relation 既有必需字段保持不变。 |
| aid-studio canvas / generation-node / video-node / memory-panel | **本变更不改 aid-studio 代码，也不改动其现有调用**。后续 generation-node 可在重试时带 `Idempotency-Key`、video-node 可调用取消端点；这些是可选消费方动作，不纳入本次交付。未重做 C 端画布，未恢复登录/租户/配额/充值。 |

## 是否影响既有契约字段、默认 local/mock 路径与 demo

- **既有契约字段**：无破坏性变更。请求体字段与既有响应必需字段均不变；`ProviderRequest` 不变（仍无 `raw_prompt`、`extra="forbid"`）；`QualityGate.evaluate` 必需输出字段、`write_evaluate` 既有字段、`dedup_relation` 必需字段不变。新增的是可选 HTTP Header、新端点、新事件类型、新 RBAC 权限、新表、新配置项。
- **默认 local/mock 路径**：不变且无需任何外部依赖。默认 `MEMORY_GATEWAY_PROFILE=local`、SQLite 自动建表；幂等仅在显式携带 `Idempotency-Key` 时生效；取消示例使用内置 queue 引擎（进程内线程队列，无需 broker）。`MEMORY_GATEWAY_TASK_ENGINE` 默认仍为 `synchronous`，此时同步任务不可取消并显式返回 409，不伪造成功。
- **demo**：`scripts/demo_flows.py` 追加两段演示并保持既有步骤与断言不变。默认 demo 设置下新增的生成幂等回放可直接运行；取消演示使用独立的临时 queue 引擎 app，不依赖真实模型、Redis、Kafka 或网络。

## 兼容性风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 客户端误把 `Idempotency-Key` 用于不同请求 | 返回 `409 idempotency_conflict` | 错误体只含 operation，不回显或持久化请求明文；TTL 到期后可重新使用；文档说明 key 绑定请求指纹。 |
| 并发重试在首次请求完成前到达 | 第二个请求返回 `409 idempotency_in_progress` | 明确错误码并提示用同一 key 稍后重试；绝不并发执行第二次生成。 |
| queue 取消与 Worker 完成竞态 | 可能把 canceled 覆盖为 success/failed/timeout | `QueueTaskEngine` 用 `RLock` 串行化取消与状态写回；完成/异常/超时路径先检查取消标记并丢弃结果；新增并发单测。 |
| 取消不是抢占式中断 | 已发起的 Provider 调用/记忆写入可能继续完成 | 文档明确「取消是状态机层面的 best-effort」；不承诺回滚已发生副作用；不伪造取消成功。 |
| 新增 RBAC 权限 task:cancel | 开启 RBAC 且带 scopes 的旧 API Key 默认没有该权限，取消会 403 | 这是新增写操作的最小权限策略；给需要取消的 key 增加 `task:cancel` 或 `*`；RBAC 默认关闭时本地行为不受影响。 |
| 画布节点新增 status=canceled | 只接受旧枚举的消费方可能不认识 | 属于可选增量；旧任务状态枚举、旧事件不变；消费方应容忍未知状态。 |
| 幂等记录过期清理只在访问时触发 | 过期行可能短期残留，占用存储 | 仅保存指纹、状态与首次响应快照（不新增 raw_prompt 列）；`expires_at` 索引；可按 TTL 手工清理；不影响业务数据完整性。 |
| `idempotency_record` 新增表需 PG 迁移 | 旧部署缺表会导致带 key 的请求 500 | 迁移 011 幂等可重跑；缺表时仅影响带 `Idempotency-Key` 的新请求；可关开关回退；README/迁移说明同步。 |

## 回滚方案

1. **运行时开关回退**：设置 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false`，生成端点立即回到 V1–V4 无幂等行为（忽略该请求头）；不调用 `POST /api/v1/tasks/{task_id}/cancel` 即可回到旧任务生命周期。`idempotency_record` 表可保留不用，无业务读取依赖。
2. **代码回滚**：按变更文件清单回滚 `app/api/v1/generation.py`、`app/api/v1/tasks.py`、`app/application/orchestration/idempotency.py`、`app/application/orchestration/task_lifecycle_service.py`、`app/infrastructure/tasks/queue_engine.py`、`app/application/events/canvas.py`、`app/application/security/rbac.py`、`app/domain/models/events.py`、`app/config/settings.py`、`app/container.py` 及新增测试/文档。旧代码不会读取新表或新列。
3. **数据回滚**：本变更不修改任何既有表列，不做回填。需要彻底清理由 `migrations/011_v5_1_task_idempotency.sql` 的回滚 SQL 执行 `DROP TABLE IF EXISTS idempotency_record;`（仅丢弃幂等缓存，不触碰 task_run、generation_task、memory、event_store）。已被取消的任务保持终态 `canceled`，应通过显式重跑而非数据回滚恢复业务。
4. **灰度建议**：先发布幂等（客户端仅对重试场景带 `Idempotency-Key`）并观察 409 比例；再开放取消端点，优先在 queue 模式启用；同步模式仍返回显式 409。

## 不在本次范围

- 不改 aid-studio 前端/Java 代码；不新增 C 端画布功能；不恢复企业登录/租户/配额/充值。
- 不实现真实 Provider 侧强制中断、不实现分布式幂等存储（Redis/DB 外置）、不引入后台 TTL 清理 Worker。
- 不改 `DecomposeTaskRequest.idempotency_key` 的既有语义（任务级去重与 `idempotent_replay: true` 保持）。
- 不接入真实外部依赖；默认 local/mock 路径不新增必做外部任务。
