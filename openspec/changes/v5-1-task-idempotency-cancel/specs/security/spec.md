# security 能力域规格增量（V5-1）

> 本文件是现有能力域 **security** 的增量规格，不新建重复能力域。基线契约与既有行为见：[docs/v1-contracts.md](../../../../../memory-gateway/docs/v1-contracts.md) 第 13 节（V4-1 身份/RBAC/API Key）、[docs/v4-design.md](../../../../../memory-gateway/docs/v4-design.md) 第 3–5 节、[app/application/security/rbac.py](../../../../../memory-gateway/app/application/security/rbac.py)。
> 规格格式：`## ADDED Requirements` → `### Requirement:` → `#### Scenario:`；所有场景使用 GIVEN/WHEN/THEN。

## ADDED Requirements

### Requirement: 新增端点和幂等记录必须满足租户隔离与 RBAC

`POST /api/v1/tasks/{task_id}/cancel` 必须经既有 `SecurityContextMiddleware` 统一鉴权并登记所需权限 `task:cancel`；`Idempotency-Key` 记录必须按租户隔离。任何新增能力不得绕过既有身份与租户校验。

#### Scenario: RBAC 开启时 viewer/auditor 被 403 拒绝
- GIVEN `MEMORY_GATEWAY_RBAC_ENABLED=true`，调用方经可信 Header 或 API Key 解析为 `viewer`（或 `auditor`）角色
- WHEN 对存在的本租户任务调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 403 `forbidden`，`detail.permission == 'task:cancel'` 并写 `rbac.denied` 审计
- AND 任务状态不变，不发布 `task.canceled` 事件

#### Scenario: 具备 task:cancel 的 owner/admin/editor 可取消，受限 scope 的 API Key 被拒绝
- GIVEN RBAC 开启且任务属于调用方所在租户
- WHEN `owner`、`admin`、`editor`（或 scope 包含 `task:cancel` / `*` 的 API Key）调用取消端点
- THEN 通过权限校验并按任务状态返回 200 或 409
- AND 当带 scopes 的 API Key 的 scopes 不含 `task:cancel` 时返回 403 且不修改任务

#### Scenario: 跨租户访问被拒绝为 404
- GIVEN 租户 A 存在 queued 任务，调用方身份为租户 B（Header 或 API Key 绑定）
- WHEN 调用 `POST /api/v1/tasks/{task_id}/cancel`
- THEN 返回 404 `not_found`，不修改任务，不出现租户 A 的任务信息/事件

#### Scenario: 默认 local 模式无需 Key 可一键运行
- GIVEN 默认 local 配置（AUTH/RBAC/API_KEY_AUTH/RATE_LIMIT 全为 false）
- WHEN 不携带任何 Key 调用生成幂等端点或取消端点
- THEN 以既有默认身份 `tenant_demo`/`user_demo` 正常处理，幂等回放与队列取消均可在本地工作
- AND 不要求新增任何密钥环境变量

#### Scenario: 声明冲突与未知权限不因新端点而绕过
- GIVEN 请求同时通过 Header 与 body/query 对同一维度声明不同 tenant/user/project/canvas
- WHEN 调用生成端点（带 `Idempotency-Key`）或取消端点
- THEN 既有中间件在进入业务前返回 403 `tenant_conflict`/`user_conflict` 等，不创建幂等记录、不取消任务
- AND 幂等记录仅按已解析的 `tenant_id` 查询，相同 key 不会跨租户回放

#### Scenario: 幂等记录与审计不落敏感原文
- GIVEN 生成请求带有 `raw_prompt` 与敏感文本，携带 `Idempotency-Key`
- WHEN 首次执行、重放、冲突与取消被审计/计数
- THEN `idempotency_record` 不新增 raw_prompt 列（`request_fingerprint` 为请求规范化 JSON 的 SHA-256，`response_json` 为与返回客户端一致的首次响应快照），审计 `detail` 与 `/metrics` 标签不含 raw_prompt 或任何密钥
- AND 既有密钥仅来自环境变量的约束不变，`ProviderRequest` 字段集合与 `extra="forbid"` 不变（新增 Header 不进入 ProviderRequest）
