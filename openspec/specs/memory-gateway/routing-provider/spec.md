# routing-provider 能力域规格

## Purpose

定义模型注册表、模型路由策略、熔断/降级/配额、上游 Provider 适配器边界、Provider 回调、健康查询、用量与成本归因的必达行为，确保模型选择可解释、成本可观测、上游失败显式降级且原始 Prompt 不进入 `ProviderRequest`。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 5.1、8、10、13 节与 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md) 模型/工具调用边界。相关能力域：generation、prompt-harness、security-compliance、platform-governance。

## Requirements

### Requirement: 模型注册表必须可查询且缺失配置显式回退

`GET /api/v1/models/registry` MUST 返回 `version`、`source`、`degraded`、`degradation_reason`、`routing_enabled`、`strategy`、`count`、`models` 与 `items` 等既有字段，支持 `provider`/`status` 过滤。注册表默认合并 `configs/models/registry*.json` 的按厂商文件；文件缺失/损坏 MUST 回退内置注册表并显式 `degraded=true` 与脱敏原因；注册表条目 MUST 含 provider/model_name/capabilities/price/rate_limit/region/version/status/priority 等既有字段。

#### Scenario: 默认注册表可查询
- GIVEN 默认 local 配置与仓库自带 `configs/models/registry.<vendor>.json`
- WHEN 调用 `GET /api/v1/models/registry`（可选 provider/status 过滤）
- THEN 返回 200，`count` 与 `models`/`items` 一致，模型条目含 provider/model_name/状态/能力/价格等字段，`routing_enabled=false`、`strategy=quality`
- AND 过滤结果仅包含匹配项，无过滤返回全部注册模型

#### Scenario: 注册表损坏/缺失时显式回退
- GIVEN 注册表文件路径指向不存在或损坏的 JSON
- WHEN 启动或查询注册表
- THEN 使用内置注册表并返回 `degraded=true` 与脱敏 `degradation_reason`，`/health.backends` 标记 model_registry degraded，服务仍可完成默认生成

#### Scenario: 非授权访问或无效过滤不泄露
- GIVEN RBAC 开启且调用方无 `models:read` 权限
- WHEN 调用注册表端点
- THEN 返回 403 `forbidden` 并写 `rbac.denied` 审计，不返回注册表内容

### Requirement: 模型路由必须可按策略选择、校验能力并记录决策

`MEMORY_GATEWAY_MODEL_ROUTING_ENABLED=false` 为默认，关闭时 MUST 走既有 legacy provider 选择且响应字段不变。开启后 `DefaultModelRouter` MUST 支持 `quality`/`cost`/`availability`/`balanced` 策略，按候选模型能力（时长、分辨率、比例、音频、参考图、首尾帧等）过滤不匹配候选并记录原因，按 `MEMORY_GATEWAY_MODEL_FALLBACK_CHAIN` 排序 fallback；选择结果 MUST 可追溯（`routing`、`harness_selection`、`model_usage` 与审计）。

#### Scenario: 开启路由后按能力过滤并选择首选模型
- GIVEN 路由开启、合法注册表与请求参数（如 5 秒/16:9/音频需求）
- WHEN 生成请求进入路由
- THEN 候选中不满足时长/分辨率/比例/音频/参考图等能力的模型被跳过并记录原因，选中项写入 `routing.selected_provider`/`selected_model`/`reason` 与 `harness_selection`
- AND 实际 ProviderAdapter 调用目标与所选一致，响应 `/metrics` 与 `model_usage` 可追踪

#### Scenario: 无可用候选时显式失败或配置回退
- GIVEN 路由开启且所有候选因能力/配额/熔断不可用
- WHEN 路由选择完成
- THEN 若 `MEMORY_GATEWAY_PROVIDER_FALLBACK_TO_MOCK=false` 则返回 503 `provider_unavailable` 或 429 `quota_exceeded` 并审计 `model.route.failed`，不调用 Provider
- AND 若显式允许回退 Mock，则回退并返回 `degraded=true` 与 `routing.reason=fallback_mock:*`，不得伪装为正常真实模型成功

#### Scenario: 非法路由策略回退或拒绝
- GIVEN `MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY` 设置为未知值
- WHEN 初始化路由/发起生成
- THEN 按既有规则显式回退默认策略或返回可读校验错误并记录降级原因，不静默成功

### Requirement: 熔断与降级必须在候选级生效且不伪造成功

`MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED=false` 为默认；开启后 MUST 按 provider/model 维度维护 closed→open→half-open 状态，open 时跳过高失败候选并在冷却后允许探测；候选失败 MUST 按 fallback 顺序尝试其他候选，全部失败 MUST 返回显式错误（或按配置显式 Mock 回退且 `degraded=true`）。熔断/降级 MUST 写审计与 `/health` 可观测。

#### Scenario: 候选熔断后被跳过并由后备候选完成
- GIVEN 熔断开启，候选 A 达到失败阈值进入 open，存在健康候选 B
- WHEN 发起生成
- THEN 候选 A 被跳过且不调用，选择候选 B 完成并记录 routing attempts/reason
- AND 写 `provider.circuit.open`/相关审计，`/metrics` 可查，响应不伪造 A 的成功

#### Scenario: 全部候选失败显式报错
- GIVEN 所有候选均不可用且未启用 Mock 回退
- WHEN 发起生成
- THEN 返回既有错误码（`provider_unavailable` 503 等）并记录各候选失败摘要，不返回 `succeeded`

