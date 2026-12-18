# generation 能力域规格

## Purpose

定义 memory-gateway 对外生成主入口 `POST /api/v1/generation/tasks` 的强制编排行为：原始 Prompt 必须经过解析、增强、记忆注入、产品 Harness、校验后才可构造 `ProviderRequest`；生成响应必须经过质量门禁、可追溯、可幂等重试，并在依赖缺失时显式降级。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md)（第 1–5 节、第 17 节）与 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md)。相关能力域：prompt-harness、memory-service、quality-gate、routing-provider、events-webhooks、platform-governance。

## Requirements

### Requirement: 原始 Prompt 必须经过增强、Harness 与校验后才可调用上游

网关 MUST 在每次生成的同步路径依次执行 `PromptParser` → `PromptEnhancer` → `MemoryService.inject` → `HarnessEngine.render` → `PromptValidator` → `ProviderRequestMapper` → `ProviderAdapter.invoke`，并 MUST 拒绝空白的 `raw_prompt`。`ProviderRequest` MUST NOT 包含 `raw_prompt` 字段且 `extra="forbid"`；任何生成路径不得绕过增强或 Harness 直通 Provider。

#### Scenario: 正常生成经过完整增强链
- GIVEN 默认 local/mock 配置与合法 `GenerationTaskRequest`（含 `raw_prompt`、可选 `project_id`/`canvas_id`）
- WHEN 客户端调用 `POST /api/v1/generation/tasks`
- THEN 编排器按固定顺序完成解析、增强、记忆注入、Harness 渲染与校验，再调用 ProviderAdapter
- AND 响应 `provider_input.raw_prompt_passthrough` 为 `false`，`provider_input.prompt_sha256` 不等于原始 Prompt 的 SHA-256
- AND 落库的 `ProviderRequest` 字段集合保持 `task_id/trace_id/provider/model/prompt/params/metadata`

#### Scenario: 空白或非法 Prompt 被拒绝
- GIVEN 客户端提交 `raw_prompt` 为空、纯空白或缺失的请求体
- WHEN 调用 `POST /api/v1/generation/tasks`
- THEN 返回 422 校验错误（`validation_error` 或 FastAPI 422 `detail` 结构），不创建生成任务、不调用 Provider

#### Scenario: 高风险 Prompt 注入被安全守卫拦截
- GIVEN 安全合规守卫开启（默认开启）且输入命中高风险注入/越狱规则
- WHEN 提交生成请求
- THEN 在调用 Provider 前拒绝并返回既有 `GatewayError` 错误结构，写安全审计（仅分类/计数，不含敏感原文）
- AND 不产生 Provider 调用与成功响应

### Requirement: 生成响应必须保持冻结契约并体现质量门禁结果

成功响应 MUST 保留顶层必需字段：`task_id`、`trace_id`、`status`、`enhanced_prompt`、`memory_refs`、`quality_result`、`result`、`harness`、`provider_input`、`precheck`、`memory_write`。`quality_result` MUST 含 `quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`。新增字段仅允许可选、向后兼容。

#### Scenario: 正常生成返回必需响应字段并写入记忆
- GIVEN 默认 local/mock 配置，已存在可召回的 `project_demo` 记忆
- WHEN 携带合法 Prompt 调用生成端点
- THEN 返回 200，响应包含全部冻结必需字段，`status` 为 `succeeded` 或 `succeeded_with_suspect`
- AND `enhanced_prompt` 不包含 `raw_prompt` 回显字段，`memory_refs` 可包含本次召回的既有记忆，`memory_write` 给出写入决策
- AND 对应 `task_run`、`generation_task`、`prompt_enhancement_run` 记录可查询

#### Scenario: 质量门禁失败返回显式失败状态
- GIVEN 请求触发质量门禁失败（例如 `options.simulation_mode=quality_fail` 或实际规则判定 fail）
- WHEN 执行生成链路
- THEN `status` 为 `failed_quality_gate`，`quality_result.decision` 为 `fail` 且包含 `failure_modes` 与 `retry_action`，响应带可读的 `retry_policy`/失败审计
- AND 不将失败结果标记为成功，不写入低质量长期记忆（可进入负面候选/隔离区）

