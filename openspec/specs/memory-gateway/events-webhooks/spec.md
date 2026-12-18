# events-webhooks 能力域规格

## Purpose

定义统一事件信封、事件存储与发布、消费者幂等/重试/DLQ/重放、Webhook 订阅与 HMAC-SHA256 投递、画布节点状态同步及外部 broker 的显式降级，确保可观测投递、租户隔离、payload 脱敏与主链路不被事件副作用阻塞。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 14、17 节与 [docs/v4-design.md](../../../../memory-gateway/docs/v4-design.md) 第 9 节。相关能力域：generation、video-decompose、quality-gate、security-compliance、platform-governance。

## Requirements

### Requirement: 事件必须使用统一信封并经脱敏写入本地事件存储

所有事件 MUST 使用既有 `EventEnvelope` 字段：`event_id`、`event_type`、`event_version`、`tenant_id`、`user_id`、`project_id`、`canvas_id`、`task_id`、`trace_id`、`timestamp`、`payload`、`idempotency_key`、`source`。事件 MUST 带非空 `tenant_id`；发布前 payload MUST 递归脱敏（去除 raw_prompt/secret/token/api_key/password/authorization/signature/credential 等键并截断超长值），`event_store` MUST 为权威本地存储（`MEMORY_GATEWAY_EVENT_BUS_BACKEND=local` 默认）。

#### Scenario: 生成/记忆事件写入本地事件存储
- GIVEN 默认 local 配置（event bus 开启、backend=local）
- WHEN 完成一次生成或记忆写入
- THEN `event_store` 新增带完整信封字段与租户 ID 的事件（如 `task.created`/`task.succeeded`/`memory.written`），`payload_json` 已脱敏
- AND 可通过 `GET /api/v1/events` 在租户内查询到，跨租户查询不可见

#### Scenario: 敏感字段在事件 payload 中被剥除
- GIVEN 事件 payload 含 `raw_prompt`、`token`、`api_key`、`signature` 等敏感键或嵌套对象
- WHEN 事件被发布
- THEN 存储/返回的事件 payload 中这些键被移除/脱敏，不包含密钥或完整原始 Prompt

#### Scenario: 无租户事件/总开关关闭时安全退化
- GIVEN `tenant_id` 为空或 `MEMORY_GATEWAY_EVENT_BUS_ENABLED=false`
- WHEN 尝试发布事件
- THEN 不写入无租户事件、不向外部派发；发布调用对主流程保持 best-effort 且无异常泄露

### Requirement: 事件类型与发布钩子必须覆盖既有生命周期并支持 task.canceled

`EVENT_TYPES` MUST 包含并正确发布既有事件：`task.created`、`task.queued`、`task.running`、`task.succeeded`、`task.partial`、`task.failed`、`task.timeout`、`task.canceled`、`generation.completed`、`generation.quality_failed`、`video.decompose.completed`、`video.version_diff.completed`、`memory.written`、`memory.quarantined`、`memory.promoted`、`memory.revoked`、`memory.forgotten`、`dedup.suspected`、`dedup.reviewed`、`quality.review.required`、`quality.reviewed`、`provider.callback.received`、`eval.offline.completed`、`shadow.eval.recorded`、`canvas.node.status`。取消成功 MUST 只发布一次 `task.canceled`；重放取消或 409 拒绝 MUST NOT 重复发布。

#### Scenario: 取消任务发布一次 task.canceled 并保留上下文
- GIVEN 租户 A 的 queued `video_decompose` 任务（options 带 project_id/canvas_id）在 queue 模式被成功取消
- WHEN 现有发布钩子执行
- THEN `event_store` 新增恰好一条 `task.canceled`，`tenant_id` 为租户 A，`task_id` 正确，`project_id`/`canvas_id` 来自任务上下文，`trace_id` 与任务一致
- AND payload 含 `task_type`、`status=canceled`、`previous_status` 且已脱敏；重复取消不新增该事件

