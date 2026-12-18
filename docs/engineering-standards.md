# 工程规范（memory-gateway × aid-studio）

> 状态：现行工程标准（v1，2026-12）。本文件位于仓库根 `docs/`，与 [openspec/config.yaml](../openspec/config.yaml) 配套。
> 适用：`memory-gateway/` 与同级 `../aid-studio/`；任何改变行为的改动先走 OpenSpec 变更流程，本文件不替代各能力域 spec。
>
> 当前实施状态（2026-12-18）：V5-1/V5-2/V5-3/V5-4 已完成；V6-1 数据治理与规模化首阶段已完成（策略阈值接线、归档恢复/清理、容量探针）；V6-2 完成激活态 quality pass 阈值、modality 检索、KG neighbors、真实 PDQ 指纹、PG/并发探针；V7-1 完成 Doubao caption/summary/embedding 真实适配器与 mock 契约；默认 `task_engine=synchronous`，可选 `queue`（旧进程内）/`durable`（数据库租约队列 + 独立 Worker）；V5-2 新增 `scripts/migrate_postgres.py`、`scripts/production_preflight.py` 与 `app/config/preflight.py`；V5-4 新增 `/metrics?format=prometheus`、`/alerts` 与 `app/observability/{alerting,prometheus,snapshot}.py`。**aid-studio 最小接入仅为规划占位，当前没有具体实现/接线代码，暂缓（不是剔除）**。

## 1. 目录结构与分层

### 1.1 memory-gateway 分层目录

```text
memory-gateway/
├── app/
│   ├── api/v1/                  # HTTP 协议转换：路由、参数绑定、响应形状（不含业务规则）
│   ├── application/             # 用例与编排：orchestration、prompt、video、memory、dedup、quality、
│   │                            # routing、events、security、compliance、eval、billing、policy、storage、
│   │                            # knowledge_graph、response
│   ├── domain/                  # models、enums、errors、policies、ports（无框架/基础设施依赖）
│   ├── infrastructure/          # persistence、vector、memory、providers、tasks、media、dedup、quality、
│   │                            # storage、cache 等适配器实现
│   ├── observability/           # 审计、指标、结构化日志
│   ├── config/settings.py       # Settings 与 MEMORY_GATEWAY_* 环境变量默认值
│   ├── container.py             # 组合根：选择并装配 adapter/service
│   ├── main.py                  # FastAPI app、路由注册、/health、/metrics
│   └── worker.py                # 可选后台 worker 入口
├── configs/                     # harness、models、policies、quality 的本地声明式配置
├── migrations/                  # PostgreSQL 增量迁移（回滚说明见 migrations/README.md）
├── scripts/                     # demo_flows.py 一键演示、migrate_postgres.py、production_preflight.py
├── tests/{unit,contract,integration,e2e}/
├── docs/                        # 契约、总体架构、历史设计、审计
└── openspec -> ../openspec      # 规范入口（规范正文位于仓库根 openspec/）
```

- `api` 只做协议转换；`application` 承载用例编排；`domain` 放纯模型、错误、策略与端口；`infrastructure` 实现端口与外部 IO。
- `app/container.py` 是唯一组合根：应用/基础设施选择都在这里完成，application 不按配置 import 具体 adapter。
- 新增能力域前先确认 [openspec/specs/memory-gateway/](../openspec/specs/memory-gateway/) 是否已有同义能力；不得另造重复域。

### 1.2 aid-studio 最小接入结构（规划占位，当前未实现）

```text
aid-studio/
├── frontend/web/                     # Next.js 创作端（本地画布工作台）
│   ├── app/canvas/                   # 画布工作区路由
│   ├── components/studio/canvas/     # StudioCanvas、节点卡片/预览（generation/video 展示点）
│   ├── utils/api.ts                  # 客户端 API Base（开发 /url，生产同源 /aid）
│   ├── utils/canvas.ts、generation.ts、media.ts
│   └── .env.example                  # NEXT_PROXY_TARGET 等前端开发代理配置
├── aid-business/                     # Java 业务接口层（Canvas 等 Controller）
├── aid-interface/、aid-common/       # 领域服务与公共组件
├── aid-admin/src/main/resources/application.yml  # 本地 8080，standalone 配置
└── doc/memory-gateway-integration.md # 网关接入说明（本规范配套）
```

