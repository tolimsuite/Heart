# V4-1 多租户隔离、RBAC / API Key、限流与账单用量设计

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> **文档状态：历史演进设计记录（V4）**。本文保留 V4 各子版本的设计与验收记录；当前实现行为以 openspec/specs/heart/ 与现行契约 [v1-contracts.md](v1-contracts.md) 为准，本文与现行规格/契约冲突时以现行规格/契约优先。工程门禁见 [engineering-standards.md](../../docs/engineering-standards.md)。

## 1. 目标与兼容边界

V4-1 在 V1–V3 之上增强多租户安全与用量治理，默认 MEMORY_GATEWAY_PROFILE=local 行为保持不变：所有新开关默认关闭（RBAC/API Key 认证/限流/计费），本地开发未提供身份时退回 settings.default_tenant_id / default_user_id（tenant_demo / user_demo）。既有 /api/v1/* 路径与必需响应字段不变；ProviderRequest 无 raw_prompt 且 extra=forbid、QualityGate.evaluate 必需输出字段、write_evaluate、dedup_relation 既有必需字段未改。

## 2. 配置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| MEMORY_GATEWAY_AUTH_ENABLED | false | 开启后要求显式身份（API Key 或可信 X-Tenant-Id/X-User-Id Header），缺失返回 401 |
| MEMORY_GATEWAY_RBAC_ENABLED | false | 开启后按角色/scope 校验权限，未授权 403 + audit |
| MEMORY_GATEWAY_API_KEY_AUTH_ENABLED | false | 要求 X-API-Key 或 Authorization: Bearer |
| MEMORY_GATEWAY_RATE_LIMIT_ENABLED | false | 请求限流开关 |
| MEMORY_GATEWAY_RATE_LIMIT_RPM | 600 | 每 tenant+user 每分钟滑动窗口上限 |
| MEMORY_GATEWAY_BILLING_ENABLED | false | 计费/定价统计开关（用量查询仍可用） |
| MEMORY_GATEWAY_BILLING_CURRENCY | USD | 账单币种 |
| MEMORY_GATEWAY_BILLING_PRICE_TABLE_PATH | 空 | 可选本地价格表 JSON；缺失/损坏回退默认价格并 degraded |
| MEMORY_GATEWAY_TENANT_ENFORCEMENT_ENABLED | true | 租户上下文强制/隔离校验（默认开启） |
| MEMORY_GATEWAY_KMS_BACKEND | local | local / vault / env；vault/env 缺配置或依赖时显式 degraded 回退本地哈希 |
| KMS_VAULT_URL | 空 | Vault 地址（仅环境变量） |
| KMS_VAULT_TOKEN | 空 | Vault Token（仅环境变量，不落库/日志/audit detail） |

## 3. 统一租户上下文

新增 app/api/security_middleware.py::SecurityContextMiddleware（只作用于 /api/v1/*）：

1. 解析 body JSON 中的显式 tenant_id/user_id/project_id/canvas_id（注意：Pydantic 默认值不算声明）、query 参数、X-Tenant-Id/X-User-Id/X-Project-Id/X-Canvas-Id 与路径 /tenants/{tenant_id}；API Key 绑定的 tenant/user 也是强声明。
2. 同一维度出现多个不同值时返回 403 tenant_conflict/user_conflict/project_conflict/canvas_conflict，绝不静默覆盖。
3. API Key 鉴权成功时，请求中的 tenant/user 声明必须与 Key 绑定一致，否则 403；无效/过期/吊销 Key 返回 401，不回显敏感细节。
4. 默认 local 模式（所有开关关闭）没有显式身份时使用 default tenant/user；有 Header/body 声明时使用该 tenant/user，因此可以安全地测试不同租户隔离。
5. 解析后的 tenant/user 注入已知 Pydantic 请求体（仅当原 body 未显式提供）和 query（供 V2–V4 既有参数读取），并写入 request.state.identity 与 ContextVar；所有审计/资源查询使用该上下文。
6. 资源层隔离：tasks/audit 按 task tenant 校验；video _video/segments、memory get/lineage/update/delete/candidate promote/revoke/review、version tree/diff、eval run get/list/compare、calibration apply、quality reviews、harness profiles、quota/usage、billing/costs、api keys 均按 tenant 过滤/校验；跨租户返回 404/403。user_id 可见性在 quota/usage/billing/api-keys 查询中限制非特权角色查看他人数据；project/canvas 声明冲突也会拒绝。

## 4. RBAC

app/capabilities/governance/security/rbac.py 定义 owner/admin/editor/viewer/auditor 与权限：生成/拆解提交 generation:submit、video:submit；记忆 memory:read/write/review（去重复核走 memory:review）；质量 quality:read/review；评测/校准 eval:read/write、calibration:read/apply；Harness harness:read/manage；用量/账单 quota:read、billing:read；API Key apikey:read/manage；其他 task:read、video:read、models:read、provider:read/callback。

owner/admin 拥有全部权限；editor 可提交与审核但不可管理 Harness/API Key；viewer 只读；auditor 增加审核/复核权限。角色来源：API Key 绑定 role > X-Role Header；开启 RBAC 且未提供时为 viewer（最小权限）。未授权返回 403 forbidden，写 audit rbac.denied（只记录 role/method/path/permission/reason），并计入 metrics。API Key 的 scopes 非空时额外要求 permission 在 scopes 内（* 通配）。

## 5. API Key

- 表 api_key 仅存 key_hash（sha256，可带 env pepper）与 key_prefix、绑定 tenant_id/user_id/role/scopes_json/status/expires_at/rotated_from；不存明文。
- app/capabilities/governance/security/api_keys.py::ApiKeyService：create（仅创建响应返回一次明文 api_key/key）、list（过滤 hash/明文）、authenticate（检查 active、expires、更新 last_used_at）、revoke、rotate。
- 管理端点（仅追加）：GET /api/v1/api-keys、POST /api/v1/api-keys、DELETE /api/v1/api-keys/{key_id}、POST /api/v1/api-keys/{key_id}/rotate。租户隔离；失败写 audit auth.failed、api_key.created/revoked/rotated（detail 不含明文/hash/token）。
- API Key 认证开启但尚无任何 key 时，允许通过 POST /api/v1/api-keys 引导创建首个管理 key（bootstrap），之后必须携带有效 Key。
- KMS env 使用环境变量 MEMORY_GATEWAY_API_KEY_PEPPER 或 API_KEY_PEPPER；vault 懒加载 hvac，缺凭据/依赖/接口不可用则显式 degraded 回退本地 sha256（backend_status.kms）。

## 6. 限流、配额与账单

- app/capabilities/governance/security/rate_limit.py::RateLimiter：60 秒滑动窗口（等效令牌桶占位），按 tenant_id:user_id 分桶；Redis 可用时懒加载 redis 进行 INCR/EXPIRE，异常自动回退内存并标记 degraded；超限 429 + Retry-After，audit rate_limit.exceeded，metrics rate_limit.exceeded。
- model_usage 新增可空/TEXT 或默认列：task_id、harness_version、canvas_id、currency（默认 USD）；QuotaService.record 扩展可选参数并保持旧调用兼容；Orchestrator 调用记录 task_id/harness_version/canvas_id/currency，同时保留原有 token/duration/cost/calls 口径，不引入第二套冲突计数。
- app/capabilities/governance/billing/usage.py::UsageBillingService：
  - /tenants/{tenant_id}/usage：tenant/project/user 过滤，calls/tokens/duration_ms/cost_placeholder/priced_cost_placeholder；windows day/month/all；remaining 调用/时长/token 额度；storage 占位（artifact 数/字节、memory item 数、objects_count）；quota checkout。
  - /tenants/{tenant_id}/billing/summary：币种、窗口、usage、by_provider_model 细分、price_table 来源/降级状态、billing_enabled。
  - /billing/costs?group_by=tenant|project|model|day：租户上下文内聚合 calls/tokens/duration/cost/priced_cost、task_count、harness_versions；无效 group_by 422；无数据空数组和 0 totals。
  - 价格表为可选本地 JSON（models: {"provider/model": {"per_1k_tokens","per_call","per_second"}}，default 可设默认价）。缺失/损坏回退 default 并写 degraded reason price_table_fallback:default:<Error>，backend_status.billing degraded，不阻止启动。
- /metrics 追加 billing_usage、api_keys 可选计数；/health.backends 追加 auth/rbac/api_key_auth/rate_limit/kms/billing 状态。

## 7. 数据与迁移

新增 migrations/007_v4_1_tenant_security_billing.sql 与 SQLite schema 同步：api_key 表及 model_usage 附加列（canvas_id/harness_version/task_id TEXT 可空、currency TEXT NOT NULL DEFAULT 'USD'）；所有新增字段可空或有默认值，SQLite/PG 兼容。

## 8. 验证

新增 tests/unit/test_v4_1_security_billing.py 与 tests/integration/test_v4_1_tenant_security_billing.py，覆盖：配置/env、角色权限矩阵、API Key hash/前缀/认证/吊销/轮换/租户隔离、限流 429/Retry-After/Redis 回退、跨租户 tasks/audit/memory/dedup/review/eval/harness/usage/billing/api-keys 拒绝与冲突 403、用量/billing/cost group_by 聚合、价格表缺失 degraded。保留既有 V1–V3 全部测试与 demo。


## 9. V4-2 事件总线、Webhook 投递、死信/幂等消费与画布节点状态同步

### 9.1 配置

`MEMORY_GATEWAY_EVENT_BUS_BACKEND=local|redis|kafka|rabbitmq|nats`（默认 local）、`MEMORY_GATEWAY_EVENT_BUS_ENABLED=true`、`MEMORY_GATEWAY_WEBHOOK_ENABLED=false`、`MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET=`、`MEMORY_GATEWAY_WEBHOOK_TIMEOUT_MS=5000`、`MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES=3`、`MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS=500`、`MEMORY_GATEWAY_DLQ_ENABLED=true`、`MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false`、`REDIS_URL=`、`KAFKA_BOOTSTRAP_SERVERS=`、`RABBITMQ_URL=`、`NATS_URL=`。签名密钥只从环境变量读取，不落库/日志/audit detail/事件 payload。

### 9.2 统一事件模型与发布

- `app/domain/models/events.py::EventEnvelope`：event_id、event_type、event_version、tenant_id、user_id、project_id、canvas_id、task_id、trace_id、timestamp、payload、idempotency_key、source；所有事件必须有 tenant_id。
- `app/capabilities/governance/events/bus.py::EventBusService`：事件写入本地 `event_store` 表（payload_json 脱敏：递归剔除 raw_prompt/secret/token/api_key/password/authorization/signature/credential 等键并截断超长字符串），再 best-effort 派发给进程内 consumer 与 webhook；发布失败只记 degraded/audit/metrics，不抛给主链路。
- 已接入事件：generation API 发布 task.created/running + 终态 task.succeeded/failed/partial/timeout、generation.completed、generation.quality_failed、quality.review.required；video decompose API 发布 task.created/queued/running/终态、video.decompose.completed（options 中 project_id/canvas_id 进入事件）；memory API 发布 memory.written/quarantined/promoted/revoked/forgotten、dedup.suspected/reviewed；quality review 发布 quality.reviewed/dedup.reviewed；provider callback 发布 provider.callback.received；version diff 发布 video.version_diff.completed；OfflineEvalService 发布 eval.offline.completed；ShadowEvalService 发布 shadow.eval.recorded；CanvasSyncService 发布 canvas.node.status。
- 外部 broker：`app/capabilities/governance/events/broker.py::EventBrokerPublisher` 用 importlib 懒加载 redis/kafka/rabbitmq/nats，缺配置/缺依赖/发布异常均回退 local 并把 backend_status.event_bus 标为 degraded（reason 脱敏）。

### 9.3 消费、幂等、DLQ 与重放

- `EventBusService.subscribe(event_types, consumer_name, handler)` 注册进程内消费者；`publish(auto_dispatch=True)` 同步 best-effort 派发。consumer 以 `event_consumer_receipt(consumer_name,event_id)` 唯一约束幂等，已 processed 的事件返回 duplicate_skipped，不重复执行副作用。
- 失败按 `MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES`/`MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS` 线性退避重试；超限写 `event_dlq`（tenant_id/event_id/event_type/consumer_name/reason/trace_id/payload_json/attempts/status/replay_count）；MEMORY_GATEWAY_DLQ_ENABLED=false 时只记 failed receipt 不写 DLQ。
- 新增可选端点：`GET /api/v1/events`、`GET /api/v1/events/dlq`、`POST /api/v1/events/dlq/{id}/replay`、`POST /api/v1/events/flush`；全部按身份 tenant 隔离。replay 重新执行 consumer 或 webhook 重试并保留原 DLQ 行（status=replayed、replay_count+1）；跨租户重放 404。

### 9.4 Webhook 订阅与投递

- 表 `webhook_subscription` 存 tenant_id/url/event_types_json/secret_ref/status/created_at/updated_at；secret_ref 仅为引用（配置存在时存 env 引用，不存明文密钥）。端点：POST/GET `/api/v1/webhooks/subscriptions`、DELETE `/api/v1/webhooks/subscriptions/{id}`、GET `/api/v1/webhooks/deliveries`、POST `/api/v1/webhooks/deliveries/{id}/retry`。
- `app/capabilities/governance/events/webhooks.py::WebhookService`：按 event_types 过滤订阅；`X-Memory-Gateway-Signature: sha256=<hex>`，签名输入为 timestamp + '.' + JSON body（HMAC-SHA256，密钥来自 settings.webhook_signing_secret），另带 X-Memory-Gateway-Timestamp/Event-Id/Delivery-Id；httpx 懒加载发送，超时/非 2xx/异常按次数重试与退避；每次投递写 `event_delivery`（status/attempts/response_status/error/duration_ms/signature_present），超限进 DLQ。不泄露签名密钥/Secret/签名头到 audit/log/payload。URL 校验 http(s)、拒绝元数据/链路本地 `169.254.*`，默认对 localhost 本地测试友好。

### 9.5 画布节点状态同步

- `app/capabilities/governance/events/canvas.py::CanvasSyncService`：`MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false` 时完全不注册 consumer，不生成记录/节点事件。开启后订阅 task.created/queued/running/succeeded/partial/failed/timeout、generation.completed/quality_failed、video.decompose.completed；仅当 envelope 有 tenant_id 且 canvas_id 存在时，把状态映射为 pending/running/succeeded/failed/partial，upsert `canvas_node_status`（tenant_id/canvas_id/project_id/node_id/task_id/node_type/status/event_type/updated_at）并再发布 `canvas.node.status` 事件（payload 含 node_id/task_id/node_status/status/source_event_type）。`GET /api/v1/canvas/{canvas_id}/task-status` 按租户查询，不修改既有响应。

### 9.6 数据与验证

- 新增迁移 `migrations/008_v4_2_events_webhooks_canvas.sql` 与 SQLite schema 同步，新增 event_store/event_consumer_receipt/event_dlq/webhook_subscription/event_delivery/canvas_node_status 六表，字段可空或有默认值。
- 新增 `tests/unit/test_v4_2_events_webhooks.py` 与 `tests/integration/test_v4_2_events_webhooks.py`，覆盖配置/envelope、payload 脱敏、broker 缺配置降级、事件发布/租户隔离、consumer 幂等/重试/DLQ/replay、Webhook HMAC 签名/重试/投递日志/密钥不回显/租户隔离、画布同步默认关闭与开启映射。既有 V1–V4-1 测试与 demo 保持通过。


## 10. V4-3 安全合规完整化（Prompt 注入/越狱、记忆投毒、AIGC 溯源、删除权/保留策略、KMS/Vault、SSRF/病毒扫描、流式分块审核）

### 10.1 配置

`MEMORY_GATEWAY_COMPLIANCE_ENABLED=true`、`MEMORY_GATEWAY_PROMPT_INJECTION_GUARD_ENABLED=true`、`MEMORY_GATEWAY_MEMORY_POISONING_GUARD_ENABLED=true`、`MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED=false`、`MEMORY_GATEWAY_AIGC_WATERMARK_MODE=metadata|visible|both`、`MEMORY_GATEWAY_DATA_RETENTION_ENABLED=false`、`MEMORY_GATEWAY_DATA_RETENTION_DAYS=90`、`MEMORY_GATEWAY_DELETION_REQUEST_ENABLED=true`、`MEMORY_GATEWAY_STREAM_MODERATION_ENABLED=false`、`MEMORY_GATEWAY_STREAM_CHUNK_SIZE=512`、`MEMORY_GATEWAY_URL_FETCH_GUARD_ENABLED=true`、可选 `MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=true`/`MEMORY_GATEWAY_URL_FETCH_ALLOWED_HOSTS=`、`MEMORY_GATEWAY_VIRUS_SCAN_ENABLED=false`、`MEMORY_GATEWAY_VIRUS_SCAN_BACKEND=mock|clamav`、`CLAMAV_HOST=`、`CLAMAV_PORT=`、`KMS_VAULT_URL=`、`KMS_VAULT_TOKEN=`、`MEMORY_GATEWAY_KMS_BACKEND=local|env|vault`、可选 `MEMORY_GATEWAY_KMS_STRICT_MODE=false`。密钥/Token 仅环境变量读取，不落库/日志/audit detail/事件 payload。

### 10.2 Prompt 注入/越狱与输入安全

- `app/capabilities/governance/compliance/guards.py::PromptInjectionGuard` 本地规则（不发网络）：覆盖 instruction_override、system_prompt_exfiltration、role_override、tool_call_induction、encoding_bypass、context_contamination、hidden_instruction（零宽字符）等高风险规则；system_prompt_probe/role_play/encoding_probe/memory_probe 等中风险规则。结果仅含 risk_level/decision/blocked/suspect/categories/rule_hits/findings/hit_count，不包含原文。
- Orchestrator 在 `prompt.parsed` / `prompt.enhanced` 之前调用 guard：高风险立即持久化 quality_evaluation（decision=fail, failure_modes=[内容安全风险], human_review_required=true）并写 `safety.blocked` 审计（categories/findings，无 raw prompt），任务 failed，抛 ValidationError（422，details.failure_modes 含内容安全风险），不构造 ProviderRequest；中风险持久化 suspect 质量记录进入 `/quality/reviews`、审计 `safety.injection.detected`，继续主链路并在响应追加可选 `safety_review`。`check_output` 也在 Provider 返回后检查注入残留/系统提示泄露，命中追加 `内容安全风险` failure_mode、human_review_required 与 `output_guard` 明细。
- 记忆回灌保护沿用既有 System/Harness prompt 源拦截与 recall 过滤；本轮未放宽任何相关限制。

### 10.3 记忆投毒防护

- `MemoryPoisonGuard` 在 `MemoryService.write_evaluate` 前置评估：overlong_content、repetitive_garbage、high_entropy_garbage、suspicious_instruction（复用注入 guard）、low_confidence_model_summary、failed_generation_default_reject、batch_anomaly/task_burst_anomaly（同 tenant task/batch memory_write_event 计数阈值）。`MemoryWriteEvaluation` 仅追加可选 `poison_risk`/`poison_reasons` 字段（write_evaluate 既有字段保持）。
- 命中后 worthy=true/decision=quarantine，写候选并审计 `memory.poison.detected` + metrics `memory.poison.detected`，不写 active memory（候选不召回）；候选 metadata 带 poison_risk/poison_reasons；`promote_candidate` 拒绝 poison_reasons 或 pollution_risk>=0.9 的候选；原候选记录不物理删除。

### 10.4 AIGC 标识与溯源

- `AigcWatermarkService` 默认关闭。开启后对 generation response 与 video decompose result 仅追加可选 `aigc_watermark` sidecar：task_id/tenant_id/provider/model/harness_version/generated_at/content_hash/aigc_label/label/mode/memory_refs/provenance_id；mode=visible/both 追加 visible_watermark 元数据占位（不改上游媒体）。数据写 `aigc_provenance`，审计 `aigc.watermark.applied`，`/api/v1/compliance/provenance` 可按 task_id/artifact_id/content_hash 租户隔离查询来源链。

### 10.5 数据删除权与保留策略

- `ComplianceDeletionService` + 端点 `POST /api/v1/compliance/deletion-requests`、`GET /api/v1/compliance/deletion-requests/{id}`、`POST /api/v1/compliance/retention/run`（RBAC compliance:manage/read，tenant 强制；跨租户返回 403/404）。选择器 tenant/user/project/memory_id/video_id/task_id；先做显式目标 tenant 归属校验。soft：memory_item→forgotten、候选→rejected、清理 vector_index、task_run→deleted/清 input/output、generation_task 清 raw_prompt、artifact/segment 脱敏；hard：删除 memory/candidate/vector 索引/关联 dedup、artifact/segment/task/generation/quality/prompt-run/video 等数据，lineage metadata 清空为最小审计占位，事件 payload 清空占位，记录 `compliance_deletion_request` 与审计 `compliance.deletion.completed`（无原文）。
- 保留策略默认关闭；显式开启后按 days 计算 cutoff，dry-run 只统计不修改；execute 将旧 memory_item→forgotten、candidate→expired、task_run→expired、旧 audit_log/event_store 清理并写入 `data_retention_run` 与审计 `compliance.retention.run`。默认关闭返回 enabled=false 且不修改。

### 10.6 KMS/Vault、SSRF、病毒扫描、流式审核

- KMS：`app/capabilities/governance/security/kms.py::KmsService` 统一 get_secret/require_secret（env:/vault: 引用）；vault 懒加载 hvac，缺凭据/依赖/读取失败显式 degraded；`KmsAdapter` 支持 `kms_strict_mode`，严格模式下 degraded 时 hash_key fail-closed（抛错，不写 Key/不静默弱哈希），非严格保持显式 degraded 本地回退。
- SSRF：`UrlGuard` 统一校验视频/Webhook URL：仅 http/https，拒绝 metadata.google.internal、169.254.*、私网 RFC1918、链路本地/保留/组播；默认 localhost/127.0.0.1 白名单（可配置关闭/显式 allowlist），限制重定向次数占位；校验失败 422 并审计 `compliance.url.blocked`。
- 病毒扫描：`VirusScanService` 在对象/视频入库前可选调用；mock 默认放行但标记 unscanned/degraded reason=mock_placeholder；ClamAV 懒加载，缺 host/port/clamd 依赖或运行失败显式 degraded，不伪造 clean；EICAR 本地规则始终拦截并审计 `virus.scan.infected`；端点 `POST /api/v1/compliance/virus-scan`。
- 流式分块审核：`StreamModerationService` 默认关闭；开启后按 stream_chunk_size 分块且保留跨块重叠窗口，检测 ContentSafetyPolicy + PromptInjectionGuard；命中可中断（decision=block、interrupted=true）或标记 suspect，写 `compliance.stream.blocked/suspect` 审计与 metrics；不修改非流式主链路/响应结构，端点 `POST /api/v1/compliance/stream/scan`（chunks 支持文本/音频/视频帧占位列表）。

### 10.7 数据与验证

- 新增迁移 `migrations/009_v4_3_compliance_security.sql` 与 SQLite schema 同步：aigc_provenance、compliance_deletion_request、data_retention_run；字段可空或默认值。新增 RBAC 权限 compliance:read/manage。
- 新增 `tests/unit/test_v4_3_compliance_security.py` 与 `tests/integration/test_v4_3_compliance_security.py`，覆盖 Prompt 注入高/中风险、输出规则、投毒隔离与禁止晋升、AIGC 开关与溯源/租户隔离、软/硬删除、保留 dry-run/执行、SSRF、病毒扫描、流式分块、KMS/Vault degraded 与严格 fail-closed；既有 V1–V4-2 测试与 demo 保持通过。


## 11. V4-4 策略引擎/规则即代码、冷热存储分层、跨模态与知识图谱占位、多区域高可用收尾

### 11.1 配置

`MEMORY_GATEWAY_POLICY_ENGINE_ENABLED=true`、`MEMORY_GATEWAY_POLICY_DIR=configs/policies`、`MEMORY_GATEWAY_POLICY_DRY_RUN=false`、`MEMORY_GATEWAY_STORAGE_TIERING_ENABLED=false`、`MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS=30`、`MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX=`、`MEMORY_GATEWAY_MULTIMODAL_ENABLED=false`、`MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED=false`、`MEMORY_GATEWAY_KNOWLEDGE_GRAPH_BACKEND=local|graphiti|neo4j`、`GRAPHITI_ENDPOINT=`、`GRAPHITI_API_KEY=`、`NEO4J_URL=`、`NEO4J_USER=`、`NEO4J_PASSWORD=`。所有密钥只从环境变量/Secret 读取，不入库/日志/audit/payload。

### 11.2 策略引擎（规则即代码）

- `configs/policies/` 版本化 JSON/YAML 策略：`quality.json`（pass/suspect 阈值与 failure_mode→retry_action 映射）、`dedup.json`（file/text/segment/semantic 阈值）、`memory.json`（TTL/admission/隔离晋升/投毒阈值）、`safety.json`（注入/投毒/URL 白名单/流式/病毒规则）、`quota.json`（配额/限流/路由策略覆盖）。默认内置 `DEFAULT_POLICY_SPECS` 与文件内容一致；目录缺失/文件损坏/校验失败记录 degraded 原因并回退内置配置，不阻塞启动。
- `app/capabilities/governance/policy/engine.py::PolicyEngine`：加载校验（类型/范围/阈值关系）、版本号、租户级与 `__global__` 全局激活记录（`policy_version`、`policy_activation`）、dry-run（仅比较 changed_fields/would_change，不写激活状态）、显式 activate、rollback（恢复前一版本或指定版本并写审计）、`MEMORY_GATEWAY_POLICY_DRY_RUN=true` 时默认拒绝实际激活（可 force）；`get_effective_config` 供业务读取。VideoPipeline 的语义去重阈值优先读取当前 tenant 的 dedup 策略（默认与原 settings 一致）；其余策略阈值/规则通过同一接口可读，保持未配置时既有默认行为。
- 新增可选端点（RBAC policies:read/manage）：`GET /api/v1/policies`、`GET /api/v1/policies/{name}`、`POST /api/v1/policies/{name}/validate`、`POST /api/v1/policies/{name}/activate`、`POST /api/v1/policies/{name}/rollback`；validate/activate 支持 dry_run；全局激活仅 owner/admin，租户覆盖仅作用于本租户。

### 11.3 冷热存储分层

- 默认关闭。开启后按 `MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS` 对旧 task_run/audit_log/event_store/artifact/generation_task 执行分级：dry-run 仅返回候选计数；execute 先将完整行快照写入 `storage_archive`（archive_uri 使用 `MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX` 或 `archive://`），成功后把对应热表 `storage_tier` 更新为 cold；失败逐条捕获 errors、返回 degraded 且不修改原行（不丢数据）。
- 新增端点（RBAC storage:read/manage）：`POST /api/v1/storage/tiering/run`（tenant_id/days/dry_run）、`GET /api/v1/storage/tiering/status`（cold_counts/archive_count/last_run）；数据 cold 后仍可通过 tasks/events/audit 等既有查询读取（元数据保留），删除权/保留策略逻辑不变（hidden/soft/hard 仍可处理）。新增表 storage_archive/storage_tiering_run，热表追加 storage_tier 默认 hot 列。

### 11.4 跨模态与知识图谱记忆扩展占位

- `MEMORY_GATEWAY_MULTIMODAL_ENABLED=false` 默认兼容：新 memory types（image_memory/audio_memory/video_memory/document_memory/entity_memory/relation_memory）不加入允许集合，写入新类型仍回退 project_memory；开启后 MemoryService 允许这些类型与 TTL，`MemoryWriteRequest` 支持可选 modality/asset_type/asset_uri/artifact_id/entity_names/relations 并写入 metadata / KG。`MemorySearchRequest` 可选 entity_name/entity_type/relation_type，召回结果按 KG 关联 memory_id 补充过滤，不改变既有混合召回。
- `KnowledgeGraphService`（`app/domain/ports/knowledge_graph.py::KnowledgeGraphPort`）：enabled=false 返回 enabled:false/不写数据；local 后端使用 kg_entity/kg_relation 表（tenant_id 强制、按实体名/类型/关系类型搜索）；graphiti/neo4j 适配器懒加载，缺配置/依赖或占位状态回退 local 并显式 degraded（backend_status.knowledge_graph）。新增端点 POST `/knowledge-graph/entities`、POST `/knowledge-graph/relations`、GET `/knowledge-graph/search`（RBAC knowledge_graph:read/manage，租户隔离）。

### 11.5 多区域/高可用与生产运维

- 架构建议：控制面（API/Worker）无状态水平扩展，SQLite 仅本地开发；生产使用 PostgreSQL + pgvector，多可用区主备/只读副本与 PITR 备份；对象存储使用版本化/跨区域复制与生命周期策略；Redis 用于限流/缓存时使用 Sentinel/Cluster 高可用（缺失时内存回退 degraded）；事件总线 broker（Redis/Kafka/RabbitMQ/NATS）使用多副本/持久化 topic，失败回退 local event_store（DLQ/replay 可补）；Worker 独立部署并按租户/队列水平扩展，队列任务与删除/保留/分级/索引重建应幂等。数据驻留：按租户划分 region/storage/备份，租户上下文强制隔离，跨租户不投递不查询；多区域采用主写+异步读副本或区域驻留部署，灾备按 RPO/RTO 演练恢复。
- 生产安全基线：必须 `MEMORY_GATEWAY_AUTH_ENABLED=true`、`MEMORY_GATEWAY_RBAC_ENABLED=true`、`MEMORY_GATEWAY_API_KEY_AUTH_ENABLED=true`、`MEMORY_GATEWAY_TENANT_ENFORCEMENT_ENABLED=true`、`MEMORY_GATEWAY_KMS_BACKEND=vault|env` 并设置严格模式；关闭 localhost URL 白名单（`MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=false` 且不将 localhost 放入 `...ALLOWED_HOSTS`）；仅环境变量/Secret 注入密钥并定期轮换；生产 Webhook 需启用签名与 HTTPS；病毒扫描使用 ClamAV 并处理 degraded；启用审计/保留策略与备份。
- 运维排障：`GET /health` 查看 `backends` 每项 requested/effective/degraded/reason 与总 degraded；`GET /metrics` 查看计数器/耗时/降级/V4 各子系统计数；`GET /api/v1/tasks/{id}/audit` 查任务审计，`audit_log` 按 action/trace 检索；事件/DLQ 用 `/api/v1/events`、`/api/v1/events/dlq` 与 replay/flush；Webhook 投递查 `/api/v1/webhooks/deliveries`；策略/存储/KG 状态用对应端点。
- PG 可选集成测试：设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后执行（例如 `$env:MEMORY_GATEWAY_TEST_POSTGRES_URL='postgresql://...'; .\.venv\Scripts\python.exe -m pytest -q tests/integration/test_v2_3_optional_backends.py`）；未设置时相关 PG 测试按既有 skipif 跳过，本次本地未设置该变量，PG 用例待补跑。SQLite 默认路径全量验证通过。

### 11.6 数据、测试与 V1→V4 完成矩阵

- 新增迁移 `migrations/010_v4_4_policy_storage_graph.sql`：policy_version/policy_activation/storage_archive/storage_tiering_run/kg_entity/kg_relation 与热表 storage_tier（默认 hot）。新增测试 `tests/unit/test_v4_4_policy_storage_graph.py`、`tests/integration/test_v4_4_policy_storage_graph.py`，覆盖策略加载/校验/损坏回退/dry-run/激活/租户覆盖/回滚、冷热 dry-run/执行/数据可查/租户隔离、KG 本地回退与实体关系查询、graphiti 缺配置 degraded、跨模态开关兼容与实体过滤。
- 完成矩阵：V1 基础网关/记忆/视频拆解/契约；V2 记忆智能/质量门禁/安全与可观测；V3-1 时序混合召回/衰减/反馈；V3-2 模型路由/配额/熔断/Harness 灰度；V3-3 递归/语义去重/SemanticJudge/自动重试；V3-4 离线回归/校准/复核回流/影子；V4-1 多租户/RBAC/API Key/限流/账单归因；V4-2 事件总线/Webhook/DLQ/画布同步；V4-3 安全合规完整化；V4-4 策略引擎/冷热分层/跨模态与 KG 占位/HA 运维收尾。


## 12. 最终交付审计与收尾修复（V1→V4）

详见 `docs/final-delivery-audit.md`。审计修复：Provider callback 在 AUTH/API_KEY/RBAC 开启时豁免租户/API Key 中间件（仍保留 HMAC 签名占位与幂等）；callback receipt 入库前脱敏敏感字段；确认 API Key bootstrap 仅首次且明文仅创建/轮换返回一次；移除了冷热分层中的 SQLite 专用 PRAGMA，补充 PostgreSQL SQL 翻译与无 PRAGMA 单测；新增契约反向依赖测试（全部 /api/v1 路径均登记）、降级可观测/策略全局 admin/冷热失败不丢数据等审计测试。生产上线前检查表与剩余风险见 `docs/final-delivery-audit.md`。

