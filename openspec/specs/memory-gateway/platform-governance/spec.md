# platform-governance 能力域规格

## Purpose

定义平台级配置默认值、SQLite/PostgreSQL 数据与迁移、健康/指标/审计、策略引擎、冷热分层、跨模态与知识图谱占位、生产运维基线与契约文档登记等治理能力，确保默认 local/mock 一键可用、迁移可回滚、扩展由策略/配置显式驱动且不破坏既有契约。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 各节可选增量、[docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md)、[migrations/README.md](../../../../memory-gateway/migrations/README.md)、[final-delivery-audit.md](../../../../memory-gateway/docs/final-delivery-audit.md)。相关能力域：全部（横切治理）。

## Requirements

### Requirement: 配置默认值必须保持 local/mock 可运行且与 .env.example 一致

默认 `MEMORY_GATEWAY_PROFILE=local` MUST 使用 SQLite、`LocalMemoryBackend`、`SqliteVectorStore`（默认 `MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`）、`LocalObjectStore`、`MockProvider`、`synchronous` 任务引擎、mock 媒体节点与 rule/mock 质量评估，不需外网、真实依赖或密钥。所有新增配置 MUST 在 `app/config/settings.py` 有默认值并在 `.env.example` 登记（全名 `MEMORY_GATEWAY_*` 或既有第三方约定名）；不得静默修改既有默认值。

#### Scenario: 空环境按默认值可启动并完成 demo
- GIVEN 未设置任何 `MEMORY_GATEWAY_*` 环境变量（仅使用代码默认值与仓库自带 local 配置）
- WHEN 启动 app 并运行 `scripts/demo_flows.py`
- THEN 使用本地 SQLite 与 Mock/规则完成全部 demo 步骤并退出 0，不访问外网、不要求外部依赖或密钥

#### Scenario: 新增配置默认值与文档一致
- GIVEN 检查 `Settings` 默认值和 `.env.example`
- WHEN 读取 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED`、`MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS` 等新变量
- THEN 默认值与 `.env.example` 一致（如 true / 24），未设置时行为保持默认；文档不以省略前缀的简写指代环境变量

#### Scenario: 显式真实后端失败回退且显式 degraded
- GIVEN 设置了不可用的 `MEMORY_GATEWAY_DB_URL`、Mem0、Redis、S3 或外部向量后端
- WHEN 应用启动或使用该后端
- THEN 回退对应的本地/mock 路径，并在 `/health.backends`、启动审计 `backend.degraded` 中给出 `degraded=true` 与脱敏 reason，不阻塞默认 API 服务

### Requirement: 数据库迁移必须只增不减、可重复、可回滚并同步 SQLite

PostgreSQL 迁移 MUST 使用 `migrations/NNN_<version>_<topic>.sql` 三位递增编号（当前 001–012（V5-3 追加 012 durable 队列））；MUST 使用 `CREATE TABLE IF NOT EXISTS`/`ADD COLUMN IF NOT EXISTS` 等可重复语句；新增列 MUST 可空或带默认值，不得删除/重命名/改类型既有必需列。SQLite 必须在 `app/infrastructure/persistence/database.py` 的 `SCHEMA_SQL`/`_ensure_columns` 同步。新增迁移 MUST 在 `migrations/README.md` 写明用途、可空/默认策略与回滚说明；PostgreSQL 可选集成测试由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制，未设置时 skipif，上线前必须补跑。

#### Scenario: SQLite 新库与既有库均自动包含最新表/列
- GIVEN 空 SQLite 数据目录或既有 V1–V4 SQLite 文件
- WHEN 应用执行 `Database.init_schema()`
- THEN 自动包含 `idempotency_record` 等当前全部表与 `_ensure_columns` 的兼容列（如 `storage_tier` 默认 hot、`model_usage.currency` 默认 USD），既有行可读
- AND 既有 V1–V4 契约/数据契约测试通过

#### Scenario: PostgreSQL 迁移 001–011 可重复执行
- GIVEN PostgreSQL + pgvector 目标库（或迁移 SQL 静态校验）
- WHEN 部署按 migrations/README.md 顺序执行 001–011 并可重复执行
- THEN 全部迁移幂等成功，`idempotency_record`（主键 tenant_id+operation+idempotency_key、status 默认 in_progress、response_json/task_id/completed_at 可空、expires_at 索引）等表/列存在，既有表列不丢失
- AND 回滚 011 的 `DROP TABLE IF EXISTS idempotency_record;` 仅丢弃幂等缓存，不触碰任务/记忆/事件/审计数据

#### Scenario: PG 可选集成测试未跑时必须记录阻断项
- GIVEN 本地未设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL`
- WHEN 运行 `pytest -q`
- THEN PG 集成用例按 skipif 跳过并标注原因，不伪装为已通过；交付记录 MUST 记为待补跑（上线阻断项）

