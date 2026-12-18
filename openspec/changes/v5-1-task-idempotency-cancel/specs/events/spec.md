# events 能力域规格增量（V5-1）

> 本文件是现有能力域 **events** 的增量规格，不新建重复能力域。基线契约与既有行为见：[docs/v1-contracts.md](../../../../../memory-gateway/docs/v1-contracts.md) 第 14 节（V4-2 事件/画布同步）、[docs/v4-design.md](../../../../../memory-gateway/docs/v4-design.md) 第 9 节、[app/domain/models/events.py](../../../../../memory-gateway/app/domain/models/events.py) 的 `EVENT_TYPES`。
> 规格格式：`## ADDED Requirements` → `### Requirement:` → `#### Scenario:`；所有场景使用 GIVEN/WHEN/THEN。

## ADDED Requirements

### Requirement: 成功取消任务发布 task.canceled 事件并同步画布

当取消使任务从非终态进入 `canceled` 时，必须向既有事件总线发布一次 `task.canceled` 事件；开启 `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=true` 时，`CanvasSyncService` 必须把该事件同步为画布节点的 `canceled` 状态。事件发布保持 best-effort，不改变已持久化的取消结果。

#### Scenario: 取消成功发布一次 task.canceled 事件
- GIVEN 事件总线开启（默认 local）、租户 A 的 `video_decompose` 任务处于 queued，任务 options 带 `project_id` 与 `canvas_id`
- WHEN 租户 A 调用取消端点成功
- THEN `event_store` 新增一条 `task.canceled` 事件，`tenant_id` 为租户 A，`task_id` 为该任务，`project_id`/`canvas_id` 取自任务上下文，`trace_id` 与任务一致
- AND `payload` 至少含 `task_type`、`status: canceled`、`previous_status`，且经既有事件脱敏，不含 raw_prompt 或密钥
- AND 重复调用取消端点（`idempotent_replay: true`）或对终态任务的 409 请求不再新增 `task.canceled` 事件

#### Scenario: 开启画布同步时节点状态映射为 canceled
- GIVEN `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=true`，事件总线为 local 默认
- WHEN `task.canceled` 事件被派发
- THEN `CanvasSyncService` 订阅该事件类型并将对应 `canvas_node_status`（按 tenant/canvas/node 定位）的 `status` 更新为 `canceled`
- AND 再发布一条 `canvas.node.status` 事件，payload 的 `node_status` 与 `status` 均为 `canceled`，`source_event_type` 为 `task.canceled`
- AND `GET /api/v1/canvas/{canvas_id}/task-status` 按既有租户隔离返回该节点 `status: canceled`

#### Scenario: 画布同步关闭时不产生画布记录或节点事件
- GIVEN `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false`（默认）
- WHEN 取消任务成功且发布 `task.canceled`
- THEN 不新增/更新 `canvas_node_status`，不发布 `canvas.node.status` 事件
- AND `task.canceled` 仍按事件总线开关进入 `event_store`，既有任务取消状态不受影响

#### Scenario: 事件总线关闭或发布失败时不伪造事件且取消状态仍保留
- GIVEN `MEMORY_GATEWAY_EVENT_BUS_ENABLED=false`，或事件发布过程中事件写入失败
- WHEN 取消端点成功将任务置为 `canceled`
- THEN 取消仍返回 200，`GET /api/v1/tasks/{task_id}` 的 `status` 仍为 `canceled`
- AND 不产生伪造的 `task.canceled`/`canvas.node.status` 事件，也不把取消结果回滚为未取消

#### Scenario: 事件与画布查询继续遵循租户隔离
- GIVEN 租户 A 的任务取消产生了 `task.canceled` 与（开启同步时）`canvas.node.status` 事件
- WHEN 租户 B 查询 `GET /api/v1/events`、`GET /api/v1/canvas/{canvas_id}/task-status` 或 `GET /api/v1/tasks/{task_id}/audit`
- THEN 租户 B 看不到租户 A 的事件/画布节点/审计（跨租户任务查询为 404）
