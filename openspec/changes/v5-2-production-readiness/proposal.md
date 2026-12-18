# 变更提案：V5-2 生产就绪基线（PG 迁移验收 + 生产配置 preflight）

> 状态：实施中（2026-12-18）。变更归属 `memory-gateway`，位于仓库根 `openspec/changes/v5-2-production-readiness/`。
> 路径约定：文中 `app/`、`docs/`、`tests/`、`scripts/`、`migrations/` 相对 `memory-gateway/`；`openspec/` 相对仓库根。

## 摘要

在不改变既有 API 契约和默认 local/mock 路径的前提下，补齐第一批量产准备工作的前两步：

1. **真实 PostgreSQL/pgvector 与迁移验收**：新增可重复执行的 PostgreSQL 迁移执行器（补齐 002、006–011 的 `schema_migration` 版本记录），并增加真实 PG/pgvector 网关集成验收测试。
2. **生产安全与发布基线**：新增生产配置 preflight，`MEMORY_GATEWAY_PROFILE=production` 时在构建容器前检查安全与基础设施基线，失败直接拒绝启动；同时提供独立 CLI 供发布流水线调用。

## 为什么

- 真实 PostgreSQL/pgvector 集成测试当前由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制且长期因未设置环境变量和缺少 `psycopg` 而 skip；`schema_migration` 只记录了 001/003/004/005，002、006–011 实际执行后没有版本记录。
- 迁移文档要求部署侧按序执行 001–011，但仓库没有迁移执行器，也无法验证重复执行后版本是否齐全；这属于上线前阻断项。
- 生产检查表目前只存在于审计文档：`MEMORY_GATEWAY_PROFILE=production` 即使 AUTH/RBAC/API Key/KMS strict 等关键开关全部关闭，`create_app()` 仍会启动。需要 fail-closed 的启动前 preflight。
- 先做这两项可避免“接上真实依赖后再补安全基线”的返工，也为 aid-studio 接线提供可靠的后端基线。

## 变更内容

### 1. PostgreSQL 迁移执行器与版本记录

- 新增 `app/infrastructure/persistence/migrations.py`：按文件名顺序读取 `migrations/NNN_*.sql`，使用 `psycopg` 在一个事务内只执行未记录版本；首次运行时先以 001 建立 `schema_migration`；全部成功后核对 11 个版本齐全；重复执行只返回 skipped，不报错。
- 新增 CLI `scripts/migrate_postgres.py`：使用 `MEMORY_GATEWAY_DB_URL` 或 `--url`，输出结构化 applied/skipped 结果，连接或执行失败退出非 0，不输出连接串/密钥。
- 在 `002_v2_3_pgvector.sql` 和 `006`–`011` 末尾追加幂等 `INSERT INTO schema_migration ... ON CONFLICT DO NOTHING`，使所有已有迁移都留下版本记录；不新增表列、不改变既有迁移语义。
- 新增真实 PG/pgvector 集成测试：设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 时执行迁移器并验证版本齐全、重复执行幂等，以及 PG 后端的生成/记忆/视频最小主链路；未设置时保持 skipif。

### 2. 生产配置 preflight

- 新增 `app/config/preflight.py`，对 `Settings` 做无副作用的静态检查，输出稳定排序的 `errors` / `warnings`（只含 code/message，不含任何密钥或连接串值）。
- 阻塞项（error）：profile 非 production/prod；数据库不是 PostgreSQL；向量后端不是 pgvector/qdrant；AUTH、RBAC、API Key、租户隔离、限流未开启；KMS 仍为 local、未开 strict、env 后端缺 API Key pepper 或 vault 配置/依赖缺失；URL guard 关闭或仍允许 localhost；合规与注入/投毒守卫关闭。
- 告警项（warning）：provider/media/quality 仍使用 mock/rule、同步任务引擎、本地对象存储、未开计费、policy engine 关闭、默认演示租户等；不阻止启动但必须显式显示。
- `app/main.py::create_app()` 在规范化 profile 为 `production`/`prod` 时先执行 preflight；存在 error 时抛出 `RuntimeError`，不调用 `build_container()`、不初始化数据库；local/development/test 完全不受影响。
- 新增 CLI `scripts/production_preflight.py`，打印 JSON 报告；存在 error 退出 1，只有 warning 或全部通过退出 0。