### Requirement: /health、/metrics 与审计必须可排障、可租户隔离且不泄露密钥

网关 MUST 提供 `GET /health` 与 `GET /metrics`：`/health` MUST 返回 `status`、`version`、`tables`、`degraded`、`backends`（每项含 requested/effective/degraded/reason）、`metrics` 等既有字段；`/metrics` MUST 包含计数/耗时/任务/质量/去重/降级/事件/策略/存储/KG/计费/密钥等既有分区及新增 `idempotency.*`/`task.canceled` 计数。审计 MUST 以 `trace_id` 串联、按租户隔离查询，detail MUST 脱敏且不含 raw_prompt/密钥。

#### Scenario: 默认 local 健康状态与指标可读
- GIVEN 默认 local 配置启动 app
- WHEN 调用 `GET /health` 与 `GET /metrics`
- THEN 返回 200，`backends` 包含 database/vector_store/memory/object_store 等状态，local 有效后端不为性能降级；`metrics` 的 `counters` 含任务/质量等计数

#### Scenario: 真实依赖缺失时 /health degraded 带脱敏原因
- GIVEN 配置了缺配置/缺依赖的 broker、KMS、vote/knowledge graph、virus scan 等可选组件
- WHEN 调用 `GET /health`
- THEN 对应 `backends.<name>` 为 `degraded=true` 且有脱敏 reason，`degraded` 总体为 true；`audit_log` 有 `backend.degraded` 事件且不含连接串/密钥

#### Scenario: 审计查询按任务/租户隔离且不含敏感原文
- GIVEN 租户 A 的任务已产生审计
- WHEN 租户 A 查询 `GET /api/v1/tasks/{task_id}/audit`，租户 B 查询同一任务
- THEN A 获得 `task_id`、`trace_id`、`events`，B 返回 404；审计 detail 不含 raw_prompt 明文、API Key、Token 或签名密钥

### Requirement: 策略引擎必须支持版本化、校验、dry-run、显式激活与回滚

`MEMORY_GATEWAY_POLICY_ENGINE_ENABLED=true` 默认从 `configs/policies/*.json`（或 YAML）读取版本化策略（quality/dedup/memory/safety/quota）；目录缺失/文件损坏/校验失败 MUST 回退内置默认并显式 degraded。网关 MUST 提供 `GET /api/v1/policies`、`GET /api/v1/policies/{name}`、`POST /api/v1/policies/{name}/validate`、`POST /api/v1/policies/{name}/activate`、`POST /api/v1/policies/{name}/rollback`：validate 只评估（含 `changed_fields`/`would_change`），activate/rollback 必须显式；租户覆盖按租户隔离，全局覆盖仅 admin 可操作；全部受 `policies:read/manage` RBAC 与审计。

#### Scenario: 默认策略可查询且 dry-run 不改变行为
- GIVEN 默认 local 配置与 `configs/policies` 文件
- WHEN 调用 `GET /api/v1/policies` 与 `POST /api/v1/policies/dedup/validate`
- THEN 返回策略版本/状态与校验结果，validate 仅返回差异评估，不修改激活版本或运行中阈值

