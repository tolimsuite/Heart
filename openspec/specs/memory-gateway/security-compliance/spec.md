# security-compliance 能力域规格

## Purpose

定义身份与租户上下文、RBAC、API Key、限流、KMS 与密钥管理、Prompt 注入/记忆投毒守卫、AIGC 溯源、删除权与保留策略、SSRF、病毒扫描与流式审核的必达行为，确保默认 local 可运行、生产安全开关可收紧、越权被拒绝且密钥不泄露。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 13、15、17 节与 [docs/v4-design.md](../../../../memory-gateway/docs/v4-design.md) 第 3–5、10 节。相关能力域：routing-provider（回调）、events-webhooks、quality-gate、platform-governance、generation。

## Requirements

### Requirement: 统一身份与租户上下文必须解析并拒绝冲突声明

`SecurityContextMiddleware` MUST 对 `/api/v1/*` 统一解析 body/query/Header/路径/API Key 绑定的 `tenant_id`、`user_id`、`project_id`、`canvas_id`，注入已知请求模型并写入请求身份；同一维度出现冲突声明 MUST 返回 403（`tenant_conflict`/`user_conflict`/`project_conflict`/`canvas_conflict`），不得静默覆盖。默认 local 无声明时 MUST 回退 `tenant_demo`/`user_demo`。`MEMORY_GATEWAY_AUTH_ENABLED=true` 时必须要求显式可信身份，缺失返回 401。

#### Scenario: local 默认身份可一键运行
- GIVEN 默认 `MEMORY_GATEWAY_PROFILE=local`（AUTH/RBAC/API_KEY_AUTH=false）
- WHEN 不携带任何身份 Header 调用生成或取消等本地 API
- THEN 以 `tenant_demo`/`user_demo` 身份处理，请求成功进入业务，无需 API Key 或登录

#### Scenario: 声明冲突或开启认证缺失身份被拒绝
- GIVEN 同时以 Header `X-Tenant-Id: tenant_a` 与 body `tenant_id: tenant_b` 声明，或 AUTH 开启却未提供可信身份
- WHEN 调用任意 `/api/v1/*`
- THEN 冲突返回 403 且写 `auth.failed` 审计（不执行后续业务/不创建幂等记录），缺身份返回 401 `missing_identity`

#### Scenario: 资源层强制租户隔离
- GIVEN 任务/记忆/视频/评估/密钥等资源属于租户 A
- WHEN 租户 B 读取、修改、取消、重放或分页查询
- THEN 对应接口按资源返回 404/403，不返回 A 的数据或存在性提示；列表/聚合仅包含 B 自己的数据

### Requirement: RBAC 权限矩阵与 API Key scope 必须双重校验

网关 MUST 定义角色 `owner`/`admin`/`editor`/`viewer`/`auditor` 与权限矩阵；`MEMORY_GATEWAY_RBAC_ENABLED=true` 时每个 `/api/v1/*` 路由按 `required_permission` 校验角色权限，未授权 MUST 返回 403 `forbidden` 并写 `rbac.denied` 审计（含 role/method/path/permission，不含密钥）；API Key 的 `scopes` 非空时 MUST 额外要求目标权限在 scope 内（`*` 通配）。写操作使用最小权限（如 `generation:submit`、`video:submit`、`task:cancel`、`harness:manage`、`events:manage`、`policies:manage`、`storage:manage`、`knowledge_graph:manage`、`apikey:manage`）。

#### Scenario: 角色权限矩阵生效
- GIVEN RBAC 开启且请求身份为 `viewer`
- WHEN 调用写端点（生成、拆解、取消、复核、Harness 管理）
- THEN 均返回 403 `forbidden` 并写 `rbac.denied`，对象状态不变
- AND `owner`/`admin` 具备全部权限，`editor` 可提交生成/拆解/取消/复核但无管理权限，`viewer` 只读

#### Scenario: 受限 scope 的 API Key 被拒绝
- GIVEN RBAC 开启且 API Key 角色为 editor、scopes 仅含 `generation:submit`
- WHEN 使用该 Key 调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 403 `forbidden`，`rbac.denied` 审计 detail 含 scope/权限原因，任务保持原状态
- AND 当 scope 含 `task:cancel` 或 `*` 时，该调用可通过权限校验

#### Scenario: RBAC 关闭时 local 保持可用
- GIVEN 默认 `MEMORY_GATEWAY_RBAC_ENABLED=false`
- WHEN 以 local 默认身份调用任意合法端点
- THEN 不因 RBAC 返回 403；既有默认 local 测试与 demo 全绿