#### Scenario: 生成结果进入人工复核
- GIVEN 质量门禁返回 `decision=suspect` 或 `human_review_required=true`
- WHEN 生成完成
- THEN 发布 `quality.review.required` 事件并将对象加入既有复核队列，返回 200 且 `quality_result.human_review_required` 为 `true`
- AND 复核接口可按既有契约查询该对象

### Requirement: 生成提交可按 Idempotency-Key 幂等重放

`POST /api/v1/generation/tasks` MUST 接受可选请求头 `Idempotency-Key`（1–128 位 `[A-Za-z0-9_.:-]`）。同一租户、同一 key、同一规范化请求体在 TTL（默认 24 小时）内重复提交 MUST 返回首次成功响应并置响应头 `Idempotency-Replayed: true`，且 MUST NOT 重新执行编排器、Provider 调用、记忆写入或事件发布。

#### Scenario: 首次携带 key 的请求执行并保存幂等记录
- GIVEN 默认 local/mock 配置，租户 `tenant_demo` 从未使用过 `Idempotency-Key: gen-replay-v5`
- WHEN 首次调用生成端点并携带该请求头
- THEN 返回正常生成响应（无 `Idempotency-Replayed` 头），`idempotency_record` 新增 `(tenant_demo, generation.create, gen-replay-v5)`，状态 `completed`
- AND `request_fingerprint` 为规范化请求的 SHA-256（64 位十六进制）；记录不新增 `raw_prompt` 列；`response_json` 为与返回客户端一致的响应快照

#### Scenario: 相同 key 与请求在 TTL 内重试直接回放
- GIVEN `gen-replay-v5` 的幂等记录已完成
- WHEN 同一租户以相同请求体再次携带相同 `Idempotency-Key` 调用
- THEN 返回与首次完全相同的 JSON 响应（相同 `task_id`、`trace_id`、`result`）且 `Idempotency-Replayed: true`
- AND 不新增 `task_run`/`generation_task`/`prompt_enhancement_run`/`memory_write_event` 行，不调用 `orchestrator.run_generation`
- AND 写 `idempotency.replay` 审计并递增同名计数，`detail` 不含 raw_prompt 或密钥

#### Scenario: 不带 key 时保持 V1–V4 行为
- GIVEN 默认 local/mock 配置
- WHEN 客户端不携带 `Idempotency-Key`（或该头为空白）调用生成端点
- THEN 每次请求都按既有同步生成链路执行，不读取或写入 `idempotency_record`
- AND 不返回 `Idempotency-Replayed` 响应头，既有契约测试与 demo 行为不变

#### Scenario: 相同 key 但请求不同被拒绝
- GIVEN 同一租户已为 `gen-replay-v5` 保存完成记录
- WHEN 用同一 key 提交规范化请求不同的生成请求（如不同 `raw_prompt`/`project_id`/`options`/`model`）
- THEN 返回 409，`error.code == 'idempotency_conflict'`，不回显首次响应内容
- AND 不调用编排器/Provider、不写记忆、不覆盖既有幂等记录；写 `idempotency.conflict` 审计

#### Scenario: 相同 key 的首次请求尚未完成时被拒绝
- GIVEN 同一租户同 key 的记录状态为 `in_progress`
- WHEN 另一并发请求使用相同 key 与相同请求体提交
- THEN 返回 409，`error.code == 'idempotency_in_progress'`，不启动第二次编排器/Provider 调用

#### Scenario: 非法 key、过期记录与执行异常
- GIVEN 幂等开关开启
- WHEN 提交长度超过 128 或含非法字符的 `Idempotency-Key`
- THEN 返回 422 `validation_error`，`details.field == 'Idempotency-Key'`，不创建记录或生成任务
- AND 当已完成记录的 `expires_at` 早于当前时间时，同一 key 按新请求重新执行并刷新记录；当首次执行抛出异常时，`in_progress` 占位被撤销，后续可用同一 key 重试
- AND `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false` 时整个幂等逻辑被显式绕过（两次请求各自执行、不写记录、不返回重放头）