#### Scenario: 生成/视频/记忆/质量生命周期事件被发布
- GIVEN 默认 local 配置，执行一次生成、一次拆解、一次记忆写入与一次人工复核
- WHEN 各 API 完成
- THEN `event_store` 分别出现对应任务生命周期、`generation.completed`/`video.decompose.completed`、`memory.written`、`quality.reviewed`/`dedup.reviewed` 等既有事件类型
- AND 事件不改变主 API 既有响应必需字段

#### Scenario: 事件发布失败不影响主结果
- GIVEN `event_bus_enabled=false` 或事件存储写入异常
- WHEN 调用取消/生成等主链路
- THEN 主 API 仍按自身状态返回（取消仍 200 且任务持久化为 canceled），无伪造的 `task.canceled` 事件，不回滚已持久化业务状态

### Requirement: 消费者必须幂等、可重试并支持 DLQ 与重放

`EventBusService.subscribe` MUST 支持按事件类型与 consumer_name 注册消费者；消费 MUST 以 `(consumer_name, event_id)` 既有唯一回执幂等，`processed` 事件重复派发 MUST 返回 `duplicate_skipped` 而不重复副作用；失败 MUST 按 `MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES`/`MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS` 重试，超过上限 MUST 在 `MEMORY_GATEWAY_DLQ_ENABLED=true`（默认）时写 `event_dlq`。网关 MUST 提供 `GET /api/v1/events`、`GET /api/v1/events/dlq`、`POST /api/v1/events/dlq/{dlq_id}/replay`、`POST /api/v1/events/flush`，全部租户隔离，重放需 `events:manage` 权限。

#### Scenario: 成功消费后重复事件被跳过
- GIVEN consumer 已成功处理某 `event_id` 并写入 `processed` receipt
- WHEN 同事件再次派发
- THEN 返回 `duplicate_skipped`，handler 不再执行，不重复产生业务副作用

#### Scenario: 持续失败进入 DLQ 并可重放
- GIVEN 事件消费或 Webhook 投递连续失败超过重试上限且 DLQ 开启
- WHEN 失败路径结束
- THEN `event_dlq` 新增一条（含 tenant/event/consumer/reason/attempts/status），`GET /api/v1/events/dlq` 在租户内可见
- AND 有权限的 `POST /api/v1/events/dlq/{dlq_id}/replay` 重放后保留原 DLQ 行并更新状态/`replay_count`，跨租户重放返回 404

#### Scenario: 无权限重放或 DLQ 关闭
- GIVEN 调用方无 `events:manage` 权限，或 `MEMORY_GATEWAY_DLQ_ENABLED=false`
- WHEN 调用重放或触发持续失败
- THEN 无权限返回 403 并写 `rbac.denied`；DLQ 关闭时只记 failed receipt 不写 DLQ，端点不返回伪造的 DLQ 记录

### Requirement: Webhook 订阅必须仅存引用、签名投递并记录每次投递

Webhook MUST 支持 `POST/GET /api/v1/webhooks/subscriptions`、`DELETE /api/v1/webhooks/subscriptions/{subscription_id}`、`GET /api/v1/webhooks/deliveries`、`POST /api/v1/webhooks/deliveries/{delivery_id}/retry`。订阅 MUST 只保存 `secret_ref` 等引用，不得保存明文签名密钥；投递 MUST 使用环境变量密钥计算 `X-Memory-Gateway-Signature: sha256=<hex>`（签名输入为 timestamp + '.' + JSON body）并带 `X-Memory-Gateway-Timestamp`、`X-Memory-Gateway-Event-Id`、`X-Memory-Gateway-Delivery-Id`。URL MUST 仅接受 http(s)，默认拒绝元数据/链路本地地址；投递异常/非 2xx MUST 重试并写 `event_delivery`，超限进 DLQ。

#### Scenario: 成功投递带有效签名并写投递日志
- GIVEN 合法 Webhook 订阅、环境变量签名密钥与可达的本地测试接收端
- WHEN 发布匹配事件
- THEN 接收端收到带 `X-Memory-Gateway-Signature` 等头部的请求，签名可由相同密钥验证，body 为脱敏事件 JSON
- AND `event_delivery` 新增投递记录（状态/尝试次数/响应码/耗时），`GET /api/v1/webhooks/deliveries` 在租户内可查

