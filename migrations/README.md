# Migrations

本目录保存 heart 的 **PostgreSQL 增量迁移**。SQLite 是默认 local 路径，不执行这里的 SQL 文件：其 schema 由 `app/infrastructure/persistence/database.py` 的 `SCHEMA_SQL` 与 `Database.init_schema()` 的 `_ensure_columns` 增量同步。

## 推荐执行方式（V5-2 迁移执行器）

在 `heart/` 目录、安装可选依赖 `pip install -e "[v2_3]"` 并设置 `MEMORY_GATEWAY_DB_URL` 后执行：

```powershell
.\.venv\Scripts\python.exe scripts\migrate_postgres.py
# 等价：--url postgresql://...（不输出连接串）
```

执行器位于 `app/infrastructure/persistence/migrations.py`：按三位编号顺序读取 001–012，在单个事务内只执行 `schema_migration` 尚未记录的版本，每个成功版本都记录到 `schema_migration`；重复运行第二次返回 `applied=[]`、`skipped` 为全部 12 个版本。新库会先执行 001 建立 `schema_migration`（001 也会计入 applied）；旧库只有 001/003/004/005 记录时会补跑并记录 002/006–011。任何已执行 SQL 失败都会回滚当前事务，不写入伪成功版本。

`PostgresDatabase.init_schema()` 在应用启动时只自动执行 001 基线，不会自动执行 002–011；生产/真实 PG 部署**必须先运行上面的迁移执行器**。`PgVectorStore.init_schema()` 的 002 兼容路径保留，但推荐由迁移器统一执行并记录版本。

## 默认 local（SQLite）

- 默认 `MEMORY_GATEWAY_PROFILE=local`、`MEMORY_GATEWAY_DB_URL=`（空）：使用 SQLite，`init_schema()` 自动创建全量表/索引；已有 SQLite 文件通过可重复的 `CREATE TABLE IF NOT EXISTS` 与 `_ensure_columns` 兼容补列。
- SQLite 为本地开发/测试路径；生产持久化与 pgvector 见下文。

## PostgreSQL 迁移清单（001–028）

所有迁移均只做加法、使用 `IF NOT EXISTS` / 可重复执行；新增列可空或带非空默认值，不改名/不删除既有必需列。执行前备份；回滚只针对本次新增对象（或恢复备份），不得回滚 V1 既有数据。

