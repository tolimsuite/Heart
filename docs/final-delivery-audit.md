# V1→V4 最终交付审计与收尾报告

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 文档状态：**历史交付审计记录（V1→V4，附 V5-1 增量核对）**。审计结论、上线检查表与已知限制保留原样；行为真相源以 openspec/specs/heart/ 与 openspec/specs/aid-studio/ 为准，工程门禁与工作流见 [engineering-standards.md](../../docs/engineering-standards.md)，契约见 [v1-contracts.md](v1-contracts.md)。
>
> **后续状态（2026-12-18）**：V5-2 生产就绪基线（PG 迁移执行器、生产 preflight、真实 PG 验收）与 V5-3 durable 任务队列已完成；原第 3 项 aid-studio 最小接入**暂缓（不是剔除），仅为规划占位、没有具体实现**。本文件保留 V1→V4 历史审计结论；当前上线检查还应结合 [v5-2-production-readiness.md](v5-2-production-readiness.md)、[v5-3-durable-task-queue.md](v5-3-durable-task-queue.md) 与 `scripts/production_preflight.py`。

## 1. 审计范围与结论

本次为最终交付审计，不新增业务大功能。审计确认默认 `MEMORY_GATEWAY_PROFILE=local` 可运行，V1→V4-4 既有测试通过，ProviderRequest 字段边界（无 raw_prompt、extra=forbid）保持冻结，未改 QualityGate.evaluate 必需字段、write_evaluate 既有字段、dedup_relation 既有必需字段。

## 2. 审计发现与已修复项