#### Scenario: 显式激活/回滚与权限拒绝
- GIVEN 具备 `policies:manage` 的 admin 或 editor
- WHEN 调用 activate/rollback；或 editor 尝试全局激活；或租户 A 尝试激活租户 B 的覆盖
- THEN admin 的合法操作成功并写 `policy_activation`/审计，后续读取生效；editor 全局激活/跨租户返回 403，租户策略只影响本租户

#### Scenario: 坏策略文件不阻塞启动
- GIVEN `configs/policies/quality.json` 损坏或缺失
- WHEN 应用启动/读取策略
- THEN 回退内置默认策略，`/health.backends.policies` 记录 degraded 与脱敏原因，默认生成/去重仍可运行

### Requirement: 冷热分层必须默认关闭、dry-run 安全且失败不丢数据

`MEMORY_GATEWAY_STORAGE_TIERING_ENABLED=false` 默认关闭。开启后 `POST /api/v1/storage/tiering/run` 默认 `dry_run=true` 仅返回候选计数；显式执行时 MUST 先把完整行快照写入 `storage_archive`（`archive_uri` 可用 `MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX` 或默认 `archive://`），成功后才把受控表（task_run/audit_log/event_store/artifact/generation_task）的 `storage_tier` 标为 `cold`；归档失败 MUST 逐条记录 errors、返回 degraded 且原行保持 hot 可查；`GET /api/v1/storage/tiering/status` 可查；操作需 `storage:read/manage` 与租户隔离。

#### Scenario: dry-run 与正常归档
- GIVEN 分层开启且存在超过 `MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS` 的旧任务
- WHEN 调用 run 且 `dry_run=true`，再显式 `dry_run=false` 执行
- THEN dry-run 返回候选数且不改行；显式执行后 `storage_archive` 有快照、成功行 `storage_tier=cold`，仍有冷数据可经既有 API 查询

#### Scenario: 归档失败不丢数据
- GIVEN 归档写入抛错
- WHEN run 执行
- THEN run 状态为 degraded 且 errors 记录失败，原 `task_run` 仍为 hot 且 archive 表无对应记录，不出现删除或伪成功

#### Scenario: 默认关闭或未授权不产生副作用
- GIVEN 默认配置或调用方无 storage 权限
- WHEN 调用 tiering 端点
- THEN 默认关闭/无权限时返回明确状态（空/403），不修改任何 `storage_tier` 或归档表

### Requirement: 跨模态与知识图谱扩展必须显式开关并标明占位边界

`MEMORY_GATEWAY_MULTIMODAL_ENABLED=false`、`MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED=false` 默认关闭。开启后 MUST 允许既有文档定义的 `image/audio/video/document/entity/relation_memory` 类型与 asset/modality metadata，并按实体/关系过滤召回；KG 默认使用本地 `kg_entity`/`kg_relation` 表并提供 `POST /api/v1/knowledge-graph/entities`、`POST /api/v1/knowledge-graph/relations`、`GET /api/v1/knowledge-graph/search`，受 `knowledge_graph:read/manage` 与租户隔离；graphiti/neo4j MUST 为可选懒加载，缺配置/依赖回退 local 并显式 degraded；它们当前为类型/元数据与本地表占位，不得宣称已实现真实跨模态向量模型或大规模图算法。

#### Scenario: 默认关闭保持既有类型与召回
- GIVEN 默认关闭多模态/KG 开关
- WHEN 写入/检索既有 memory_type 或访问 KG 端点
- THEN 既有 memory 类型行为不变；KG 端点按既有实现返回未启用/空状态或明确错误，不新增未授权数据

#### Scenario: 开启本地 KG 占位可用
- GIVEN `MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED=true`、backend=local、有权限的调用方
- WHEN 创建实体/关系并查询 `GET /api/v1/knowledge-graph/search`
- THEN 返回既有结构并经本地表保存、按租户隔离；`GET /health.backends.knowledge_graph` 反映 local 状态，跨租户查询不可见