| 编号 | 文件 | 内容 / 可空与默认策略 | 应用方式 |
|---|---|---|---|
| 001 | `001_v2_3_postgres.sql` | V1 核心表 PostgreSQL DDL（`CREATE TABLE IF NOT EXISTS` + 只增列）；无破坏性变更。 | `PostgresDatabase.init_schema()` 在设置 `MEMORY_GATEWAY_DB_URL` 时自动执行。 |
| 002 | `002_v2_3_pgvector.sql` | 可选 pgvector 扩展与 `vector_index.embedding` 列。 | 迁移执行器（记录 `002_v2_3_pgvector`）；`PgVectorStore.init_schema()` 仍有兼容路径。 |
| 003 | `003_v2_4_quality_review.sql` | `dedup_relation.human_review_required`，默认 0。 | 迁移执行器按序执行（下同）。 |
| 004 | `004_v3_memory_intelligence.sql` | `memory_item.confidence`（可空）与时序索引。 | 部署迁移器。 |
| 005 | `005_v3_2_routing_harness.sql` | 版本化 Harness、生成路由/配额快照相关列（新增列可空或带默认）与 `model_usage` 配额表。 | 部署迁移器。 |
| 006 | `006_v3_4_eval_feedback_shadow.sql` | 离线评估、校准、人工复核、影子评估表；默认值/可空。 | 部署迁移器。 |
| 007 | `007_v4_1_tenant_security_billing.sql` | `api_key` 表；`model_usage` 追加 `canvas_id`/`harness_version`/`task_id`（可空）与 `currency`（默认 `USD`）。 | 部署迁移器。 |
| 008 | `008_v4_2_events_webhooks_canvas.sql` | `event_store`、`event_consumer_receipt`、`event_dlq`、`webhook_subscription`、`event_delivery`、`canvas_node_status`（默认/可空）。 | 部署迁移器。 |
| 009 | `009_v4_3_compliance_security.sql` | `aigc_provenance`、`compliance_deletion_request`、`data_retention_run`（默认/可空）。 | 部署迁移器。 |
| 010 | `010_v4_4_policy_storage_graph.sql` | `policy_version`/`policy_activation`、`storage_archive`/`storage_tiering_run`、`kg_entity`/`kg_relation`，以及 5 张受控表的 `storage_tier` 默认 `hot` 列。 | 部署迁移器。 |
| 011 | `011_v5_1_task_idempotency.sql` | 新增 `idempotency_record`（`status` 默认 `in_progress`；`response_json`/`task_id`/`completed_at` 可空；主键 `tenant_id+operation+idempotency_key`）与 `expires_at` 索引；不改既有表。 | 部署迁移器；回滚见下。 |
| 012 | `012_v5_3_durable_task_queue.sql` | 新增 `task_queue_job` 持久任务队列（`state`、`attempts`、`max_attempts`、`available_at`、`lease_owner`、`lease_expires_at`、`last_error` 等，均可空或有默认）及 claim 索引；不改既有表。 | 迁移执行器；`task_engine=durable` 使用。 |
| 013 | `013_drop_legacy_api_key.sql` | 删除已退休 V4-1 API Key 鉴权遗留的 `api_key` 表及索引；不触碰业务数据。 | 迁移执行器。 |
| 014 | `014_oidc_login_state.sql` | 新增 `oidc_login_state` 表及过期索引，用于多实例共享、单次消费的 OIDC 登录 state。 | 迁移执行器；生产部署必须执行，SQLite 自动建表。 |
| 015 | `015_outbox_message.sql` | 新增 `outbox_message` 事务 Outbox 表、幂等唯一索引与租约 claim 索引。 | 迁移执行器；SQLite 自动建表。 |
| 016 | `016_model_usage_cost_amount.sql` | `model_usage` 追加 `cost_amount`（非空默认 0），记录按归一化价目和真实 usage 计算的成本。 | 迁移执行器；SQLite `_ensure_columns` 自动补列。 |
| 017 | `017_quota_reservations.sql` | 新增 `quota_limit`（租户/项目级额度覆盖）和 `quota_reservation`（原子预留/结算/释放）表及活跃预留索引。 | 迁移执行器；SQLite 自动建表。 |
| 018 | `018_scheduled_job.sql` | 新增通用调度任务表 `scheduled_job`（间隔/单次、租约、重试）及到期索引。 | 迁移执行器；SQLite 自动建表。 |
| 019 | `019_event_delivery_leases.sql` | `event_delivery` 追加 `lease_owner`、`lease_expires_at`，用于多实例 Webhook 投递租约防重复。 | 迁移执行器；SQLite `_ensure_columns` 自动补列。 |
| 020 | `020_provider_credential_references.sql` | 新增 `provider_credential` 表（env_name 主键、provider、secret_reference、status、version、rotated_at）及 `(provider,status)` 索引；只保存 KMS 引用，不保存密钥值。 | 迁移执行器；SQLite 自动建表与建索引。 |
| 021 | `021_alert_notification.sql` | 新增 `alert_notification` 表，持久化告警指纹、通知状态、重试次数/退避时间与最近错误，用于冷却和恢复通知。 | 迁移执行器；SQLite 自动建表。 |
| 022 | `022_circuit_breaker_state.sql` | 新增 `circuit_breaker_state` 表（breaker_key 主键、状态、失败/成功计数、打开/最近失败/成功时间戳与原因），供多实例共享熔断状态。 | 迁移执行器；SQLite 自动建表；仅 `MEMORY_GATEWAY_CIRCUIT_BREAKER_SHARED_STATE=true` 时读写。 |
| 023 | `023_generation_pending.sql` | 新增 `generation_pending` 表（task_id 主键、tenant_id、provider、provider_task_id、state_json、callback_event_id、poll_attempts、时间戳）及 `(provider,provider_task_id)` 索引，保存延迟轮询的续跑上下文，供回调唤醒与丢失回调后的轮询补偿使用。 | 迁移执行器；SQLite 自动建表；durable 任务引擎的异步 Provider 生成路径使用。 |
| 024 | `024_model_registry_admin.sql` | 新增 `model_registry_override` 表（route_key 主键、payload JSONB、revision、status、enabled、source、created_by/updated_by、created_at/updated_at）及 `(status,enabled)` 索引，保存管理端模型注册表覆盖记录；configs/models 文件基线不被改写。 | 迁移执行器；SQLite 自动建表；admin 模型注册表写接口使用。 |
| 025 | `025_model_registry_change_log.sql` | 新增 `model_registry_change_log`（seq 主键、version、previous_version、route_key、change、changed_at、reason）与 `(version,seq)` 索引，以及 `model_registry_change_state`（route_key 主键、digest）；保存模型注册表版本变更日志（含 removed tombstone）与最后记录状态摘要，供 `GET /api/v1/models/registry?since=<version>` 增量同步。 | 迁移执行器；SQLite 自动建表；`ModelRegistryStore` 每次 reload/刷新写日志与 state；不修改既有表数据。 |
| 026 | `026_model_registry_change.sql` | 新增 `model_registry_change`（revision 自增主键、route_key、change_type、previous_revision、changed_at、actor、source、detail_json）与 `(route_key,revision)` 索引；保存整数 `registry_revision` 兼容层的管理端与 reload 变更日志。 | 迁移执行器；SQLite 自动建表；`ModelRegistryStore` 写入；不修改既有表数据。 |
| 027 | `027_oidc_logout_session.sql` | 新增 `oidc_logout_session`（session_id 主键、id_token、expires_at、created_at）及过期索引；服务端保存 BrainID OIDC 登录得到的 id_token 供 RP-initiated logout 使用，不写入 Cookie 或日志。 | 迁移执行器；SQLite 自动建表；未执行迁移前 Heart 会在登出时降级为无 `id_token_hint` 的 BrainID `/connect/logout`。 |
| 028 | `028_oidc_logout_revocation.sql` | 新增 `oidc_logout_revocation`（kind/value 复合主键、revoked_before、expires_at、created_at）及过期索引；持久化 BrainID back-channel logout 的 sid 撤销与 sub+签发时间兜底撤销，供 `verify_session` 拒绝已撤销会话。 | 迁移执行器；SQLite 自动建表；未执行迁移前 Heart 无法持久化 back-channel 撤销记录。 |