### Requirement: API Key 必须只保存 hash/prefix 且生命周期可审计

网关 MUST 提供 `GET /api/v1/api-keys`、`POST /api/v1/api-keys`、`DELETE /api/v1/api-keys/{key_id}`、`POST /api/v1/api-keys/{key_id}/rotate`。API Key MUST 仅保存 `key_hash`/`key_prefix`/绑定 tenant/user/role/scopes/状态/过期时间，明文 MUST 只在创建/轮换响应返回一次且不写入数据库、日志、审计或列表；`MEMORY_GATEWAY_API_KEY_AUTH_ENABLED=true` 时要求 `X-API-Key` 或 Bearer；仅当 `api_key` 表全局无 Key 时允许首次无 Key 创建 bootstrap，之后无 Key 的未认证请求 MUST 返回 401 `missing_api_key`；吊销/轮换 MUST 立即生效。

#### Scenario: 创建 Key 仅返回一次明文且后续不可见
- GIVEN API Key 认证与 RBAC 开启、尚无任何 Key
- WHEN 调用 `POST /api/v1/api-keys` 创建首个 admin Key，随后 `GET /api/v1/api-keys`
- THEN 创建响应返回 `api_key`（仅此一次）与 `key_prefix`；`api_key` 表只存 hash/prefix，列表/日志/审计不回显明文或 hash

#### Scenario: 吊销后立即 401，bootstrap 不可复用
- GIVEN 已有至少一个 Key
- WHEN 使用被吊销的 Key 访问，或在无 Key 情况下再次尝试 bootstrap 创建
- THEN 分别返回 401 `invalid_api_key`/`missing_api_key`，不创建新 Key；无效 Key 不回显自身值

#### Scenario: 跨租户或越权管理 Key 被拒绝
- GIVEN 调用方角色无 `apikey:read`/`apikey:manage`，或尝试访问其他租户的 Key
- WHEN 调用 Key 管理端点
- THEN 返回 403/404，不修改/不返回其他租户 Key，审计不含明文/哈希/Token

### Requirement: 限流与 KMS/密钥管理必须显式可观测且不泄露

`MEMORY_GATEWAY_RATE_LIMIT_ENABLED` 默认 false；开启后按 tenant+user 滑动窗口限流（`MEMORY_GATEWAY_RATE_LIMIT_RPM` 默认 600），超限 MUST 返回 429 + `Retry-After` 并写 `rate_limit.exceeded` 审计/指标；Redis 不可用 MUST 回退内存并 degraded。KMS 默认 `MEMORY_GATEWAY_KMS_BACKEND=local`，可选 `env|vault`；`MEMORY_GATEWAY_KMS_STRICT_MODE=true` 时 KMS 依赖/凭据缺失 MUST fail-closed（拒绝继续，不静默回退）；非 strict 才允许显式 degraded 回退本地哈希。所有密钥 MUST 来自环境变量/Secret Manager，不落库、日志、audit detail 或事件 payload。

#### Scenario: 超限 429 带 Retry-After
- GIVEN 限流开启且某 tenant+user 在窗口内超过 RPM
- WHEN 再次请求
- THEN 返回 429 `rate_limited` 与正整数 `Retry-After` 头，写 `rate_limit.exceeded` 审计/计数，未执行目标业务

#### Scenario: strict KMS 缺依赖 fail-closed
- GIVEN `MEMORY_GATEWAY_KMS_BACKEND=vault`（或 env）且 `MEMORY_GATEWAY_KMS_STRICT_MODE=true`，但缺少 `KMS_VAULT_TOKEN`/依赖
- WHEN 需要密钥哈希/加密
- THEN 抛出 KMS 错误并拒绝相关操作（不返回 200、不生成假 Key/假成功）；只有 strict=false 时才显式 degraded 回退本地哈希

#### Scenario: 审计、日志和事件不含密钥
- GIVEN 已配置 Webhook 签名密钥、API Key、Vault Token、Judge API Key 等
- WHEN 触发审计/事件/错误响应/健康检查
- THEN `audit_log.detail`、`event_store.payload_json`、日志和响应中均不出现这些密钥明文或可逆值；`/health` 仅给出脱敏状态/reason

### Requirement: Prompt 注入/越狱与记忆投毒守卫必须默认开启并拒绝高风险

