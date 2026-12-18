# platform 能力域规格增量（V5-1）

> 本文件是现有能力域 **platform** 的增量规格，不新建重复能力域。基线契约与既有行为见：[docs/v1-contracts.md](../../../../../memory-gateway/docs/v1-contracts.md)、[docs/architecture-overview.md](../../../../../memory-gateway/docs/architecture-overview.md)、[migrations/README.md](../../../../../memory-gateway/migrations/README.md)、[docs/final-delivery-audit.md](../../../../../memory-gateway/docs/final-delivery-audit.md)。
> 规格格式：`## ADDED Requirements` → `### Requirement:` → `#### Scenario:`；所有场景使用 GIVEN/WHEN/THEN。

## ADDED Requirements

### Requirement: 迁移 011 幂等新增幂等记录表且不影响既有数据

新增 `migrations/011_v5_1_task_idempotency.sql` 并在 SQLite `Database.init_schema()` 的 `SCHEMA_SQL` 同步同一张 `idempotency_record` 表；所有新增列必须非空带默认值或可空，不得修改既有表/列。

#### Scenario: 新库初始化与迁移脚本都可重复执行
- GIVEN 空 SQLite 数据目录（或待升级的 PostgreSQL 库）
- WHEN 应用执行 `init_schema()`，以及部署对 PostgreSQL 重复执行 `migrations/011_v5_1_task_idempotency.sql` 两次
- THEN `idempotency_record` 表存在，列 `tenant_id`、`operation`、`idempotency_key`、`request_fingerprint`、`status`（默认 `in_progress`）、`response_json`（可空）、`task_id`（可空）、`created_at`、`completed_at`（可空）、`expires_at` 齐全
- AND 主键为 `(tenant_id, operation, idempotency_key)` 且存在 `expires_at` 索引；重复执行不报错
- AND 迁移不改动 `task_run`、`generation_task`、`memory_item`、`event_store` 等既有表的列或行

#### Scenario: 回滚只移除幂等缓存表
- GIVEN 已应用迁移 011 且库里存在业务任务与记忆数据
- WHEN 执行回滚 `DROP TABLE IF EXISTS idempotency_record;`
- THEN `idempotency_record` 被移除，既有任务、生成、记忆、事件、审计数据完全保留
- AND 迁移 README 记录编号、可空/默认策略与回滚说明；再次执行 011 可重建该表

#### Scenario: 迁移不要求默认 local/mock 路径接入外部依赖
- GIVEN 默认 `MEMORY_GATEWAY_PROFILE=local` 且未配置 PostgreSQL/Redis/Kafka/真实模型密钥
- WHEN 按 README 启动或运行 pytest/demo
- THEN 应用自动创建 SQLite `idempotency_record` 表，全部 V5-1 测试与 demo 通过，不新增外部服务启动要求
- AND PostgreSQL 迁移 011 仅为部署可选路径，缺失真实 PG 时新功能仍在 SQLite local 可用

### Requirement: 新能力端点必须完成契约登记并保持文档同步

`POST /api/v1/tasks/{task_id}/cancel` 与 `POST /api/v1/generation/tasks` 的 `Idempotency-Key` 增量必须登记在 `docs/v1-contracts.md`，并同步 `docs/architecture-overview.md`、`README.md`、`.env.example`、`migrations/README.md`。契约测试必须能反向发现漏登记的路由。

#### Scenario: OpenAPI 路由在文档中有登记
- GIVEN 应用注册完成，`app.openapi()` 包含 `POST /api/v1/tasks/{task_id}/cancel`
- WHEN 运行 `tests/contract/test_v5_1_contracts.py` 与既有 `test_v4_contract_registration.py`
- THEN 新路径及既有全部 `/api/v1/*` 路径都能在 `docs/*.md`/`README.md` 中找到登记，测试通过
- AND `docs/v1-contracts.md` 第 17 节写明请求头、409 错误码、响应字段、权限 `task:cancel`、事件 `task.canceled` 与幂等记录

#### Scenario: 文档同步项齐全且可检查
- GIVEN 变更完成后检查文档
- WHEN 搜索四个文档与迁移说明
- THEN `docs/v1-contracts.md`、`docs/architecture-overview.md`、`README.md`、`.env.example`、`migrations/README.md` 均包含 V5-1 的对应更新
- AND `.env.example` 列出 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=true` 与 `MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS=24`（无任何新增密钥项）

#### Scenario: 审计与指标可观测且不泄露敏感信息
- GIVEN 执行一次带 `Idempotency-Key` 的生成、一次重放、一次冲突、一次队列任务取消
- WHEN 查询 `audit_log` 与 `/metrics`
- THEN 可观察到 `idempotency.replay`、`idempotency.conflict`、`task.canceled`（及有必要的 `idempotency.in_progress`）审计/计数
- AND 这些审计/计数不包含 raw_prompt、API Key、令牌或签名等敏感值

#### Scenario: demo 与既有测试全量回归通过
- GIVEN 完成实现后的默认 local/mock 仓库
- WHEN 运行 `pytest -q` 与 `python scripts/demo_flows.py`
- THEN 原有测试与 demo 全部通过，V5-1 新增 demo 步骤实际展示幂等回放与 queue 任务取消
- AND 未改变 `ProviderRequest` 字段集合（无 `raw_prompt`，`extra="forbid"`）、`QualityGate.evaluate` 必需字段、`write_evaluate` 既有字段、`dedup_relation` 既有必需字段
