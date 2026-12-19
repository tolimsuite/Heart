# Heart 工程规范

> 适用范围：Heart 仓库。Heart 是内部 AI 编排后台：RightHand 用 service token 调用完整 AI 编排 API，普通用户不需要登录 Heart。Heart 的 BrainID OIDC 登录仅用于**配置后台**，要求 `usertype=admin`。不提供注册、本地登录、租户 RBAC、API Key 管理或 billing。`tenant_id` 仅是可选的业务数据上下文，不是授权边界。

## 1. 目录结构与分层

```text
Heart/
├── app/
│   ├── api/v1/                  # HTTP 协议转换：路由、参数绑定、响应形状
│   ├── capabilities/            # 业务能力域
│   │   ├── generation/          # orchestration、prompt、routing、response
│   │   ├── media/               # video、quality、dedup
│   │   ├── memory/              # memory、knowledge_graph
│   │   └── governance/          # security、compliance、policy、eval、events、storage
│   ├── core/                    # main、container、worker、config、contracts、brainid_oidc、observability
│   ├── domain/                  # models、enums、errors、policies、ports（无框架/基础设施依赖）
│   └── infrastructure/          # persistence、vector、providers、tasks、media、dedup、quality、storage、cache
├── configs/                     # harness、models、policies、quality 的声明式配置
├── migrations/                  # PostgreSQL 增量迁移（回滚说明见 migrations/README.md）
├── scripts/                     # demo_flows.py、migrate_postgres.py、production_preflight.py
├── tests/{unit,contract,integration,e2e}/
├── deploy/                      # Dockerfile、docker-compose.yml
└── docs/                        # 契约、总体架构、历史设计与运维文档
```

- `api` 只做协议转换；`capabilities` 承载用例编排；`domain` 放纯模型、错误、策略与端口；`infrastructure` 实现端口与外部 IO。
- `app/core/container.py` 是唯一组合根：适配器选择都在这里完成，`capabilities` 不按配置 import 具体 adapter。
- `app/core/brainid_oidc.py` 负责 BrainID OIDC 发现、state、授权码换取与 HMAC 会话；会话保存 userinfo 的 `usertype`。`app/api/v1/auth.py` 只做登录/回调/退出的 HTTP 适配；`app/api/security_middleware.py` 只对配置后台路径要求 `usertype=admin`。
- 当前只有 generation / media / memory / governance 四个能力域，不得再按旧 V4-1 恢复 billing、RBAC、API Key 等平级模块。

## 2. 依赖方向与边界规则

```text
api → capabilities → domain ← infrastructure
          ↑               ↑
          └── 仅通过 domain/ports 接口 ──┘
app/core/container.py（组合根）负责把 infrastructure adapter 注入 capabilities/domain 端口
```

1. `app/domain/**` 禁止 import fastapi、sqlalchemy、httpx、app.capabilities、app.infrastructure、app.api。
2. `app/capabilities/**` 不得直接 import `app.infrastructure` 或 `app.api`；通过 domain 端口或鸭子类型参数获取能力。
3. `app/infrastructure/**` 不得 import `app.capabilities` 或 `app.api`。
4. `app/api/**` 不得 import `app.infrastructure`；只依赖 capabilities 服务与 `app.api.v1.deps`。
5. 以上规则由 `tests/unit/test_architecture.py` 自动校验。

## 3. 契约冻结与变更规则

- **契约按行为/字段冻结，不按文件路径冻结**：移动或重命名文件不构成契约变更；路径、HTTP 方法、请求字段、必需响应字段的语义变化才是契约变更。
- 既有 `/api/v1/*` 路径、请求字段与必需响应字段不得删除、重命名或改类型；新增字段只能可选、向后兼容。
- 冻结边界包括：`ProviderRequest` 字段与 `extra="forbid"`、`QualityGate.evaluate` 的必需输出字段、`write_evaluate` 与 `dedup_relation` 的既有必需字段。
- 任何新增 `/api/v1/*` 端点必须同时具备：`docs/v1-contracts.md` 的契约登记、contract 测试与至少一条 integration 测试。
- `MEMORY_GATEWAY_AUTH_ENABLED=true` 时，`/api/v1/*`（provider callback 签名路径除外）必须通过 `SecurityContextMiddleware`：普通 BrainID 用户会话和 service token 可访问 AI 编排 API；配置后台前缀（harness/policies/eval/calibration/compliance/storage/events/webhooks/providers/quota/models）要求 `usertype=admin`，否则 `403 admin_required`。不得为旧租户 RBAC、API Key scope 或 billing 恢复端口。
- 默认 local/mock 行为不可回退；真实依赖相关的新行为归为可选、默认关闭或显式配置；`.env.example`、`Settings` 默认值、`README.md`、`v1-contracts.md` 四处同步。
- 契约文档： [docs/v1-contracts.md](v1-contracts.md)。