`MEMORY_GATEWAY_PROMPT_INJECTION_GUARD_ENABLED=true`、`MEMORY_GATEWAY_MEMORY_POISONING_GUARD_ENABLED=true` 默认开启。守卫 MUST 在解析/增强前检测高风险指令覆盖/System Prompt 泄露/角色覆盖/工具诱导/编码绕过/隐藏指令等，并检测输出/记忆投毒；高风险 MUST 阻断并返回结构化错误/失败响应，中风险 MUST 标记 `safety_review` 或隔离候选；审计/事件只记录分类、计数与脱敏信息，不记录完整敏感原文。

#### Scenario: 高风险注入被拦截
- GIVEN 守卫默认开启且 `raw_prompt` 命中高风险注入规则
- WHEN 调用生成端点
- THEN 在 Prompt 增强/Provider 调用前拒绝，返回既有错误结构，写 `safety.injection.detected`/`safety.blocked` 审计（仅分类/计数），不返回生成结果

#### Scenario: 中风险与投毒内容进入隔离/复核
- GIVEN 输入/记忆内容命中中风险规则或存在投毒风险
- WHEN 经过门禁/写入评估
- THEN 响应可带 `safety_review`，记忆进入 `memory_candidate`/quarantine 或被拒绝晋升，相关审计/事件写风险分类，不将其作为正常长期记忆

#### Scenario: 守卫开关关闭时仍保持其他层防护
- GIVEN 显式设置守卫开关为 false
- WHEN 执行生成/写入
- THEN 跳过对应本地规则检测但不绕过 Prompt 增强/Harness/质量门禁/API 边界等其余冻结约束，不出现直通上游

### Requirement: 合规能力必须默认关闭/只读或显式执行，且可审计、可租户隔离

网关 MUST 提供既有合规端点：`POST /api/v1/compliance/deletion-requests`、`GET /api/v1/compliance/deletion-requests/{request_id}`、`POST /api/v1/compliance/retention/run`、`GET /api/v1/compliance/provenance`、`POST /api/v1/compliance/virus-scan`、`POST /api/v1/compliance/stream/scan`。AIGC 水印默认关闭（`MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED=false`），开启后生成/拆解响应仅追加可选 `aigc_watermark` sidecar；数据保留默认关闭，删除权请求支持 dry-run 默认与软/硬范围处理；病毒扫描/流式审核默认关闭，可选 ClamAV 缺失 MUST 回退 `mock` 并显式 degraded；相关操作受 `compliance:read`/`compliance:manage` RBAC 与租户隔离。

#### Scenario: 删除权请求默认 dry-run 可查且审计
- GIVEN 合法的删除权请求参数与有权限的调用方
- WHEN 调用 `POST /api/v1/compliance/deletion-requests` 并查询该请求
- THEN 返回既有字段与请求状态，按既有语义处理 soft/hard 范围并在 `audit_log` 记录脱敏审计；危险删除需显式参数，不得把 dry-run 当成已执行删除

#### Scenario: AIGC 水印默认关闭、开启后只追加可选字段
- GIVEN `MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED=false`（默认）
- WHEN 生成或拆解
- THEN 响应不新增 `aigc_watermark`，既有必需字段不变；开启后响应追加可选 `aigc_watermark` sidecar 并记录 `aigc.watermark.applied` 审计，`GET /api/v1/compliance/provenance` 可按租户查询

#### Scenario: 病毒扫描/流式审核缺 ClamAV 显式降级
- GIVEN `MEMORY_GATEWAY_VIRUS_SCAN_ENABLED=true`、`MEMORY_GATEWAY_VIRUS_SCAN_BACKEND=clamav` 但 ClamAV 不可用
- WHEN 调用病毒扫描端点
- THEN 回退 mock 并显式 degraded/脱敏 reason；不得把未扫描说成已由 ClamAV 通过

### Requirement: URL 访问与外部资源必须防 SSRF 且失败显式

`UrlGuard` MUST 默认仅允许 http(s)，拒绝元数据/链路本地（如 169.254.*）与受限地址；`MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST` 默认 true 仅用于本地开发/测试，生产必须 false；`MEMORY_GATEWAY_URL_FETCH_ALLOWED_HOSTS` 为空表示未额外放宽。Webhook 与合规 URL 类输入 MUST 经既有守卫并在拒绝时写 `compliance.url.blocked` 或对应审计，不发起外连。

#### Scenario: 本地默认允许 localhost 以支持测试，生产收紧
- GIVEN 默认 local 配置（`MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=true`）
- WHEN 现有本地测试使用 localhost 接收 Webhook
- THEN 允许本地回环目标并正常记录投递；生产 checklist 要求将该值设为 false 并清理 allowlist