#### Scenario: 可选图数据库缺失显式回退
- GIVEN `MEMORY_GATEWAY_KNOWLEDGE_GRAPH_BACKEND=neo4j`（或 graphiti）但 URL/依赖缺失
- WHEN 写入或搜索
- THEN 回退 local 表并显式 `degraded=true` 与脱敏 reason，不伪造图数据库写入成功

### Requirement: 生产部署与契约登记门禁必须可执行可追溯

发布候选 MUST 通过 `pytest -q`（含 contract 与 architecture）、`scripts/demo_flows.py`；MUST 按 [final-delivery-audit.md](../../../../memory-gateway/docs/final-delivery-audit.md) 检查表完成生产安全基线（PROFILE 非 local、AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS strict 开启、URL localhost 关闭）、PostgreSQL+pgvector 迁移 001–011 与真实 PG 测试补跑、备份恢复与多可用区检查。任何新增 `/api/v1/*` 路由 MUST 在 `docs/v1-contracts.md` 登记并由 `tests/contract/test_v4_contract_registration.py`（及 V5-1 契约测试）反向校验；既有可变部署/区域/密钥只来自环境变量，文档不得给出失效路径。

#### Scenario: 发布前默认门禁全绿
- GIVEN 完成变更后的仓库与 `.venv`
- WHEN 执行 `pytest -q` 与 `scripts/demo_flows.py`
- THEN pytest 退出 0 且至少包含 contract、architecture 测试；demo 退出 0；没有新增 fail

#### Scenario: 新端点未登记契约时门禁失败
- GIVEN 新增了一个未写入 `docs/*.md` 或 README 的 `/api/v1/*` 路由
- WHEN 运行 `tests/contract/test_v4_contract_registration.py`
- THEN 测试以 `undocumented API v1 routes` 失败，阻止合并

#### Scenario: 生产依赖缺失必须记录为待补跑而非假通过
- GIVEN 没有 PostgreSQL/真实 Vault/ClamAV 等环境
- WHEN 按 checklist 发布候选
- THEN 相应可选 PG 集成测试显示 skip 并记录发布前阻断项/真实依赖验收项；不得将 skip 报告为通过，也不得为了本地绿灯把真实依赖设为默认必选

### Requirement: PostgreSQL 迁移必须由可重复执行器补齐 001–011 的版本记录

memory-gateway MUST 提供可重复执行的 PostgreSQL 迁移执行器与 CLI：按版本顺序执行 `migrations/001`–`011`，每个成功执行的迁移 MUST 在 `schema_migration` 留下恰好一个版本记录；重复执行 MUST 只跳过已记录版本，不报错、不重复修改数据。失败 MUST 回滚当前迁移且不得把失败版本写为已应用。

#### Scenario: 空白 PostgreSQL 库应用全部迁移
- GIVEN 一个全新的 PostgreSQL + pgvector 空库，未设置 MEMORY_GATEWAY_TEST_POSTGRES_URL 之外的外部依赖
- WHEN 调用迁移执行器或 `scripts/migrate_postgres.py`
- THEN 001–011 全部成功，`schema_migration` 包含 11 个文件 stem 版本（含 002、006–011），`idempotency_record`、`vector_index.embedding` 等对象存在
- AND 业务表数量与 SQLite schema 的 45 张业务表一致（另有 schema_migration 元表）

#### Scenario: 重复执行与部分已记录版本不报错
- GIVEN `schema_migration` 已存在且包含 001/003/004/005（旧部署手工执行后遗留的常见状态）
- WHEN 再次调用迁移执行器
- THEN 仅补跑缺少记录的 002、006–011 文件并记录对应版本，已存在数据的既有表/行不变
- AND 第三次调用返回 applied 为空、skipped 为全部 11 个版本

#### Scenario: 未安装可选依赖或未配置 PG 时 local 路径不受影响
- GIVEN 默认 local profile、`MEMORY_GATEWAY_DB_URL` 为空且未安装 `psycopg`
- WHEN 启动应用并运行本地测试
- THEN 不 import/连接 PostgreSQL，SQLite 路径与既有测试保持通过
- AND 若显式运行迁移 CLI 而没有 `psycopg`，CLI 以清晰错误退出非 0，不伪造迁移成功

