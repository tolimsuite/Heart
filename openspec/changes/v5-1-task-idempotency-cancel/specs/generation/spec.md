# generation 能力域规格增量（V5-1）

> 本文件是现有能力域 **generation** 的增量规格，不新建重复能力域。基线契约与既有行为见：[docs/v1-contracts.md](../../../../../memory-gateway/docs/v1-contracts.md)（生成契约）、[docs/architecture-overview.md](../../../../../memory-gateway/docs/architecture-overview.md)「原始 Prompt 不直通上游」、[README.md](../../../../../memory-gateway/README.md)「V1 架构简图 / 核心设计」。
> 规格格式：`## ADDED Requirements` → `### Requirement:` → `#### Scenario:`；所有场景使用 GIVEN/WHEN/THEN。

## ADDED Requirements

### Requirement: 生成任务可按 Idempotency-Key 幂等提交

`POST /api/v1/generation/tasks` 必须接受可选的 `Idempotency-Key` 请求头。携带该头时，同一租户、同一 key、同一请求指纹在 TTL（默认 24 小时）内的重复提交必须回放首次成功响应，不得重新执行生成链路。未携带该头时，请求/响应行为必须与既有 generation 契约完全一致。

#### Scenario: 首次携带 key 的请求正常执行既有生成链路
- GIVEN 默认 local/mock 配置、一个已写入项目记忆的本地租户，且该租户从未使用过 `Idempotency-Key: gen-key-1`
- WHEN 客户端向 `POST /api/v1/generation/tasks` 发送合法 `raw_prompt` 并携带 `Idempotency-Key: gen-key-1`
- THEN 返回 200，响应仍包含既有必需字段（`task_id`、`trace_id`、`status`、`enhanced_prompt`、`memory_refs`、`quality_result`、`result`、`harness`、`provider_input`、`precheck`、`memory_write`）
- AND `provider_input.raw_prompt_passthrough` 为 `false`，Prompt 完整经过增强与 Harness，不经由该功能直通上游
- AND `idempotency_record` 中生成一条 `(tenant_id, 'generation.create', 'gen-key-1')` 记录，状态为 `completed`，保存请求指纹与首次响应 JSON 快照；不新增 `raw_prompt` 列（指纹为规范化请求的 SHA-256，响应快照与返回客户端的一致）

#### Scenario: TTL 内相同 key 相同请求回放首次响应且不重复执行
- GIVEN 上一场景的首次请求已成功并留下 `completed` 幂等记录
- WHEN 同一租户用完全相同的请求体再次调用 `POST /api/v1/generation/tasks` 并携带 `Idempotency-Key: gen-key-1`
- THEN 返回与首次相同的 200 JSON 响应（尤其 `task_id`、`trace_id`、`result` 相同），响应头 `Idempotency-Replayed: true`
- AND 不调用 `orchestrator.run_generation`、不再发起 Provider 调用、不新增 `task_run`/`generation_task`/`prompt_enhancement_run` 行、不新增记忆写入
- AND 写一条 `idempotency.replay` 审计并递增对应指标，`detail` 不含 raw_prompt 或密钥

#### Scenario: 不携带 Idempotency-Key 时保持既有 V1–V4 行为
- GIVEN 默认 local/mock 配置
- WHEN 客户端不携带 `Idempotency-Key` 调用 `POST /api/v1/generation/tasks`（即使请求头为空字符串或只有空白）
- THEN 每次请求都按既有 generation 主链路执行并返回既有响应字段，不读取或写入 `idempotency_record`
- AND 不返回 `Idempotency-Replayed` 响应头，不因新功能改变既有契约测试与 demo 行为

#### Scenario: 相同 key 在不同租户之间相互隔离
- GIVEN 租户 A 已用 `Idempotency-Key: shared-key` 完成一次生成并保存响应
- WHEN 租户 B（通过 `X-Tenant-Id` 或 API Key 绑定）用同一个 `Idempotency-Key: shared-key` 提交自己的生成请求
- THEN 租户 B 的请求按自己的首次请求执行，不复用租户 A 的响应或记录
- AND 租户 B 的响应不是租户 A 的 `task_id`，且两个租户的 `idempotency_record` 行互不可见

#### Scenario: 相同 key 不同请求被明确拒绝且不消耗 Provider
- GIVEN 租户 A 已为 `gen-key-1` 保存了 `completed` 记录
- WHEN 租户 A 用 `gen-key-1` 提交一个规范化请求体不同的生成请求（例如不同 `raw_prompt`、`project_id`、`options` 或 `model`）
- THEN 返回 409，错误体 `error.code == 'idempotency_conflict'`，不返回首次响应内容
- AND 不调用编排器/Provider、不写入记忆、不覆盖或删除既有幂等记录；审计写 `idempotency.conflict` 且不记录 raw_prompt

#### Scenario: 进行中的相同 key 并发请求被拒绝
- GIVEN 某租户的 `Idempotency-Key: slow-key` 已创建但首个请求仍处于 `in_progress`，记录尚未完成
- WHEN 相同租户用相同 key 与相同请求体再次提交
- THEN 返回 409，错误体 `error.code == 'idempotency_in_progress'`
- AND 不启动第二个编排器/Provider 调用，原 `in_progress` 记录保持不变

#### Scenario: 首次执行异常时撤销占位并允许重试
- GIVEN 某租户以新 key 提交生成，`idempotency_record` 已创建 `in_progress` 占位
- WHEN 编排器在生成响应前抛出异常（例如网关可映射的下游错误）
- THEN 按既有错误处理返回错误，不返回伪成功或伪造的完成记录
- AND `in_progress` 占位被删除（或不再阻塞），同一 key 后续可重新提交

#### Scenario: 非法 Idempotency-Key 被 422 拒绝
- GIVEN 幂等开关开启
- WHEN 客户端携带超过 128 字符、含非法字符（如空格/换行/中文）的 `Idempotency-Key` 调用生成端点
- THEN 返回 422 `validation_error`，`details.field == 'Idempotency-Key'`，错误体不回显完整 key 值
- AND 不创建幂等记录、不调用编排器、不产生生成任务

### Requirement: 幂等记录具有 TTL 且可显式关闭

幂等记录必须带 `expires_at` 并受 `MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS`（默认 24）约束；`MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false` 时新功能必须显式退回既有行为而不伪造重放成功。

#### Scenario: 记录过期后同一 key 按新请求执行
- GIVEN `gen-key-1` 的已完成记录 `expires_at` 早于当前 UTC 时间
- WHEN 同一租户用 `gen-key-1` 与相同请求体再次提交
- THEN 过期记录被移除并重新执行生成链路，生成新的 `task_id` 与响应
- AND 新记录重新计算 `expires_at ≈ now + TTL`；响应不带 `Idempotency-Replayed: true`

#### Scenario: 开关关闭时忽略幂等头并显式采用既有路径
- GIVEN `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false`
- WHEN 客户端携带 `Idempotency-Key` 连续两次调用生成端点
- THEN 两次请求都按既有 V1–V4 生成路径各自执行，均不读写 `idempotency_record`，也不返回 `Idempotency-Replayed` 头
- AND 不回退到任何外部幂等服务或伪造「已幂等」状态

#### Scenario: 默认配置具有确定性可测试的 TTL 与开关默认值
- GIVEN 未设置任何 V5-1 环境变量
- WHEN 构造 `Settings` 或经 `get_settings()` 读取配置
- THEN `idempotency_enabled is True` 且 `idempotency_ttl_hours == 24`
- AND 设置 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false`、`MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS=2` 后分别解析为 `False` 与 `2`