#### Scenario: 元数据/受限地址被拒绝
- GIVEN Webhook 或 URL 输入指向 169.254.169.254 或不在允许范围的主机
- WHEN 经 URL 守卫校验
- THEN 返回校验/拒绝错误，不发起网络请求，写 `compliance.url.blocked` 审计（脱敏 URL）

#### Scenario: 合规审计与跨租户拒绝
- GIVEN 另一租户的删除请求/溯源记录
- WHEN 当前租户查询或修改
- THEN 返回 404/403，不返回对方内容；合规审计 detail 不含原始敏感正文或密钥

### Requirement: 默认 local 安全开关不得阻止本地演示且生产基线必须可检查

默认 `MEMORY_GATEWAY_PROFILE=local` 下 AUTH/RBAC/API_KEY_AUTH/RATE_LIMIT/BILLING 等默认 false，本地可无 Key 运行；生产上线 MUST 按 final-delivery-audit 检查表启用 AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS(strict)，关闭 localhost URL 白名单，设置真实依赖逐项验收。`/health`、`/metrics`、`/api/v1/tasks/{id}/audit` 等必须提供排障信息且不泄露密钥。

#### Scenario: 本地默认配置通过全部安全与契约测试
- GIVEN 未设置生产安全开关的 `.env.example` 默认值
- WHEN 运行 `pytest -q`（含安全/审计/契约测试）与 `scripts/demo_flows.py`
- THEN 全部通过，默认不因缺少 Key 或真实依赖而拒绝本地请求

#### Scenario: 生产 checklist 中的收紧项可观测
- GIVEN 生产配置按清单启用 AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS(strict) 并关闭 localhost 白名单
- WHEN 调用 `/health` 与 `/metrics`
- THEN `backends` 反映各安全开关/后端状态与 `degraded` 原因（若有），无 Key 的 `/api/v1/*` 请求按规则 401，越权 403；health/metrics 本身不泄露密钥

### Requirement: 生产启动前必须强制安全基线检查

生产 profile MUST 通过统一 preflight 校验下列安全开关后才允许 `build_container()`：AUTH、RBAC、API Key 认证、租户隔离、限流、KMS strict 必须开启；KMS 不得使用 local；URL guard 必须开启且不得允许 localhost；合规总开关、Prompt 注入守卫与记忆投毒守卫不得关闭。任一阻塞项为 false 时启动 MUST fail-closed，错误信息不得包含原始密钥。

#### Scenario: 逐项关闭安全开关都会被阻塞
- GIVEN profile=production 且其余必填安全基线满足
- WHEN 分别将 auth_enabled、rbac_enabled、api_key_auth_enabled、tenant_enforcement_enabled、rate_limit_enabled、kms_strict_mode、url_fetch_guard_enabled、compliance_enabled、prompt_injection_guard_enabled、memory_poisoning_guard_enabled 设为 false，或把 url_fetch_allow_localhost 设为 true
- THEN 每个变体都产生稳定 error code，preflight.ok=false，create_app 抛出 RuntimeError，容器不被构建

#### Scenario: KMS 生产后端缺少前置条件时拒绝
- GIVEN profile=production 且 kms_strict_mode=true
- WHEN kms_backend=env 且 `MEMORY_GATEWAY_API_KEY_PEPPER` 与 `API_KEY_PEPPER` 均未设置；或 kms_backend=vault 而 `KMS_VAULT_URL`/`KMS_VAULT_TOKEN` 缺失
- THEN preflight 分别报告 `kms_pepper_missing` 或 `kms_vault_config_missing` 并阻止启动，不回显 pepper/token

#### Scenario: 安全基线全部开启时允许启动
- GIVEN profile=production，PostgreSQL DSN/pgvector 配置有效，上述安全开关全部开启并能提供所需 KMS 配置，URL localhost 关闭，合规/注入/投毒守卫开启
- WHEN 执行 preflight 与创建 app
- THEN errors 为空、ok=true，启动不被 preflight 阻止；mock provider 等非安全项只能作为 warning 呈现

#### Scenario: 错误信息脱敏且可用于发布流水线
- GIVEN 任一 preflight 失败场景，环境中存在真实 DSN、KMS token、API Key pepper 等值
- WHEN 读取 preflight 报告文本或运行 `scripts/production_preflight.py`
- THEN 报告仅含 profile.error.warning code 与固定 message，不包含上述任何值；CLI 存在 error 时退出码为 1，可用于发布门禁