### Requirement: 配额与用量必须可查、可强制并可归因

`MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED=false` 为默认，开启后 MUST 按 `MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS`（默认 86400）对 tenant/project/user 用量与 `QUOTA_MAX_TOKENS`/`QUOTA_MAX_DURATION_MS`/`QUOTA_MAX_CALLS` 限额校验；超限 MUST 返回 429 `quota_exceeded`，除非显式 `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK=true` 才回退 Mock 并标记 degraded。`GET /api/v1/quota/usage` MUST 返回 `usage`、`limits`、`remaining`、`dimensions`、`exceeded`、`enforced`、`reason` 等既有字段；`GET /api/v1/tenants/{tenant_id}/usage`、`GET /api/v1/tenants/{tenant_id}/billing/summary`、`GET /api/v1/billing/costs?group_by=...` MUST 按租户隔离并给出真实聚合/空结构。

#### Scenario: 未强制配额时用量仍被记录并可查询
- GIVEN 默认配置，配额强制关闭
- WHEN 完成一次生成并查询 `GET /api/v1/quota/usage` 与 `GET /api/v1/tenants/tenant_demo/usage`
- THEN `model_usage` 新增带 task_id/harness_version/canvas_id/currency 的用量行，用量端点返回既有窗口/剩余/归因字段；无数据时返回空结构而非报错

#### Scenario: 超限被显式拒绝或按配置降级
- GIVEN 配额强制开启且已达上限
- WHEN 发起生成
- THEN 默认返回 429 `quota_exceeded` 并写审计，不调用 Provider
- AND 仅当 `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK=true` 时回退 Mock，响应/路由显式 `degraded=true` 且状态符合既有 `succeeded_with_suspect` 语义

#### Scenario: 跨租户或越权查询用量被拒绝
- GIVEN 调用方属于租户 B 且非 owner/admin/auditor 等特权
- WHEN 查询租户 A 的 usage/billing 或指定其他 user_id
- THEN 返回 403/404，不返回其他租户/用户的用量与成本明细

### Requirement: Provider 适配器与回调必须遵守上游边界、签名与幂等

Gateway MUST 提供 `GET /api/v1/providers`、`GET /api/v1/providers/{provider}/health` 与 `POST /api/v1/provider-callbacks/{provider}`。默认 `MockProvider` MUST 零外网可用；真实 Doubao/Seedance 等适配器 MUST 懒加载、可选，缺密钥/依赖 MUST 返回 `ProviderConfigError`（503）或按配置显式降级。Provider callback MUST 用既有 HMAC-SHA256 签名占位校验（缺失/错误签名 401）、按 `(provider, event_id)` 幂等、入库前对 `payload_json` 脱敏（去除 raw_prompt/密钥字段），并豁免租户/API Key 中间件但仍受签名与幂等保护。

#### Scenario: 默认 Mock Provider 健康可查
- GIVEN 默认 local/mock 配置
- WHEN 调用 `GET /api/v1/providers` 与 `GET /api/v1/providers/mock/health`
- THEN 返回 200 与既有 provider 列表/健康字段，默认 mock 可用；无需真实密钥

#### Scenario: 真实 Provider 缺配置显式报错
- GIVEN 配置了真实 provider 但未设置对应 API Key
- WHEN 发起需要该 provider 的调用
- THEN 返回 503 `provider_config_error` 或等价既有结构化错误（不做真实网络调用、不伪造成功），并可按配置显式回退 Mock 且 `degraded=true`

#### Scenario: Provider callback 签名错误或重复事件
- GIVEN 配置了 callback signing secret（仅环境变量）
- WHEN 未带/错误 HMAC 签名调用回调，或用同一 provider+event_id 重复回调
- THEN 错误签名返回 401；重复事件按既有幂等约束返回幂等结果，不重复改变状态；receipt 的 payload 已脱敏，审计/日志不含签名密钥或 raw_prompt

#### Scenario: Provider 回调与租户/API Key 设置兼容
- GIVEN AUTH/RBAC/API_KEY 开启
- WHEN 无租户 Header 或 API Key 的合法签名 Provider callback 到达
- THEN 中间件豁免租户/API Key 拦截，回调仍经签名校验与幂等保护；其他 `/api/v1/*` 端点继续要求认证与租户上下文，不扩大豁免范围

### Requirement: 上游调用不得泄露密钥且不得绕过 Harness

所有 Provider 适配器 MUST 以 `ProviderRequest` 为唯一请求边界（无 `raw_prompt`、`extra="forbid"`）；请求的构建 MUST 发生在 Prompt 解析/增强/记忆注入/Harness/校验之后。适配器 MUST 仅从 settings/env 读取密钥且日志、审计、`ProviderRequest`、事件 payload 不得包含密钥或完整敏感请求体；call/health 返回脱敏错误。

#### Scenario: ProviderRequest 边界在真实与 Mock 路径一致
- GIVEN 任意 provider 配置（mock 或真实）
- WHEN 生成进入上游调用前
- THEN 构造的 `ProviderRequest` 字段集合严格为 `task_id/trace_id/provider/model/prompt/params/metadata`，不含 `raw_prompt`，`extra="forbid"`
- AND 若上游返回失败，错误归一化为既有结构化错误并脱敏，不把请求密钥写入日志
