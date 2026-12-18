# 设计：V5-2 生产就绪基线

## 目录落位与依赖方向

- `app/config/preflight.py`：配置层纯函数，只 import `Settings`、标准库与（检查 vault 可选依赖时的）`importlib.util`；不 import `app.infrastructure` 或 `app.api`。
- `app/main.py`：在 `create_app()` 开头按 profile 调用 preflight；失败在 `build_container()` 之前抛出 `RuntimeError`。
- `app/infrastructure/persistence/migrations.py`：基础设施层迁移执行器；只依赖标准库和可选 `psycopg`，不 import application/api。
- `scripts/migrate_postgres.py`、`scripts/production_preflight.py`：薄 CLI，调用上述模块。
- `tests/unit/test_v5_2_production_readiness.py`、`tests/integration/test_v5_2_postgres_readiness.py`：新增门禁测试。
- 不新增 `/api/v1/*` 路由，不改 `app/container.py` 的既有装配；local/mock 路径不经过新模块。

## 1. 生产 preflight 设计

### 触发

`profile = str(settings.profile or '').strip().casefold()`；仅 `{'production', 'prod'}` 触发 `create_app()` 的启动前检查。`local`、`development`、`test` 等旧值不受影响。

### 报告结构

`evaluate_production_preflight(settings) -> ProductionPreflightReport`：

```json
{
  "ok": false,
  "profile": "production",
  "errors": [{"code": "auth_disabled", "message": "..."}],
  "warnings": [{"code": "mock_provider", "message": "..."}]
}
```

- 错误/告警按固定顺序生成；消息只写变量名和条件，不插入连接串、密钥或业务数据。
- `ok == (len(errors) == 0)`；warning 不阻止启动。

### 阻塞项（errors）

| code | 条件 |
|---|---|
| `profile_not_production` | 规范化 profile 不在 {production, prod} |
| `database_not_postgresql` | `db_url` 为空或 scheme 不是 postgres/postgresql |
| `vector_backend_not_production` | `vector_backend` 不在 {pgvector, qdrant}；qdrant 且无 `qdrant_url` 也为 error |
| `auth_disabled` / `rbac_disabled` / `api_key_auth_disabled` / `tenant_enforcement_disabled` / `rate_limit_disabled` | 对应安全开关不为 true |
| `kms_strict_disabled` | `kms_strict_mode` 不为 true |
| `kms_backend_local` / `kms_backend_unsupported` | `kms_backend` 为 local 或不是 env/vault |
| `kms_pepper_missing` | `kms_backend=env` 但 `MEMORY_GATEWAY_API_KEY_PEPPER` 和 `API_KEY_PEPPER` 都未设置 |
| `kms_vault_config_missing` / `kms_vault_dependency_missing` | vault 缺 URL/token 或缺 `hvac` |
| `url_fetch_guard_disabled` / `url_fetch_localhost_allowed` | URL guard 关闭或仍允许 localhost |
| `compliance_disabled` / `prompt_injection_guard_disabled` / `memory_poisoning_guard_disabled` | 合规/注入/投毒守卫关闭 |
| `webhook_signing_secret_missing` | `webhook_enabled=true` 但没有 webhook signing secret |

### 告警项（warnings）

- `mock_provider`：provider=mock；`mock_media`：media/各媒体节点仍为 mock；`rule_quality`：quality=rule 或 quality_judge=mock；
- `synchronous_task_engine`：task_engine != queue；`local_object_store`：object_store=local；`billing_disabled`；`policy_engine_disabled`；`default_demo_identity`：仍使用 tenant_demo/user_demo；`redis_url_missing`：未配置 REDIS_URL；`callback_signing_secret_missing`：真实 provider 未配置 callback signing secret。

### 启动时行为

`create_app()` 若 profile 为 production/prod 且 report.ok 为 false：`raise RuntimeError("production preflight failed: " + ", ".join(f.code for f in report.errors))`。由于在 `build_container()` 之前，不创建 DB 文件、不初始化服务、不注册路由。告警不会阻止启动，并可由 `/health.backends` 继续暴露实际运行时状态。

### CLI