### 011 回滚

```sql
DROP INDEX IF EXISTS idx_idempotency_record_expires_at;
DROP TABLE IF EXISTS idempotency_record;
```

仅丢弃幂等缓存（不影响 task_run、generation_task、memory_item、event_store、audit_log）。再次执行 011 可重建该表；运行 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false` 可在不删表的情况下回退生成幂等行为。

### 012 回滚

```sql
DROP INDEX IF EXISTS idx_task_queue_job_claim;
DROP TABLE IF EXISTS task_queue_job;
-- 如需移出版本记录：DELETE FROM schema_migration WHERE version = '012_v5_3_durable_task_queue';
```

仅丢弃任务队列元数据，不影响 task_run、segment、memory_item、event_store、audit_log 等既有业务数据。回滚前应把 `MEMORY_GATEWAY_TASK_ENGINE` 切回 `synchronous` 或 `queue`；再次执行 012 可重建队列表。

## PostgreSQL 兼容性与可选集成测试补跑

- `MEMORY_GATEWAY_DB_URL` 为空时必须继续使用 SQLite（默认 local/mock 一键运行）；设置后 `PostgresDatabase` 在持久层翻译既有 SQLite 形态 SQL（占位符、`INSERT OR IGNORE/REPLACE`、`datetime('now')`、`rowid`、`user` 保留字等），业务仓储无需改 SQL。
- 连接/依赖（psycopg）不可用时回退 SQLite，并在 `/health.backends.database` 与 `backend.degraded` 审计中显式 `degraded=true` 与脱敏原因；不得把 SQLite 回退报告为 PostgreSQL 成功。
- **真实 PostgreSQL/pgvector 验证**：设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后运行 `pytest -o addopts='' -q tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py`。未设置时相关用例按 `skipif` 跳过（本地保持绿灯）；**上线/发布前必须在 PostgreSQL 环境补跑并在交付记录标注结果**，未补跑属于发布阻断项；仅 SQL 翻译单测不能替代真实 PG 验证。已在本机临时 `pgvector/pgvector:pg17` 容器补跑，结果见 [`docs/v5-2-production-readiness.md`](../docs/v5-2-production-readiness.md)。
- 迁移 001–012 全部执行后，应核对 `schema_migration`、`vector_index.embedding`（启用 pgvector 时）、`idempotency_record`、`task_queue_job` 等对象存在；`/health` 应显示 database 后端 `effective=postgresql` 且无预期外 degraded。
- pgvector 为可选生产向量后端（需 PostgreSQL 且 `MEMORY_GATEWAY_VECTOR_BACKEND=pgvector`）；`Qdrant` 是另一个可选适配器，不是默认依赖；两者失败都回退本地 `sqlite` 并显式 degraded。迁移前先备份，并按生产 checklist 演练 PITR/恢复。

### 013 回滚

```sql
-- 回滚不会恢复 API Key 功能；仅保留历史数据时需从备份恢复 api_key 表。
-- 当前代码已无 API Key 鉴权/管理入口，不建议回滚该迁移。
```

### 024 回滚

```sql
DROP INDEX IF EXISTS idx_model_registry_override_status;
DROP TABLE IF EXISTS model_registry_override;
DELETE FROM schema_migration WHERE version = '024_model_registry_admin';
```

仅丢弃管理端模型注册表覆盖；`configs/models/*.json` 文件基线不受影响。再次执行 024 可重建该表。

### 025 回滚

```sql
DROP INDEX IF EXISTS idx_model_registry_change_log_version;
DROP TABLE IF EXISTS model_registry_change_log;
DROP TABLE IF EXISTS model_registry_change_state;
DELETE FROM schema_migration WHERE version = '025_model_registry_change_log';
```

仅丢弃增量同步日志与最后状态摘要，不影响 `model_registry_override`、模型注册表基线或业务数据；回滚后重启会在下次加载时自动重新 bootstrap 当前状态（旧客户端持有的历史 `since` 将得到 410 并回退全量）。回滚前须同时把 Heart 应用退回不支持 `since` 的版本（否则缺表导致 registry 刷新失败）。

### 026 回滚

```sql
DROP INDEX IF EXISTS idx_model_registry_change_route_revision;
DROP TABLE IF EXISTS model_registry_change;
DELETE FROM schema_migration WHERE version = '026_model_registry_change';
```

仅丢弃整数 `registry_revision` 兼容层日志；`model_registry_change_log`、`model_registry_change_state`、`model_registry_override` 与模型注册表基线不受影响。回滚前须同时把 Heart 应用退回不写 026 表的版本。

### 027 回滚

```sql
DROP INDEX IF EXISTS idx_oidc_logout_session_expires_at;
DROP TABLE IF EXISTS oidc_logout_session;
DELETE FROM schema_migration WHERE version = '027_oidc_logout_session';
```

仅丢弃服务端 OIDC 登出 id_token 记录（均为短期会话数据）；回滚后登出响应降级为 BrainID `/connect/logout`（不带 `id_token_hint`），已登录的 Heart 会话 cookie 仍会被清除。回滚前须同时把 Heart 应用退回不写 027 表的版本。

### 028 回滚

```sql
DROP INDEX IF EXISTS idx_oidc_logout_revocation_expires_at;
DROP TABLE IF EXISTS oidc_logout_revocation;
DELETE FROM schema_migration WHERE version = '028_oidc_logout_revocation';
```

仅丢弃持久化的 back-channel logout 撤销记录；回滚期间已撤销会话的拒绝能力会失效，需同时把 Heart 应用退回不支持 back-channel 撤销的版本。再次执行 028 可重建表。