- aid-studio 的最小接入范围：**画布展示与 API 客户端适配**。不新增登录、租户、配额、充值、钱包或付费入口。
- 当前 aid-studio 画布的自有后端链路保持不变；memory-gateway 接入以“可选适配器 + 服务端/同源代理”为边界，落地时另立 OpenSpec change。
- 浏览器端不保存网关密钥，不直连 memory-gateway 的数据库；只通过同源代理或服务端调用 `/api/v1/*`、`/health`、`/metrics`。
- 接入展示点：`generation-node`（生成节点结果/状态）、`video-node`（拆解/视频节点状态）、`memory-panel`（记忆召回/写入/候选，规划能力，当前未实现）。

## 2. 依赖方向与边界规则

```text
api → application → domain ← infrastructure
          ↑               ↑
          └── 仅通过 domain/ports 接口 ──┘
container.py（组合根）负责把 infrastructure adapter 注入 application/domain 端口
```

1. `app/domain/**` 禁止 import fastapi、sqlalchemy、httpx、app.application、app.infrastructure、app.api。
2. `app/application/**` 不得直接 import `app.infrastructure` 或 `app.api`；通过 domain 端口或鸭子类型参数获取能力。
3. `app/infrastructure/**` 不得 import `app.application` 或 `app.api`。
4. `app/api/**` 不得 import `app.infrastructure`；只依赖 application 服务与 `app.api.v1.deps`。
5. 以上规则由 [tests/unit/test_architecture.py](../memory-gateway/tests/unit/test_architecture.py) 自动校验。
6. aid-studio 侧只允许服务端适配器/同源代理调用 memory-gateway 的 `/api/v1/*`、`/health`、`/metrics`；不直接访问网关 SQLite/PostgreSQL，不把网关密钥写入前端 bundle。
7. 跨项目边界：memory-gateway 不 import aid-studio 的内部模型；aid-studio 不复制网关的 memory/dedup/quality 规则；两边通过 API 契约交互。

## 3. 契约冻结与变更规则

- **契约按行为/字段冻结，不按文件路径冻结**：移动/重命名文件或目录不构成契约变更；路径、HTTP 方法、请求字段、必需响应字段的语义变化才是契约变更。
- `/api/v1/*` 既有路径、请求字段、必需响应字段不得删除、重命名、改类型；新增字段只能可选、向后兼容。
- 冻结边界（不得破坏）：
  - `ProviderRequest` 字段固定为 `task_id`、`trace_id`、`provider`、`model`、`prompt`、`params`、`metadata`；无 `raw_prompt`，`extra="forbid"`。
  - `QualityGate.evaluate` 的必需输出字段：`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`。
  - `write_evaluate` 既有必需字段、`dedup_relation` 既有必需字段。
- 任何新增 `/api/v1/*` 端点必须同时具备：
  1. 在 `memory-gateway/docs/v1-contracts.md` 的契约登记（可由路由反向校验测试覆盖）；
  2. 租户隔离（跨租户 404/403，不泄露存在性）；
  3. RBAC 权限映射（`app/application/security/rbac.py`）与 API Key scope 语义；
  4. contract 测试（OpenAPI/路由/字段）与至少一条 integration 测试。
- 默认 local/mock 行为不可回退；真实依赖相关的新行为归为可选、默认关闭或显式配置；`.env.example`、`Settings` 默认值、`README.md`、`v1-contracts.md` 四处同步。
- 契约文档： [memory-gateway/docs/v1-contracts.md](../memory-gateway/docs/v1-contracts.md)；行为真相源： [openspec/specs/memory-gateway/](../openspec/specs/memory-gateway/)。

## 4. 测试与验收门禁

默认本地门禁（每次变更必须全部通过，不访问外网）：

```powershell
cd memory-gateway
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/demo_flows.py
```

