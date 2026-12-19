# V5-2 生产就绪基线验收记录

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。范围：第一批生产就绪工作的第 1、2 项（真实 PostgreSQL/pgvector 与迁移验收、生产安全与发布基线）。原第 3 项 aid-studio 最小接入按用户要求**暂缓（不是剔除）**，且仅为规划占位、没有具体实现，本次未修改 aid-studio。
> 后续说明：本文件是 V5-2 当次验收快照，当时最新迁移为 011；V5-3 已追加 `012_v5_3_durable_task_queue.sql`（见 [v5-3-durable-task-queue.md](v5-3-durable-task-queue.md)）。
> 变更件：v5-2-production-readiness。

## 1. 环境与前置

- Windows 工作站；Docker Engine `29.10.1`。
- 专用临时测试容器 `heart-pgvector-test`：镜像 `pgvector/pgvector:pg17`，PostgreSQL 17.12，`vector` 扩展可用，仅绑定 `127.0.0.1:55432`（trust 认证，仅本地一次性测试；未复用其它项目的 PostgreSQL）。
- 项目 `.venv`：执行 `pip install -e "[v2_3]"` 安装可选依赖（含 `psycopg 3.3.10`）；未改动默认 `requirements.txt` 及 local 路径必需依赖。
- 测试 DSN 仅通过环境变量 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 注入；未写入仓库或日志。

## 2. 真实 PostgreSQL/pgvector 与迁移结果

重置 `public` schema 后，用迁移执行器执行全新数据库：

```text
$env:MEMORY_GATEWAY_DB_URL='postgresql://postgres@127.0.0.1:55432/memory_gateway_test'
.\.venv\Scripts\python.exe scripts\migrate_postgres.py
# first: ok=true, total=11, applied=11, skipped=0
# second: ok=true, total=11, applied=[], skipped=11
```

- 全新库第一次执行 001–011 全部成功；`schema_migration` 记录 11 个版本：
  `001_v2_3_postgres`, `002_v2_3_pgvector`, `003_v2_4_quality_review`, `004_v3_memory_intelligence`, `005_v3_2_routing_harness`, `006_v3_4_eval_feedback_shadow`, `007_v4_1_tenant_security_billing`, `008_v4_2_events_webhooks_canvas`, `009_v4_3_compliance_security`, `010_v4_4_policy_storage_graph`, `011_v5_1_task_idempotency`。
- 之前只记录了 001/003/004/005 的“旧库”场景也已验证：执行器只补跑 002、006–011 并记录 7 个缺失版本；已有记录版本进入 skipped。
- PostgreSQL 对象核对：45 张业务表 + `schema_migration` 元表，`vector_index.embedding` 类型为 `vector`，`idempotency_record` 存在。

真实集成测试（新增于 `tests/integration/test_v5_2_postgres_readiness.py`，含迁移器幂等与网关最小 API 主链路）：

```powershell
$env:MEMORY_GATEWAY_TEST_POSTGRES_URL='postgresql://postgres@127.0.0.1:55432/memory_gateway_test'
.\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py
# 4 passed
```

主链路测试在真实 PG/pgvector 后端上验证：`/health` 整体 `degraded=false`、database effective=`postgresql`、vector_store effective=`pgvector`；记忆写入与检索成功；生成任务 status=`succeeded`；视频登记与 `decompose-tasks` status=`succeeded`。

## 3. 生产安全与发布基线结果

- 新增 `app/core/config/preflight.py` 与 `scripts/production_preflight.py`。`create_app()` 仅在 `MEMORY_GATEWAY_PROFILE=production|prod` 时调用；有 error 时抛出 `RuntimeError`，且发生在 `build_container()` 之前（不创建数据目录/数据库）。
- 覆盖阻塞项：非 production profile、非 PostgreSQL DSN、向量后端不是 pgvector/qdrant、AUTH/RBAC/API Key/租户隔离/限流未开启、KMS strict 未开启或 backend=local、env KMS 缺 pepper、vault KMS 缺 URL/token/hvac、URL guard 关闭/允许 localhost、合规/注入/投毒守卫关闭、开启 Webhook 但缺签名密钥。
- 仍使用 mock provider/media、rule 质量、同步任务引擎、本地对象存储、未开计费/Redis、默认 demo 身份仅产生 warning，不阻断启动；这些会在报告中显式列出。
- 默认 local 路径不执行 preflight；单元测试覆盖安全项逐项拒绝、有效生产配置通过 warning-only、脱敏输出、CLI 退出码和 local 不受影响。

## 4. 门禁回归结果

| 命令 | 结果 |
|---|---|
| `.\.venv\Scripts\python.exe -m pytest -o addopts='' -q`（未设置 PG env，local 默认路径） | **268 passed, 3 skipped**，exit 0；3 个 skip 均为 PG 可选测试 |
| 设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后同一全量 pytest | **271 passed**，exit 0 |
| 上面的真实 PG/pgvector 定向测试 | **4 passed**，exit 0 |
| `.\.venv\Scripts\python.exe scripts\demo_flows.py` | **Demo completed successfully**，exit 0 |

## 5. 边界与后续

- 本记录只证明本地临时 PG17 + pgvector 环境的迁移与最小主链路；未覆盖生产备份恢复、只读副本、连接池/高可用、压测。
- preflight 是静态配置检查，不探测真实数据库/Vault/Redis 等网络连通性；运行时实际降级仍以 `/health.backends` 为准。
- 原第 3 项 aid-studio 最小接入按用户要求暂缓（不是剔除），目前仅为规划占位，没有具体实现；aid-studio 代码未改动，后续恢复需另立 OpenSpec change。
- 生产上线前仍需逐项验收真实外部适配器与完成 `docs/final-delivery-audit.md` 的 checklist。