### Requirement: 失败重试必须走完整生成链路且受上限约束

自动重试 MUST 默认关闭（`MEMORY_GATEWAY_AUTO_RETRY_ENABLED=false`）。开启后仅当 `status=failed_quality_gate`、`quality_result.decision=fail` 且全部 failure_mode 在失败模式库中可重试且 action 非 `human_review`/`none` 时才可创建重试任务，重试次数 MUST 不超过 `MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS`（默认 2）。每次重试 MUST 重新走完整增强/Harness/校验/路由链路。

#### Scenario: 默认关闭时不自动重试
- GIVEN 未设置 `MEMORY_GATEWAY_AUTO_RETRY_ENABLED`
- WHEN 生成因质量门禁返回 `failed_quality_gate`
- THEN 响应为失败状态，不创建重试子任务，不改变既有返回结构

#### Scenario: 开启后对可重试失败创建带血缘的重试任务
- GIVEN 自动重试开启且失败模式可重试
- WHEN 首次生成失败
- THEN 创建 `parent_task_id` 指向原任务的重试任务，并在响应/审计中记录 `retry_count`、`retry_reason`、`auto_retry`、`root_task_id`
- AND 重试仍经过完整 Prompt 增强与 Harness，记录 `auto_retry_of` 血缘与 `generation.retry.scheduled` 审计

#### Scenario: 安全/配额/配置错误不重试且次数有上限
- GIVEN 失败原因为安全拦截、配额耗尽、配置错误，或 `retry_count` 已达上限
- WHEN 生成结束
- THEN 不创建新的重试任务，并写 `generation.retry.declined` 或 `generation.retry.exhausted` 审计

### Requirement: 生成任务必须可查询、可审计并按租户隔离

`GET /api/v1/tasks/{task_id}` 与 `GET /api/v1/tasks/{task_id}/audit` MUST 返回既有字段并按身份租户校验；跨租户任务 MUST 表现为 404，不泄露存在性。全链路 MUST 写入带 `trace_id` 的审计。

#### Scenario: 本租户查询任务与审计
- GIVEN 租户 `tenant_demo` 已成功生成任务
- WHEN 以其身份查询 `GET /api/v1/tasks/{task_id}` 与 `GET /api/v1/tasks/{task_id}/audit`
- THEN 任务详情含 `task_id`、`status`、`output`、`children`、`lineage` 及生成相关明细；审计响应含 `task_id`、`trace_id`、`events`
- AND 任务查询结果包含既有 `status` 与必需字段，不删除 `generation_task` 明细

#### Scenario: 跨租户访问被拒绝
- GIVEN 任务属于 `tenant_demo`
- WHEN 使用 `X-Tenant-Id: tenant_other` 查询任务或审计
- THEN 返回 404 `not_found`，不返回该任务内容，不泄露存在性

### Requirement: 上游失败与能力缺失必须显式降级或报错

默认 `MEMORY_GATEWAY_PROVIDER=mock` MUST 在无真实依赖时完成本地生成。真实 Provider 缺密钥/缺依赖/调用失败时 MUST 返回既有错误码（如 `provider_unavailable` 503、`quota_exceeded` 429）或在显式配置回退时回退 Mock 并标记 `degraded=true`；不得伪造成功。

#### Scenario: 默认 Mock 路径一键成功
- GIVEN 默认 local/mock 配置，无任何外网或密钥
- WHEN 调用生成端点
- THEN 使用 MockProvider 与规则质量门禁完成生成并返回 200，`degraded` 为 `false` 或按既有可选字段说明降级

#### Scenario: 真实依赖缺失时显式报错或降级
- GIVEN 配置真实 Provider/Judge 但缺少凭据或依赖
- WHEN 发起生成请求
- THEN 返回明确的 `provider_unavailable`/`provider_config_error`（或 429 配额）错误，或按 `MEMORY_GATEWAY_PROVIDER_FALLBACK_TO_MOCK=true` 显式回退并置 `degraded=true` 与审计
- AND 不在未配置回退时伪造成功，不把真实上游失败写成 `succeeded`