1. `pytest -q` 必须通过，包含 `tests/contract/`：`test_api_contracts.py`、`test_component_contracts.py`、`test_data_contracts.py`、`test_media_contracts.py`、`test_v4_contract_registration.py`、`test_v5_1_contracts.py`。
2. `scripts/demo_flows.py` 必须以退出码 0 完成；包含既有 V1–V4 步骤与 V5-1 幂等/取消演示。
3. `tests/unit/test_architecture.py` 必须通过（依赖方向门禁）；新增能力域不得绕过。
4. 新增行为至少包含 unit / contract / integration / demo 四类验证；文档变更至少运行上述两条命令确认无回归。
5. **PostgreSQL 可选测试补跑要求**：真实 PG/pgvector 用例由 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 控制 skipif；本地未设置时允许 skip，但发布/上线前必须在 PostgreSQL 环境补跑 `tests/integration/test_v2_3_optional_backends.py`、`tests/integration/test_v5_2_postgres_readiness.py`（V5-3 的 durable 测试另见 `tests/integration/test_v5_3_durable_task_queue.py`），并在交付记录中注明“已补跑”或“阻断待补跑”。仅 SQL 翻译单测不能替代真实 PG 验证。
6. 真实外部依赖（Vault、ClamAV、Graphiti、Neo4j、Qdrant、Mem0、Redis、Kafka/RabbitMQ/NATS、真实模型/Judge）不可作为默认 local 门禁前置；适配器缺依赖时必须显式 degraded 并回退本地，不得伪造成功。
7. aid-studio 只在文档/规范层改动时不强制构建；若后续变更触及 aid-studio 代码，按其现有 `frontend/web` 的 `npm run typecheck`、`npm test` 及 Java 侧既有编译方式验证，且不恢复已剔除的企业功能。

## 5. 安全与降级规则

- **密钥**：只从环境变量 / Secret Manager 读取（如 `MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET`、`KMS_VAULT_TOKEN`、`MEMORY_GATEWAY_API_KEY_PEPPER`、`LLM_JUDGE_API_KEY` 等），不得落库、写日志、进入 audit detail、事件 payload 或响应回显。
- **KMS**：`MEMORY_GATEWAY_KMS_BACKEND=local|env|vault`；`MEMORY_GATEWAY_KMS_STRICT_MODE=true` 时缺失依赖/凭据 fail-closed，禁止静默降级；非 strict 时才允许显式 degraded 回退本地哈希。
- **degraded**：任何真实后端/依赖不可用（缺配置、缺依赖、连接/执行失败）必须显式 `degraded=true` + 脱敏 reason，写入 `/health.backends` 与 `backend.degraded` 审计，并回退到本地/mock/rule；不得返回伪造成功。
- **防污染**：用户输入先分类（chitchat/test/invalid 不入库；system/harness/enhanced_prompt 禁入长期记忆）；`write_evaluate` 先评估后写入；灰区进 `memory_candidate`/quarantine；支持按 task/batch 撤销；低置信度不晋升。
- **Prompt 安全**：原始 Prompt 必经增强 + Harness + 校验；Prompt 注入/越狱与记忆投毒守卫默认开启，命中高危拒绝、中危隔离并审计（不记录敏感原文）；`ProviderRequest` 永远无 `raw_prompt`。
- **URL SSRF**：`UrlGuard` 默认只允许 http(s)，拒绝 metadata/链路本地地址；生产必须设置 `MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=false` 并清理私网 allowlist；Webhook 生产仅 HTTPS 并启用签名。
- **API Key**：只存 hash/prefix，明文只在创建/轮换响应返回一次；保护 `X-API-Key` / `Authorization: Bearer`；轮换/吊销立即失效；bootstrap 仅当全库无 Key 时允许首次创建；API Key 绑定 role+scopes，受 RBAC 与 scope 双重校验。
- **租户隔离**：所有 `/api/v1/*` 查询/写入/取消/重放按身份 tenant 过滤；跨租户 404/403；声明冲突 403；默认 local 无身份时回退 `tenant_demo`/`user_demo`。
- **限流**：`MEMORY_GATEWAY_RATE_LIMIT_ENABLED=true` 时超限 429 + Retry-After；Redis 不可用显式 degraded 回退内存。
- **默认安全开关**：`MEMORY_GATEWAY_PROFILE=local` 仅用于本地开发；生产 checklist 要求 AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS 开启并关闭 localhost URL 白名单（见 `docs/final-delivery-audit.md`）。

## 6. 命名与代码风格