### Requirement: production profile 启动前必须执行安全基线 preflight 并 fail-closed

当 `MEMORY_GATEWAY_PROFILE` 规范化为 `production` 或 `prod` 时，`create_app()` MUST 在 `build_container()` 之前执行配置 preflight；存在阻塞项 MUST 抛出异常且不得创建数据库文件/注册路由。preflight 报告 MUST 只包含稳定 error/warning code 与脱敏说明，不得包含密钥、连接串值或业务原文。默认 local/development/test profile MUST 不受影响。

#### Scenario: 默认不安全的 production 配置被拒绝启动
- GIVEN `profile=production` 但 AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/限流/KMS strict 关闭、db_url 为空或向量仍为 sqlite
- WHEN 调用 `create_app(settings)`
- THEN 抛出 `RuntimeError`（包含 `production preflight failed` 与 errors 的 code 列表），不调用 `build_container()`，也不创建数据目录/数据库文件
- AND preflight 报告包含对应 `auth_disabled`、`rbac_disabled`、`api_key_auth_disabled`、`kms_strict_disabled`、`database_not_postgresql` 等错误 code

#### Scenario: 满足基线的 production 配置通过且告警不阻止启动
- GIVEN profile=production，db_url 为 PostgreSQL DSN、vector_backend=pgvector、AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/限流/KMS strict 与 URL guard 全部开启且 KMS env pepper 已设置；provider 仍是 mock
- WHEN 运行 preflight 并创建 app
- THEN report.ok 为 true，errors 为空，mock_provider 仅作为 warning 出现；create_app 正常进入容器装配
- AND CLI `scripts/production_preflight.py` 以退出码 0 输出 JSON 报告

#### Scenario: 默认 local 和 CLI 失败路径
- GIVEN `profile=local` 的普通开发配置
- WHEN `create_app(settings)` 启动并运行现有用例
- THEN 不执行 production preflight，不新增任何启动前置条件，全部既有测试与 demo 通过
- AND 若显式将 profile 设为 production 且存在任一 error，CLI 以退出码 1 退出，stdout 为可机器解析的 `{ok, profile, errors, warnings}` JSON

#### Scenario: preflight 输出不泄露密钥
- GIVEN 环境中设置了 PostgreSQL URL、KMS token、API Key pepper 等敏感值
- WHEN preflight 生成 errors/warnings 和 CLI 输出
- THEN 输出只含 code、message、profile、ok，不对 env 值或连接串进行回显（检查断言不含 DSN 片段、token、pepper 原值）

### Requirement: 真实 PostgreSQL/pgvector 验收必须覆盖迁移执行器和网关核心 API

仓库 MUST 提供由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制的真实 PG/pgvector 集成测试：设置变量时迁移执行器与网关最小主链路（健康检查、记忆写/查、生成、视频登记/拆解）MUST 在 PostgreSQL + pgvector 上通过；未设置时 MUST 按 skipif 跳过并保持本地绿灯，不得把 skip 记为真实依赖已通过。

#### Scenario: 设置测试 URL 时真实依赖路径通过
- GIVEN 可用的 PostgreSQL + pgvector 数据库，且安装了 `psycopg`
- WHEN 设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 并运行 `pytest -q tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py`
- THEN 所有用例 passed；迁移器记录 11 个版本，`/health` 中 database effective=postgresql、vector_store effective=pgvector 且总体无新增 degraded，生成/记忆/视频请求成功