## 4. 测试与验收门禁

默认本地门禁（每次变更必须全部通过，不访问外网）：

```bash
python -m pytest -q
python scripts/demo_flows.py
```

1. `pytest -q` 必须通过，包含 `tests/contract/` 的路由与组件契约。
2. `scripts/demo_flows.py` 必须以退出码 0 完成。
3. `tests/unit/test_architecture.py` 必须通过（依赖方向门禁）。
4. 新增行为至少包含 unit / contract / integration 验证；OIDC 相关改动需覆盖 login、callback、普通用户可调用 AI 编排、仅 admin 可访问配置后台。
5. 真实外部依赖（Vault、ClamAV、Graphiti、Neo4j、Qdrant、Mem0、Redis、Kafka、真实模型）不可作为默认 local 门禁前置；适配器缺依赖时必须显式 degraded 并回退本地，不得伪造成功。
6. PostgreSQL 可选测试由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制 skipif；上线前必须在 PostgreSQL 环境补跑并记录。

## 5. 安全与降级规则

- **BrainID OIDC 登录**：入口为 `GET /auth/brainid/login`，回调为 `GET /auth/brainid/callback`。回调读取 userinfo 的 `usertype`（兼容 `user_type`），只有 `admin` 可获发配置后台会话；非 admin 返回 `403 brainid_admin_required`。普通业务用户只登录 RightHand，不需要登录 Heart；RightHand 用 service token 调用 AI 编排 API。不要新增用户名密码登录、注册接口或本地账号。
- **内部服务调用**：RightHand 等内部调用通过 `MEMORY_GATEWAY_SERVICE_TOKEN`，以 `Authorization: Bearer <token>` 或 `X-API-Key: <token>` 发送。service token 是业务调用凭据，可调用 AI 编排 API，不是管理员身份、不能访问配置后台。没有 role / scopes 权限矩阵。
- **tenant_id**：仅作为可选的数据上下文保留，不是认证或授权边界；不要据此恢复租户 RBAC、API Key 管理、`/tenants/*` 或 billing 接口。
- **密钥**：只从环境变量 / Secret Manager 读取（如 `BRAINID_OIDC_CLIENT_SECRET`、`HEART_ADMIN_SESSION_SECRET`、`MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET`、`KMS_VAULT_TOKEN` 等），不得落库、写日志、进入 audit detail、事件 payload 或响应回显。
- **KMS**：`MEMORY_GATEWAY_KMS_BACKEND=local|env|vault`；`MEMORY_GATEWAY_KMS_STRICT_MODE=true` 时缺失依赖/凭据 fail-closed，禁止静默降级。
- **degraded**：任何真实后端/依赖不可用（缺配置、缺依赖、连接/执行失败）必须显式 `degraded=true` + 脱敏 reason，并回退到本地/mock/rule；不得返回伪造成功。
- **防污染 / Prompt 安全**：原始 Prompt 必经增强 + Harness + 校验；`ProviderRequest` 永远无 `raw_prompt`；注入与记忆投毒守卫默认开启。
- **URL SSRF**：`UrlGuard` 默认拒绝 metadata/链路本地地址；生产必须设置 `MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=false` 并清理私网 allowlist。
- **限流**：`MEMORY_GATEWAY_RATE_LIMIT_ENABLED=true` 时超限 429 + Retry-After；Redis 不可用显式 degraded 回退内存。
- **生产开关**：`MEMORY_GATEWAY_PROFILE=production` 时 preflight 要求 `AUTH_ENABLED=true` 且 BrainID OIDC 配置完整、`RATE_LIMIT_ENABLED=true`、KMS 非 local、URL localhost 白名单关闭。