`python scripts/production_preflight.py`：读取 `get_settings()`，以 JSON 输出报告到 stdout；errors 非空退出 1，否则退出 0；不打印环境变量值。

## 2. PostgreSQL 迁移执行器设计

### 输入与版本

- `migrations_dir` 默认 `Path(__file__).resolve().parents[3] / 'migrations'`，只匹配 `[0-9][0-9][0-9]_*.sql`，按文件名排序。
- 版本名统一为文件 stem（例如 `001_v2_3_postgres`、`011_v5_1_task_idempotency`），与已有 `schema_migration.version` 对齐。
- 把 `(version, applied_at)` 写入 `schema_migration`（001 已建表，PRIMARY KEY version）；全部文件都在末尾用 `ON CONFLICT (version) DO NOTHING` 自登记。

### 算法

1. 读取 URL 和文件清单；空 URL/空目录抛 `ValueError`，不连接数据库。
2. 懒 import `psycopg`；缺依赖抛清晰 `RuntimeError('psycopg is required for PostgreSQL migrations')`，不改变 local 路径。
3. 在一个连接事务内，先查 `to_regclass('public.schema_migration')`；不存在则执行 001 文件建立基线并提交后继续（或同一事务）。
4. 读取已应用 version 集合；依次对未记录的迁移执行文件 SQL；每个文件执行后插入该 version 记录（ON CONFLICT DO NOTHING）。
5. 结束后校验全部文件 stem 均在 `schema_migration`；返回 `MigrationResult(applied=[...], skipped=[...])`。再次调用返回 `applied=[]`，`skipped` 为全部 11 个版本。
6. 失败回滚本次事务并带版本名报错，绝不把失败版本写入 `schema_migration`。

### 已发现数据

实际在独立 `pgvector/pgvector:pg17`（PostgreSQL 17.12）容器上手工执行 001–011 全部成功，表结构与 SQLite 对齐（45 张业务表 + `schema_migration`），但修改前 `schema_migration` 只有 001/003/004/005 四条，本变更补齐 002/006–011 的版本记录并纳入执行器自动化。

### 真实 PG 集成测试

- 新增 `tests/integration/test_v5_2_postgres_readiness.py`，整体 `pytest.mark.skipif(not os.getenv('MEMORY_GATEWAY_TEST_POSTGRES_URL'), ...)`。
- 测试 1：调用迁移器并断言全部 11 个版本在 `schema_migration`，再次调用 `applied == []`，且关键对象存在（`vector_index.embedding`、`idempotency_record` 等）。
- 测试 2：`Settings(db_url=..., vector_backend='pgvector')` + `create_app` + `TestClient` 跑健康检查、记忆写入/检索、生成任务、视频登记/拆解；断言 database/vector_store 的 effective 是 postgresql/pgvector 且总体未因它们 degraded。使用随机 tenant 隔离测试数据。
- 该集成测试在未设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 时仍 skip，默认 `pytest -q` 绿灯不伪装通过。

## 3. 安全与降级

- preflight 不读取 secret 值到报告/日志；只用布尔判断 os.getenv 存在性。
- preflight 不替代运行时 `/health`：KMS vault 可用性、PG 连接失败仍由既有降级逻辑显示；本变更仅保证生产配置静态安全基线。
- 失败不启动（fail-closed）只针对 `profile=production/prod`；本地 local 仍按原默认路径运行。
- 迁移执行器使用单个事务，版本写入只在 SQL 文件成功后执行；失败不记录伪成功。

## 4. 测试策略

1. unit：`test_v5_2_production_readiness.py` 覆盖安全基线通过/缺项拒绝、local 不触发、CLI 退出码、迁移清单连续性与每个 SQL 含版本登记、迁移结果结构。
2. integration：`test_v5_2_postgres_readiness.py`（需 `MEMORY_GATEWAY_TEST_POSTGRES_URL`）覆盖真实 PG + pgvector 迁移执行与 API 烟雾。
3. 回归：`pytest -q`（250 enabled tests，不设 PG env 时新 PG tests 也 skip）；`scripts/demo_flows.py` 退出 0。
4. 验收：设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后运行 PG 测试，真实结果写入 `docs/v5-2-production-readiness.md`。