- **能力域命名**：memory-gateway 固定 10 个：`generation`、`prompt-harness`、`video-decompose`、`memory-service`、`dedup`、`quality-gate`、`routing-provider`、`events-webhooks`、`security-compliance`、`platform-governance`；aid-studio 固定 4 个：`canvas`、`generation-node`、`video-node`、`memory-panel`。规范文件路径使用 `openspec/specs/<project>/<capability>/spec.md`。
- **组件/适配器后缀**：沿用现有语义后缀，不因文档整理改名——`*ProviderAdapter`（上游适配）、`*Backend`（记忆/时序/向量后端）、`*Store`（对象/向量存储）、`*Repository`（任务仓储）、`*Service`（应用服务）、`*Engine`（任务/Harness 引擎）、`*Fingerprinter` / `*Evaluator` / `*Deduper`（去重与质量适配）。
- **配置文件**：环境变量统一使用 `MEMORY_GATEWAY_*` 前缀读取（第三方已有约定如 `REDIS_URL`、`QDRANT_URL`、`MINIO_*`、`S3_*`、`*_API_KEY` 除外）；文档中配置名必须写全名并带反引号，不得使用省略前缀的简写。
- **配置默认值**：默认保持 `MEMORY_GATEWAY_PROFILE=local`、SQLite、本地对象存储、Mock/rule 质量与 Judge、mock 媒体节点；新开关默认关闭或仅显式启用时生效；不得把真实外部依赖写成默认必选。真实后端配置缺失时回退并 degraded。
- **术语**：组件对齐术语统一写 **`proven-audit`**（历史文档中 proven 与 audit 之间多一个 a 的旧拼写已废弃并统一为本写法；既有代码标识 `ProvenaAuditFingerprinter` / `provena_audit` 保持兼容，不在文档整理中改代码）。向量后端写 `pgvector`；`Qdrant` 始终描述为**可选**，不是默认依赖。
- **迁移规则**：PostgreSQL 增量迁移按 `migrations/NNN_<version>_<topic>.sql` 递增编号；必须 `IF NOT EXISTS` / 可重复执行、只做加法（可空列或带默认值），不得修改/删除既有必需列；SQLite 同步 `app/infrastructure/persistence/database.py` 的 `SCHEMA_SQL`/`_ensure_columns`；每个迁移在 `migrations/README.md` 记录用途、可空/默认策略与回滚 SQL/说明。当前最新为 `011_v5_1_task_idempotency.sql`。
- **错误与拒绝**：使用既有 `GatewayError` 结构（`error.code/message/details`）；拒绝/降级审计不得记录敏感原文或密钥；失败不得伪装成成功。
- **Python 风格**：Python 3.11+，Pydantic v2；`from __future__ import annotations` 与类型标注；application 服务以关键字参数构造注入依赖；新增函数保持与现有模块一致命名，不新增跨层捷径。

## 7. OpenSpec 变更工作流

所有会改变行为、契约、配置或默认路径的需求都走同一流程（手动规范，不依赖外网 CLI）：

1. **explore**：先读 [openspec/specs/](../openspec/specs/) 对应能力域、`docs/v1-contracts.md` 与相关 design；在 `openspec/changes/<change-id>/explore.md`（可选）记录现状、影响面、待决问题。
2. **propose**：创建 `openspec/changes/<change-id>/proposal.md`——写动机、变更内容、受影响能力域（只能引用已有 10+4 个域）、是否影响既有契约字段/默认 local/mock/demo、兼容性风险与回滚方案。
3. **review**：补齐 `design.md`（目录落位、依赖方向、迁移编号/可空默认/回滚、local/mock 保持、安全与降级、测试策略）与 `specs/<project>/<capability>/spec.md`（`## ADDED Requirements` / `## MODIFIED Requirements`，每条 Requirement 至少一个 `#### Scenario:`，使用 GIVEN/WHEN/THEN，覆盖正常/降级/拒绝）；评审通过后才可进入 apply。
4. **apply**：按 `tasks.md` 的 checkbox 逐项实现；每项 2–5 分钟可独立验证；必须包含 unit/contract/integration/demo 与文档同步任务（v1-contracts、architecture-overview、README、.env.example、migrations/README.md）。
5. **verify**：运行 `pytest -q`（含 contract）与 `scripts/demo_flows.py`；核对冻结字段、默认 local 路径、租户/RBAC 与文档登记；PG 可选测试按门禁补跑并记录。
6. **archive**：变更被接受后把 `specs/**` 的增量合并回 `openspec/specs/`（保持“行为真相源”），在 `tasks.md` 勾选全部任务，并将变更移入 `openspec/changes/archive/<yyyy-mm-dd>-<change-id>/`；契约与架构文档同步更新。未完成/回滚的变更保留在 `changes/` 并标注状态。