## 6. 命名与代码风格

- **能力域**：按 `app/capabilities/{generation,media,memory,governance}` 与子目录命名，不新增平级 domain 包。
- **组件/适配器后缀**：沿用现有语义后缀——`*ProviderAdapter`、`*Backend`、`*Store`、`*Repository`、`*Service`、`*Engine`、`*Fingerprinter` / `*Evaluator` / `*Deduper`。
- **配置文件**：环境变量使用 `MEMORY_GATEWAY_*`、`BRAINID_OIDC_*` 与 `HEART_*` 前缀；第三方已有约定（`REDIS_URL`、`QDRANT_URL`、`MINIO_*`、`S3_*` 等）保留。文档中配置名必须写全名并带反引号。
- **配置默认值**：默认保持 `MEMORY_GATEWAY_PROFILE=local`、SQLite、本地对象存储、Mock/rule 质量；真实外部依赖不作为默认必选。真实后端缺失时回退并 degraded。
- **迁移规则**：PostgreSQL 增量迁移按 `migrations/NNN_<version>_<topic>.sql` 递增编号；必须可重复执行、只做加法；SQLite 同步 `app/infrastructure/persistence/database.py`；每个迁移在 `migrations/README.md` 记录用途与回滚说明。
- **错误与拒绝**：使用既有 `GatewayError` 结构（`error.code/message/details`）；拒绝/降级审计不得记录敏感原文或密钥；失败不得伪装成成功。
- **Python 风格**：Python 3.11+，Pydantic v2；`from __future__ import annotations` 与类型标注；服务以关键字参数构造注入依赖。

## 7. 变更流程与文档地图

1. 先读 [v1-contracts.md](v1-contracts.md)、[architecture-overview.md](architecture-overview.md) 与对应代码/测试。
2. 行为改动同步契约、实现、测试、README 两份、`.env.example` 与 `docs/` 中相关说明。
3. 运行 `pytest -q` 与 `scripts/demo_flows.py`；涉及生产配置时运行 `scripts/production_preflight.py`。
4. 历史版本设计文档（`v3-design.md`、`v4-design.md` 等）只作为当年设计记录保留；其中 billing、租户 RBAC、API Key、旧 openspec 描述均已过时，以本文件与当前代码为准。

| 层级 | 文档 | 职责 |
|---|---|---|
| 契约 | [v1-contracts.md](v1-contracts.md) | API 路径/字段与组件契约 |
| 总体架构 | [architecture-overview.md](architecture-overview.md) | 模块职责、边界与演进索引 |
| 工程质量 | [engineering-standards.md](engineering-standards.md) | 目录/依赖、契约规则、测试门禁、安全与命名 |
| 使用入口 | [README.md](../README.md)、[README.zh-CN.md](../README.zh-CN.md) | 启动、登录、配置与文档导航 |
| 配置参考 | [.env.example](../.env.example)、[migrations/README.md](../migrations/README.md) | 环境变量与迁移清单 |
| 历史设计 | [v4-design.md](v4-design.md) 等 | 版本设计记录 |

## 8. 变更自检清单

- [ ] 已确认改动属于 generation / media / memory / governance 中哪个能力域。
- [ ] 已说明既有契约字段、默认 local/mock 的影响；无破坏性变更或已提供兼容方案。
- [ ] 新增 `/api/v1/*` 已有契约登记与 contract / integration 测试；没有恢复 billing、租户 RBAC 或 API Key 管理。
- [ ] 依赖方向未破坏：api → capabilities → domain ← infrastructure。
- [ ] 涉及 DB 有迁移编号、可空/默认值策略、回滚说明与 SQLite SCHEMA_SQL 同步。
- [ ] 未引入默认必选的真实外部依赖；缺失时显式 degraded，不伪造成功。
- [ ] 密钥不落库/日志/audit/payload；未新增硬编码凭据。
- [ ] 已运行 `pytest -q` 与 `scripts/demo_flows.py`；PG 可选测试状态已记录。
- [ ] 已同步 v1-contracts / architecture-overview / README / .env.example。