#### Scenario: 未设置测试 URL 时明确 skip
- GIVEN 未设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL`
- WHEN 运行默认 `pytest -q`
- THEN 真实 PG 测试按 skipif 跳过并在原因中说明所需环境变量，本地测试继续通过，不伪造 PG 验收结果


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

### Requirement: 必须提供既有 JSON 兼容的 Prometheus 指标导出与告警快照

memory-gateway MUST 保持 `GET /metrics` 默认 JSON 及 `/health` 既有字段不变，并在 `/metrics?format=prometheus|prom` 输出合规 Prometheus 文本（HELP/TYPE、label 转义），同时提供只读 `GET /alerts` JSON 快照（与 `/metrics` 的 alerts 字段一致）。导出 MUST 覆盖既有 counters/timings、degraded backend、DLQ、任务失败率与延迟、质量失败率、provider 失败率、durable 队列积压与最老等待时长、配额使用率及模型成本 placeholder。新增观测不得引入默认外部依赖，也不得暴露密钥、raw_prompt 或租户明细。

#### Scenario: 默认 JSON 契约保持且新快照可读
- GIVEN 默认 local/mock 配置运行 create_app
- WHEN 调用 `GET /metrics`
- THEN 返回既有 JSON 必需键（counters/timings/tasks/quality_gate/dedup/degradation/provider/safety/backends/degraded 等）且追加 durable_queue/quota/alerts 可选顶层字段；无需 Prometheus SDK/Prometheus 服务
- AND `/health` 原字段不变，`/api/v1/*` 既有路径和字段不变

#### Scenario: Prometheus 文本可抓取且格式安全
- GIVEN 先产生一些 counters、timings 或告警状态
- WHEN 调用 `GET /metrics?format=prometheus`
- THEN Content-Type 为 text/plain Prometheus 版本、包含 HELP/TYPE 与 `memory_gateway_*` 指标、告警 active gauge 与 backend degraded gauge；label 含双引号/反斜杠时正确转义
- AND 不带 format 或 `format=json` 仍返回 JSON，未知 format 不改旧行为

#### Scenario: 告警覆盖关键故障并可恢复
- GIVEN 设置允许的 degraded backend（例如配置不可用的 event_bus）、有 DLQ、任务/质量失败率或延迟超过阈值、durable 队列积压/等待超阈值、配额使用率超阈值
- WHEN 调用 `GET /alerts` 或读取 `/metrics.alerts`
- THEN 对应 code/severity/value/threshold 出现于 alerts，critical 优先排序，status=alerting；修复状态后再次读取时该告警消失（无状态重算）
- AND alerting_enabled=false 时 status=disabled 且 alerts=[]；阈值/结果内容不含密钥、raw_prompt 或 tenant 明细

### Requirement: 告警阈值必须显式可配且默认低噪声

新增 `MEMORY_GATEWAY_ALERT_*` 设置并同步 `.env.example`：alerting_enabled 默认 true；最低样本 min_samples=5；任务/质量/provider 失败率阈值 0.2；任务延迟 60000ms；durable 队列 backlog 20、最老等待 300s；DLQ open 1；配额使用率 0.9；成本 placeholder 阈值 0（禁用）。阈值参数须校验/clamp 为合理非负值，未知或缺失保持默认；阈值由 Settings 在进程启动时读取，修改环境变量后需重启进程（测试构造新的 Settings 即可）才影响下一次评估。

#### Scenario: 默认阈值低噪声与可配置
- GIVEN 空/健康指标及默认 Settings
- WHEN 调用 `/alerts`
- THEN alerts 为空、status=ok；thresholds 字段列出当前配置；默认 alerting_enabled=true 不影响既有测试
- AND 将 min_samples 或阈值调整后，相同指标在边界（数量不足/刚好达到）下按新阈值触发或抑制

#### Scenario: 观测查询失败不破坏主诊断
- GIVEN task_queue_job 或 model_usage 查询抛错误（例如测试中注入的不可用 DB 包装）
- WHEN 调用 `/metrics`
- THEN 既有 metrics 字段仍返回 200；新增 durable_queue/quota 字段降级为空或零值，alerts 仍可读（无异常），不返回虚假数据成功

### Requirement: 归档恢复与已恢复副本清理必须受租户边界控制且可审计

memory-gateway MUST 提供 `POST /api/v1/storage/tiering/restore` 与 `POST /api/v1/storage/tiering/archive/purge`，请求 `{tenant_id?, source_table, source_id}`；source_table 仅允许五张受控表；只操作 identity.tenant_id 数据，跨租户 tenant_id 返回 403。restore 将源行置 hot、归档 status=restored 并写 `storage.tiering.restore` audit；purge 仅允许 restored，删归档副本而保留源行并写 `storage.archive.purged`；缺失 404、非法表名 400、未恢复先 purge 409。

#### Scenario: 归档后可恢复且保留源行
- GIVEN 一条 task_run 已被冷分层并存在 storage_archive
- WHEN 调用 restore API
- THEN 返回 restored=true/storage_tier=hot，storage_archive.status=restored，产生 restore audit；同一租户可继续查询源行

#### Scenario: 受控清理与拒绝
- GIVEN 归档尚未 restored
- WHEN 调用 archive/purge
- THEN 返回 409，归档仍存在；restore 后 purge 返回 200、删除归档副本且源行仍在；其他租户请求 403

### Requirement: 必须提供可重复的本地容量基线而非宣称生产压测

memory-gateway MUST 提供 `scripts/capacity_probe.py`（`--iterations/--warmup/--output`），用 TestClient 运行混合本地请求，输出请求数、错误数、吞吐、p50/p95/p99 与 per-endpoint 指标，并在结果中明确单进程/SQLite/mock/local 限制；基线 JSON 记为 docs/v6-capacity-baseline.json。不得将单进程基线当作 Qdrant/Redis/Broker/多区域容量结论。

#### Scenario: 运行本地探针得到可复核 JSON
- GIVEN 默认 local 环境
- WHEN 运行 `capacity_probe.py --iterations 10 --warmup 2 --output docs/v6-capacity-baseline.json`
- THEN 输出含 total_requests/ok_count/error_count/throughput_rps/latency_ms/per_endpoint，exit 0，且 limitations 说明仅单进程 mock 基线

### Requirement: 知识图谱必须提供租户隔离的有界邻域查询

memory-gateway MUST 提供 `GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors`（`depth` 1–3，`limit` 1–500）；从 id（可回退 name）定位根，返回根及邻域实体和相邻关系，BFS 所有查询限定 tenant_id；其他租户访问 MUST 返回 404；禁用时返回 disabled 空结果。

#### Scenario: 两跳邻域
- GIVEN tenant_demo 中 A→B→C 两条关系
- WHEN depth=1 请求 A 的 neighbors
- THEN 返回 2 实体/1 关系；depth=2 返回 3 实体/2 关系；tenant_other 查询 A 返回 404

### Requirement: 真实本地视频指纹必须通过可选依赖工作并在缺失时显式降级

当 `video_fingerprinter=provena_audit`、`task_engine` 为 queue/durable 且本地视频文件存在时，MUST 使用 PyAV 解码、Pillow 低方差统计、PDQ 生成 256-bit（64 hex）帧指纹、非 placeholder 的分段指纹，并以 PDQ 汉明距离比较；依赖/文件缺失 MUST 回退 mock 并标记 degraded，不得伪称非降级。

#### Scenario: 合成视频真实 PDQ
- GIVEN 安装 `.[media]` 并有本地合成 MP4
- WHEN ProvenaAuditFingerprinter.fingerprint 与 compare
- THEN degraded=false、placeholder=false、backend=provena_audit、所有 pdq_hash 长 64、自身 compare=1.0、缺失文件 degraded=true

### Requirement: 容量探针必须支持 PostgreSQL 和并发选项并保持限制声明

`scripts/capacity_probe.py` MUST 支持 `--concurrency` 与 `--db-url`，输出含 database、concurrency 与总请求/错误/延迟/吞吐；baseline `docs/v6-capacity-pg-baseline.json` MUST 来自 PG 环境成功运行，并说明 TestClient 并发不代表多 Worker/真实网络容量。

#### Scenario: PG 探针
- GIVEN 本地 PG17 测试 DSN 可用
- WHEN 运行 `capacity_probe.py --iterations 5 --warmup 1 --db-url ... --output docs/v6-capacity-pg-baseline.json`
- THEN exit 0；database=postgresql，22 请求全成功，输出 p95 与吞吐