| # | 发现 | 处理 |
|---|---|---|
| 1 | Provider callback 在 AUTH/API_KEY/RBAC 开启时会被租户/API Key 中间件拦截（缺 Key 401 / RBAC 403） | `app/api/security_middleware.py` 对 `POST /api/v1/provider-callbacks/*` 做 provider callback 豁免：不要求 API Key/租户角色，不因租户 Header 冲突拦截；仍由 `ProviderCallbackService` 的 HMAC-SHA256 签名校验占位（配置 callback_signing_secret 时缺失/错误返回 401）与 provider+event_id 幂等约束保护。 |
| 2 | Provider callback receipt `payload_json` 原样保存完整 payload，可能含 raw_prompt/密钥字段 | 入库前调用 `sanitize_event_payload` 递归剔除 raw_prompt/secret/token/api_key/password/authorization/signature/credential 等敏感键；审计/事件 payload 仅保留安全摘要。 |
| 3 | API Key bootstrap 是否可被重复利用需锁定 | 审计确认并补测试：仅当 api_key 表全局无任何 Key 时，允许首次无 Key POST /api/v1/api-keys；一旦存在 Key，后续未认证请求 401 missing_api_key；明文仅在创建/轮换响应返回一次，列表/数据库只含 hash/prefix；创建/吊销/轮换审计不含明文。 |
| 4 | 冷热分层 `_has_created_at` 使用 SQLite 专用 `PRAGMA table_info`，在 PostgreSQL 下会失败或导致不分层 | 改为按受控表清单判断（task_run/audit_log/event_store/artifact/generation_task 均有 created_at），移除 PRAGMA；新增 PG SQL 翻译单测与无 PRAGMA 断言。 |
| 5 | 所有新增 /api/v1 端点是否均在文档登记缺少自动化校验 | 新增 `tests/contract/test_v4_contract_registration.py`，用 OpenAPI 路径与 docs/*.md + README 的路由形状比对，V1→V4 审计时既有全部 `/api/v1` 路由已在文档登记；V5-1 新增的 `POST /api/v1/tasks/{task_id}/cancel` 由同一反向校验与 `tests/contract/test_v5_1_contracts.py` 覆盖，当前全部 `/api/v1` 路由均已登记；并再次断言 ProviderRequest 字段集合与 extra=forbid。 |
| 6 | 降级状态与指标可观测性需补强验证 | 新增审计测试覆盖 event_bus/knowledge_graph/virus_scan/offline_eval/kms 缺配置时 /health.backends degraded+reason，以及 /metrics 关键计数分区存在、degraded 总体为 true。 |
| 7 | 策略全局激活仅 admin / 租户覆盖隔离 / dry-run 不变行为需额外锁定 | 新增审计测试覆盖 editor 全局激活 403、admin 成功、global 继承与租户 override 隔离、跨租户激活 403；既有 V4-4 测试覆盖 dry-run、损坏回退与回滚。 |
| 8 | 冷热归档失败不得丢失或错误标记热数据 | 新增失败注入单测：archive insert 抛错时 run degraded/errors 且原 task_run 仍 hot、archive 表无记录、原行仍存在；正常执行路径仍保持 archive 成功后标 cold。 |

## 3. 已验证契约与安全边界

- 所有 /api/v1/* 路由（含 V4-4 策略/冷热/KG 端点）已在 docs/v1-contracts.md 或 v2/v3/v4 文档登记（自动反向依赖测试）。
- API Key hash/prefix 存储、创建/轮换仅一次明文、列表无明文/hash；bootstrap 仅首次。
- 事件 payload 脱敏（raw_prompt/密钥/签名去除）；Webhook 签名密钥仅环境变量；Provider callback receipt 脱敏；audit detail 不含密钥/完整敏感原文。
- 既有默认 local/mock 路径、V1–V4-4 契约/行为不变；未改 ProviderRequest、QualityGate.evaluate 必需字段、write_evaluate 既有字段、dedup_relation 必需字段。
- 架构图已含 Mermaid flowchart 与 ASCII 文本兜底（docs/architecture-overview.md 第 2 节），本次复核保持两种格式完整。
- V5-1 增量（生成幂等提交 `Idempotency-Key`、`POST /api/v1/tasks/{task_id}/cancel`、`task.canceled` 事件与画布 `canceled` 状态、RBAC `task:cancel`）已通过新增 unit/contract/integration/demo 验证；`ProviderRequest`、`QualityGate.evaluate` 必需字段、`write_evaluate` 既有字段、`dedup_relation` 既有必需字段均未改；默认 local/mock 路径保持。
- 规范对齐：本审计为历史记录，后续行为变更须先走 openspec/config.yaml 约定的 OpenSpec 工作流；文档分层与门禁见 [engineering-standards.md](../../docs/engineering-standards.md)。

## 4. 生产上线前检查表（Checklist）

- [ ] 设置 `MEMORY_GATEWAY_PROFILE` 为生产配置而非 local；确认 `MEMORY_GATEWAY_AUTH_ENABLED=true`、`MEMORY_GATEWAY_RBAC_ENABLED=true`、`MEMORY_GATEWAY_API_KEY_AUTH_ENABLED=true`、`MEMORY_GATEWAY_TENANT_ENFORCEMENT_ENABLED=true`。 启动前运行 `scripts/production_preflight.py` 并通过；`MEMORY_GATEWAY_PROFILE=production|prod` 时 `create_app()` 会自动 fail-closed 校验。
- [ ] `MEMORY_GATEWAY_KMS_BACKEND=vault|env` 并设置 `MEMORY_GATEWAY_KMS_STRICT_MODE=true`；通过 Vault/Secret Manager 注入 `KMS_VAULT_TOKEN`、`MEMORY_GATEWAY_API_KEY_PEPPER`、provider/judge/webhook 等密钥，不落库/日志/audit/event。
- [ ] `MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=false` 且清理 `MEMORY_GATEWAY_URL_FETCH_ALLOWED_HOSTS` 中的 localhost/私网地址；生产 Webhook 仅 HTTPS 并启用签名。
- [ ] 设置 `MEMORY_GATEWAY_DB_URL` 指向 PostgreSQL + pgvector，使用连接池/多可用区主备/只读副本/PITR，先运行 `scripts/migrate_postgres.py` 执行并核对 migrations 001–012（含 V5-1 `idempotency_record` 与 V5-3 `task_queue_job`，可按 migrations/README.md 回滚）；确认备份恢复演练。
- [ ] 设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 跑可选 PostgreSQL/pgvector 集成测试（本地无 PG 环境时必须记为发布前阻断项）；未设置时相关用例 skip。
- [ ] Redis 使用 Sentinel/Cluster 并确认限流/缓存降级策略；对象存储启用版本化/跨区域复制/生命周期；Kafka/RabbitMQ/NATS 多副本；Worker 独立部署并配置重试/幂等/DLQ 告警。
- [ ] 开启事件总线/Webhook 所需签名与环境参数，验证 DLQ/replay、Webhook 投递日志与限流 429；配置告警。
- [ ] 启用数据保留策略与删除权流程，验证 dry-run 后执行与审计；验证冷热分层 dry-run/归档后缀名与恢复流程。
- [ ] 验证 `/health` 无生产非预期 degraded；`/metrics` 计数正常；`/api/v1/tasks/{id}/audit`、`/api/v1/events/dlq`、`/api/v1/webhooks/deliveries` 可排障；日志无密钥/raw_prompt。
- [ ] 使用真实依赖（Vault/ClamAV/Graphiti/Neo4j/Qdrant/Redis/外部 broker/媒体模型/Judge）逐项验收；缺依赖时必须显式 degraded 回退，不得伪造成功。
- [ ] 多区域部署确认租户数据驻留、主备切换、灾备 RPO/RTO、回滚策略和人员值班；确认 `pytest -q` 与 `scripts/demo_flows.py` 在发布候选版本全绿。

## 5. 剩余风险与已知限制

- 未设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL`，真实 PostgreSQL/pgvector 集成测试本次按 skipif 跳过，必须在部署前补跑（仅通过 SQL 翻译单测不能替代真实 PG 验证）。
- 外部 broker、Vault、ClamAV、Graphiti、Neo4j、Qdrant、Mem0、真实媒体模型/Judge 的可选适配器在无依赖/无凭据时仅验证本地回退与 degraded；真实环境连通性/性能/权限仍需验收。
- 跨模态记忆（image/audio/video/document/entity/relation）目前为类型/元数据占位，未接入视觉/音频/视频向量模型；知识图谱 graphiti/neo4j 为占位适配，local 表仅基础实体/关系查询，未做图算法与大规模迁移。
- 冷热分层为归档表 + storage_tier 标记 + archive_uri 占位，未实现真实跨区域对象搬迁、热表物理清理与自动恢复；冷数据仍完整保留在热表或归档 JSON。
- 策略引擎业务接线目前以 VideoPipeline 语义去重阈值优先读取 tenant dedup 策略为主，其他策略通过统一读取接口对外可用，后续可按需将更多现有阈值迁移为策略读取。
- 所有本地验证无外网访问；真实生产依赖与合规认证需在部署环境中完成。