#### Scenario: 投递失败重试、DLQ 与手动重试
- GIVEN 接收端返回非 2xx 或超时
- WHEN 投递执行
- THEN 按 `MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES`/`MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS` 重试，最终失败写 `event_delivery` 并（DLQ 开启时）写 DLQ；有权限的 retry 端点可再次投递
- AND 审计/响应不回显签名密钥或完整 URL 中的凭据

#### Scenario: 非法订阅或 SSRF 目标被拒绝
- GIVEN 订阅 URL 非法、指向元数据/链路本地地址或非 http(s)，或调用方无 `webhooks:manage` 权限
- WHEN 创建/删除/重试
- THEN 分别返回 422/403（或按 URL Guard 拒绝），不保存订阅、不发起外连，写必要审计且不泄露敏感细节

### Requirement: 画布节点状态同步必须由开关控制并映射全部终态

`MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false` 为默认，关闭时 MUST 不注册 consumer、不写 `canvas_node_status`、不发 `canvas.node.status`。开启后 MUST 订阅任务/生成/视频生命周期与 `task.canceled`，按 tenant/canvas/node 映射为 `pending`/`running`/`succeeded`/`failed`/`partial`/`canceled` 并 upsert `canvas_node_status`，再发布 `canvas.node.status`；`GET /api/v1/canvas/{canvas_id}/task-status` MUST 按租户返回节点状态。

#### Scenario: 开启同步后取消状态映射为 canceled
- GIVEN `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=true`，任务事件带 tenant 与 canvas 上下文
- WHEN 派发 `task.canceled`
- THEN `CanvasSyncService` 将对应节点 `canvas_node_status.status` 更新为 `canceled`，`event_type=task.canceled`
- AND 再发布 `canvas.node.status` 事件（payload `node_status`/`status` 为 canceled，`source_event_type=task.canceled`），`GET /api/v1/canvas/{canvas_id}/task-status` 返回该节点 canceled

#### Scenario: 关闭同步时无画布副作用
- GIVEN `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false`
- WHEN 取消或完成任务并发布事件
- THEN `canvas_node_status` 无新增/更新、无 `canvas.node.status` 事件；`task.canceled` 仍按事件总线开关进入 event_store

#### Scenario: 画布状态查询租户隔离
- GIVEN 租户 A 的节点状态已同步
- WHEN 租户 B 查询相同 canvas_id 的 task-status
- THEN 返回空列表/不属于 A 的数据，跨租户任务事件不串入

### Requirement: 外部 broker 与 Webhook 依赖必须可选并显式 degraded 回退

`MEMORY_GATEWAY_EVENT_BUS_BACKEND=local` 为默认；redis/kafka/rabbitmq/nats 等 broker MUST 经 `importlib` 懒加载、可选；缺配置、缺依赖或发布失败 MUST 回退本地事件存储并把 `/health.backends.event_bus` 标为 `degraded=true` 与脱敏 reason，MUST NOT 向主链路抛出异常或谎称 broker 发布成功。

#### Scenario: 配置不可用 broker 时回退 local
- GIVEN `MEMORY_GATEWAY_EVENT_BUS_BACKEND=kafka` 但未配置 `KAFKA_BOOTSTRAP_SERVERS` 或未安装客户端
- WHEN 发布事件
- THEN 事件仍写入本地 `event_store`，`/health.backends.event_bus` 的 `requested=kafka`、`effective=local`、`degraded=true` 且 reason 已脱敏，不阻塞生成/取消

#### Scenario: 本地默认 backend 不产生伪降级
- GIVEN 默认 `MEMORY_GATEWAY_EVENT_BUS_BACKEND=local`
- WHEN 启动并发布事件
- THEN `/health.backends.event_bus` 为 local 且 `degraded=false`，无外网访问