### 3. 验收记录与文档

- 更新 `README.md`、`migrations/README.md`、`.env.example`；新增 `docs/v5-2-production-readiness.md` 记录实际补跑环境、命令、结果和剩余阻断项。
- 更新 `openspec/specs/memory-gateway/platform-governance/spec.md` 与 `security-compliance/spec.md` 的行为要求。
- 不新增 `/api/v1/*` 路由，不改 `ProviderRequest`、`QualityGate.evaluate`、`write_evaluate`、`dedup_relation` 冻结字段；不新增默认必需外部依赖。

## 受影响的能力域

| 能力域 | 影响 |
|---|---|
| `platform-governance` | 新增 PG 迁移执行器与真实 PG 集成验收；新增 `schema_migration` 记录；新增生产 preflight 与启动拒绝行为。 |
| `security-compliance` | 生产启动前强制校验 AUTH/RBAC/API Key/租户隔离/KMS strict/URL guard/合规守卫等安全基线。 |
| `generation`、`video-decompose`、`memory-service` | 仅作为真实 PG 集成验收的调用方，无契约或默认行为变更。 |
| `routing-provider`、`quality-gate`、`events-webhooks`、`prompt-harness`、`dedup` | 无契约变更；provider/mock 等只作为 preflight warning 提示。 |
| `aid-studio` | 本变更不修改 aid-studio 代码，不恢复登录/租户/配额/充值等企业功能。 |

## 是否影响既有契约字段、默认 local/mock 路径与 demo

- **既有契约字段**：无变更。无新增 API 路径或字段；`ProviderRequest` 仍无 `raw_prompt` 且 `extra="forbid"`。
- **默认 local/mock 路径**：不变。`MEMORY_GATEWAY_PROFILE=local` 不执行 preflight；不要求 `psycopg`（仅迁移执行器/真实 PG 测试按需使用，缺 `psycopg` 时 CLI 明确报错）；`pytest -q` 与 `scripts/demo_flows.py` 不需要外部服务。
- **demo**：不改变 demo 流程或断言；不新增默认路径的外部依赖。
- **真实 PG 测试**：仍由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制；未设置时 skipif，不伪装通过。

## 兼容性风险与回滚方案

| 风险 | 影响 | 缓解 |
|---|---|---|
| `profile=production` 的新启动拒绝 | 原本误用 production profile 但未配置安全基线的环境会启动失败 | 这是有意的 fail-closed；本地使用 local profile；错误文本列出缺失 code 供运维修复 |
| PG 迁移执行器新依赖 | 未安装 `psycopg` 的环境不能跑迁移 CLI | `psycopg` 保持可选 extra `[v2_3]`；默认 SQLite/local 路径不 import、不受影响；CLI 给出明确缺依赖错误 |
| 追加 schema_migration 记录 | 已手工跑过迁移但缺记录的环境会重新执行幂等文件 | 所有 SQL 使用 IF NOT EXISTS + ON CONFLICT DO NOTHING；只补缺失版本，不删改数据 |
| 生产 preflight 仅检查配置，不探测网络连通性 | 配置满足但真实 PG 不可达时仍可能启动失败或降级 | preflight 是启动前静态闸门；真实连通性由 `/health` 与真实 PG 集成测试补足 |
| 检查到真实依赖缺 hval/vault 等可能误报 | 少量环境需要安装可选依赖或改 env | 缺依赖记 error 只针对显式选择的生产 KMS 后端；不选 vault 不触发 |

回滚方案：回滚 `app/main.py` 的 preflight 调用即可恢复旧启动行为（保留 preflight 模块与 CLI 本身无副作用）；迁移追踪只增加可重复的版本 INSERT，无需回滚数据；若需回退迁移器可删除新增脚本与测试，不影响既有迁移 SQL 的幂等执行。