变更件结构：

```text
openspec/changes/<change-id>/
├── proposal.md
├── design.md
├── tasks.md
└── specs/<project>/<capability>/spec.md
```

已完成的变更记录：`openspec/changes/v5-1-task-idempotency-cancel/`（V5-1 生成幂等与任务取消；状态已完成，保留在 `changes/` 便于审计；对应主规格见 `openspec/specs/memory-gateway/generation/spec.md` 与 `video-decompose` / `events-webhooks` / `security-compliance` / `platform-governance`）。后续接受的变更按第 7 节移入 `openspec/changes/archive/<yyyy-mm-dd>-<change-id>/`。

## 8. 文档分层地图

| 层级 | 文档 | 职责（冲突时优先级从高到低） |
|---|---|---|
| 行为真相源 | [openspec/specs/](../openspec/specs/) | 各能力域当前必须满足的 Requirement / Scenario；评审、实现与验收的第一依据。 |
| 契约 | [memory-gateway/docs/v1-contracts.md](../memory-gateway/docs/v1-contracts.md) | API 路径/字段、组件契约、冻结边界与可选增量；API 契约与规格不一致时以契约为准并回补规格。 |
| 总体架构 | [memory-gateway/docs/architecture-overview.md](../memory-gateway/docs/architecture-overview.md) | 三层架构、模块职责、闭环、边界、选型基线与演进索引；不复制配置长表。 |
| 工程质量 | [docs/engineering-standards.md](engineering-standards.md) | 目录/依赖边界、契约规则、测试门禁、安全与降级、命名、工作流与文档地图。 |
| 历史演进设计 | [v2-design.md](../memory-gateway/docs/v2-design.md)、[v3-design.md](../memory-gateway/docs/v3-design.md)、[v4-design.md](../memory-gateway/docs/v4-design.md) | 版本设计记录与验收依据；当前行为以 openspec/specs 与 v1-contracts 为准。 |
| 审计 | [final-delivery-audit.md](../memory-gateway/docs/final-delivery-audit.md) | 历史交付审计、上线检查表、已知限制；不是新行为的规格来源。 |
| 使用入口 | [README.md](../memory-gateway/README.md) | 启动、demo、测试、aid-studio 本地接入命令与文档导航；不复制架构全文。 |
| 配置参考 | [.env.example](../memory-gateway/.env.example)、[migrations/README.md](../memory-gateway/migrations/README.md) | 环境变量默认值与迁移清单/回滚说明；须与 Settings 一致。 |
| aid-studio 接入 | [doc/memory-gateway-integration.md](../../aid-studio/doc/memory-gateway-integration.md) | API Base、CORS/dev proxy、generation/video/memory 展示点与 aid-studio 边界。 |
| 规范配置 | [openspec/config.yaml](../openspec/config.yaml) | OpenSpec context 与 proposal/specs/design/tasks 规则。 |

**冲突处理**：行为以 `openspec/specs` 为准；API/组件字段以 `v1-contracts.md` 为准；架构说明以 `architecture-overview.md` 为准；历史设计、README、审计中的旧描述如与前三者冲突，按“改文档不改行为”的原则修订并回链，而不是反向改契约。

## 9. 变更自检清单

- [ ] 已指明能力域（memory-gateway 10 域 / aid-studio 4 域之一或多个），未发明重复域。
- [ ] 已说明既有契约字段、默认 local/mock、demo 的影响；无破坏性变更或已提供兼容方案。
- [ ] 新增/修改 `/api/v1/*` 已登记契约、租户隔离、RBAC/scope 校验，并有 contract + integration 测试。
- [ ] 依赖方向未破坏：api → application → domain ← infrastructure。
- [ ] 涉及 DB 有迁移编号、可空/默认值策略、回滚说明与 SQLite SCHEMA_SQL 同步。
- [ ] 未引入默认必选的真实外部依赖；缺失时显式 degraded，不伪造成功。
- [ ] 密钥不落库/日志/audit/payload；未新增硬编码凭据。
- [ ] 已运行 `pytest -q` 与 `scripts/demo_flows.py`；PG 可选测试状态已记录。
- [ ] 已同步 v1-contracts / architecture-overview / README / .env.example（及 migrations/README.md）。
- [ ] 未恢复 aid-studio 登录/租户/配额/充值；未在 memory-gateway 重做完整 C 端画布。
