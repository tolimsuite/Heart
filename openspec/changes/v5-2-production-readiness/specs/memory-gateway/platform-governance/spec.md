# platform-governance 能力域规格增量（V5-2 生产就绪基线）

> 本文件是 `openspec/specs/memory-gateway/platform-governance/spec.md` 的增量规格，不新建重复能力域。
> 既有契约见 `memory-gateway/docs/v1-contracts.md`、`memory-gateway/docs/architecture-overview.md`、`memory-gateway/migrations/README.md`。

## ADDED Requirements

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

