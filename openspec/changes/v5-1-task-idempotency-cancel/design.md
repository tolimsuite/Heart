# 技术设计：V5-1 生成任务幂等提交与可取消任务生命周期

> 对应提案：[proposal.md](proposal.md)；规格增量：[specs/](specs/)；实施清单：[tasks.md](tasks.md)。

## 1. 目标与硬不变量

- 用户原始 Prompt 仍必须经过 Prompt 增强与 Harness，绝不直通上游；`ProviderRequest` 字段集合保持 `task_id/trace_id/provider/model/prompt/params/metadata`，`extra="forbid"`，不得出现 `raw_prompt`。幂等实现只包裹既有 `container.orchestrator.run_generation(payload)` 调用，不改其中任何一步。
- `QualityGate.evaluate` / `write_evaluate` / `dedup_relation` 既有必需字段不改；既有生成/拆解/记忆的请求体字段与响应必需字段不改。
- 默认 local/mock 一键可跑；无新增外部服务或密钥。SQLite 自动建表，Postgres 迁移 011 可选。
- 所有 `/api/v1/*` 新端点必须契约登记、租户隔离、RBAC 校验；新端点 `POST /api/v1/tasks/{task_id}/cancel` 沿用 `SecurityContextMiddleware` 统一解析身份与 `required_permission` 映射。
- 真实依赖/能力缺失时显式拒绝（`task_cancel_unsupported`）或显式开关退化（`idempotency_enabled=false`），不伪造成功。

## 2. 目录落位与依赖方向

依赖方向保持 `api -> application -> domain <- infrastructure`；`application` 不直接 import `infrastructure` 或 `api`，`api` 不 import `infrastructure`（由 `tests/unit/test_architecture.py` 持续校验）。

| 层 | 文件（新增/修改） | 职责 |
|---|---|---|
| domain | `app/domain/models/events.py`（改，仅追加 `task.canceled` 到 `EVENT_TYPES`） | 领域事件类型登记；不引入框架依赖。 |
| application | `app/application/orchestration/idempotency.py`（新增） | `IdempotencyService`：key 校验、规范化指纹、占用/完成/撤销、TTL、重放与冲突判定、审计/指标。只依赖 `app.domain.ids`、`app.domain.errors`、typing 与 settings 鸭子类型。 |
| application | `app/application/orchestration/task_lifecycle_service.py`（新增） | `TaskLifecycleService.request_cancel`：租户内任务读取、终态/取消中判定、调用引擎取消能力、只读返回。终态常量在本层声明，**不** import infrastructure 的 TaskState。 |
| application | `app/application/events/canvas.py`（改） | `_SOURCE_EVENTS` 与 `_TASK_STATUS` 追加 `task.canceled` → `canceled`。 |
| application | `app/application/security/rbac.py`（改） | `ALL_PERMISSIONS` 追加 `task:cancel`；`editor` 追加该权限；`required_permission` 对 `POST /api/v1/tasks/.../cancel` 返回 `task:cancel`，其他 tasks 路由仍 `task:read`。 |
| infrastructure | `app/infrastructure/tasks/queue_engine.py`（改） | 引入 `threading.RLock` 保护取消标记与状态写回；`cancel()` 不再覆盖终态；Worker 完成/异常/超时路径丢弃被取消任务的结果；取消后不重试。 |
| infrastructure | `app/infrastructure/persistence/database.py`（改，仅 `SCHEMA_SQL`） | 追加 `idempotency_record` 表与 `idx_idempotency_record_expires_at` 索引；`_ensure_columns` 无需新增列。Postgres schema 由同一 DDL 派生。 |
| config | `app/config/settings.py`（改） | 新增 `idempotency_enabled: bool = True`、`idempotency_ttl_hours: int = 24` 及 `get_settings()` 环境变量读取（TTL clamp 1..168）。 |
| api | `app/api/v1/generation.py`（改） | 读取 `Idempotency-Key` 请求头；通过 `container.idempotency_service` 包裹既有生成执行（编排 → 水印 → 事件）；重放设置 `Idempotency-Replayed: true` 响应头。 |
| api | `app/api/v1/tasks.py`（改） | 新增 `POST /api/v1/tasks/{task_id}/cancel`：调用生命周期服务、按结果发 `task.canceled` 事件、返回精简响应；错误使用 `GatewayError`。 |
| composition root | `app/container.py`（改） | 构造并注册 `idempotency_service`、`task_lifecycle_service`；Container dataclass 追加对应字段。 |
| migrations | `migrations/011_v5_1_task_idempotency.sql`（新增）、`migrations/README.md`（改） | 可重复执行的 PostgreSQL 迁移与回滚说明。 |
| tests | `tests/unit/test_v5_1_idempotency.py`、`tests/unit/test_v5_1_task_cancel.py`、`tests/contract/test_v5_1_contracts.py`、`tests/integration/test_v5_1_idempotency_cancel.py` | 见第 9 节。 |
| demo/docs | `scripts/demo_flows.py`、`docs/v1-contracts.md`、`docs/architecture-overview.md`、`README.md`、`.env.example` | 第 10 节。 |

**aid-studio 对应模块**：本次不改 aid-studio（`aid-studio/frontend/web/app/canvas`、`aid-studio/frontend/web/components/studio/canvas`、`aid-studio/aid-business/aid-business-main/src/main/java/com/aid/canvas` 等均不动）。它未来只能在自身服务端代理内调用网关 `/api/v1/*`、`/health`、`/metrics`；不得直接访问 `idempotency_record` 表。本次不改 C 端画布、不恢复登录/租户/配额/充值。

## 3. 配置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED` | `true` | 仅当请求携带 `Idempotency-Key` 时生效；`false` 时忽略该头，显式回到 V1–V4 行为。 |
| `MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS` | `24` | 幂等记录保留小时数；读取时 clamp 到 1..168。 |

`Settings` 为 frozen dataclass，新增字段带默认值，既有 `Settings(...)` 测试构造不需修改。不新增任何密钥类配置；幂等 key 是客户端请求标识，不是凭据。

## 4. 数据模型与迁移 011

### 4.1 表 DDL（SQLite `SCHEMA_SQL` 与 `migrations/011_v5_1_task_idempotency.sql` 保持一致）

```sql
CREATE TABLE IF NOT EXISTS idempotency_record (
    tenant_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    response_json TEXT,
    task_id TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, operation, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_idempotency_record_expires_at
    ON idempotency_record(expires_at);
```

- **可空/默认策略**：必填 `tenant_id`/`operation`/`idempotency_key`/`request_fingerprint`/`created_at`/`expires_at` 非空；`status` 非空默认 `in_progress`；`response_json`、`task_id`、`completed_at` 可空（占位阶段尚无响应）。不设置任何指向业务表的外键，避免取消/删除流程与幂等缓存的级联耦合。
- **迁移编号**：`011_v5_1_task_idempotency.sql`（前置最大为 010）。全部 `IF NOT EXISTS`，可重复执行。`PostgresDatabase.init_schema()` 从 `SCHEMA_SQL` 派生，因此新库也会自动获得该表；已有 PostgreSQL 部署由迁移执行器应用 011。
- **回滚**：`DROP INDEX IF EXISTS idx_idempotency_record_expires_at; DROP TABLE IF EXISTS idempotency_record;`。仅丢弃幂等缓存；无既有表列/数据受影响，无需数据回填。
- **不新增 raw_prompt 列**：`request_fingerprint` 是规范化请求（含 `raw_prompt`）的 SHA-256；`response_json` 是首次成功响应快照（与返回给客户端的既有响应一致，可能含 `enhanced_prompt` 等派生文本，但既有响应没有 `raw_prompt` 回显字段）。审计/指标 detail 只记录 operation/幂等 key/计数，不写 Prompt 原文。`operation` 固定 `generation.create`，为未来扩展预留但本次仅一种值。

## 5. 生成任务幂等提交流程

### 5.1 请求与指纹

- 请求头：`Idempotency-Key`，HTTP Header 名大小写不敏感（Starlette 读取）。取值先 `strip()`；空/缺省→未提供。合法格式：长度 1–128，仅 `[A-Za-z0-9_.:-]`；非法→`ValidationError`（code `validation_error`, HTTP 422, details `{"field": "Idempotency-Key"}`），不创建记录、不回显值。
- 作用域：`(tenant_id, operation, idempotency_key)`，`tenant_id` 来自既有 SecurityContextMiddleware 解析（与资源隔离同一身份，不信任 body 默认值）；`operation = "generation.create"`。因此租户间不会互相重放。
- 请求指纹：`sha256(canonical_json(payload.model_dump(mode="json")))`。canonical JSON = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` 的 UTF-8 编码。指纹覆盖 `raw_prompt/tenant_id/user_id/project_id/canvas_id/product/model/.../options` 全部字段（仅参与哈希，不保存原文）。
- 指纹在中间件注入身份/default 之后、调用编排器之前计算；同一请求重试的默认值一致。

### 5.2 状态机与调用顺序

`idempotency_record.status` 只有 `in_progress`、`completed` 两态；`execute()` 在 API 线程同步完成占位/完成/撤销：

```text
API 带 key
  └─ IdempotencyService.execute(tenant_id, user_id, operation, key, payload, call)
       1. 开关 false → call()，无记录（既有路径）
       2. 校验 key → 非法 422
       3. 计算 fingerprint
       4. 查记录：
            · 不存在或 expires_at <= now → 删除过期项（如有）→ 尝试 INSERT in_progress 占位
            · 已存在且 fingerprint 不同 → 409 idempotency_conflict（audit idempotency.conflict）
            · 已存在 in_progress → 409 idempotency_in_progress
            · 已存在 completed → 返回 response_json（重放，audit idempotency.replay）
       5. 占位成功：try call() → 成功 complete(response_json, task_id, completed_at) → 返回首次响应；
                     except: abort 删除 in_progress 占位 → 原样抛出
```

- 占位 INSERT 依赖主键唯一约束解决并发；INSERT 冲突（任意异常）后重新查询：能查到则按指纹/状态返回 replay/in_progress/conflict；查不到则原样抛出数据库异常（**不**吞掉真实存储故障，也不伪造成功）。
- `call()` 是既有生成端点主体：`container.orchestrator.run_generation(payload)` → 水印 `apply_to_response`（既有 best-effort，逻辑不变）→ `_publish_generation_events(...)`。成功后才 `complete`；因此 `provider_input.raw_prompt_passthrough` 仍为 false，首次执行链路不缩减。
- 幂等命中直接返回首次响应 JSON，**不**再调用 `orchestrator`、Provider、记忆写入、水印、事件发布；不产生新的 `task_run`/`generation_task`。响应头 `Idempotency-Replayed: true` 仅重放时设置。
- 过期清理是访问式（lazy）：查记录时若 `expires_at <= iso_now()`（UTC ISO 字符串比较），先 `DELETE` 该行再按新请求占位；无后台 Worker。
- 审计：`idempotency.replay`（resource_type `idempotency`，detail 含 operation，不含原文）、`idempotency.conflict`；指标 `metrics.incr("idempotency.replay")` / `("idempotency.conflict")` / `("idempotency.in_progress")`，均 best-effort try/except，不因审计/指标异常打断业务。

### 5.3 API 接入（`app/api/v1/generation.py`）

```python
header_key = request.headers.get("Idempotency-Key")
if header_key is None or not header_key.strip():
    return _execute_generation(...)          # 原样字节级路径
result, replayed = container.idempotency_service.execute(
    tenant_id=identity.tenant_id, user_id=payload.user_id,
    operation="generation.create", idempotency_key=header_key,
    payload=payload, call=lambda: _execute_generation(...),
)
if replayed: response.headers["Idempotency-Replayed"] = "true"
return result
```

`_execute_generation` 抽出原端点主体（orchestrator → watermark → `_publish_generation_events`），不传 key 时行为与旧代码一致。FastAPI `Response` 参数仅用于 attach 响应头。

## 6. 任务取消生命周期

### 6.1 端点契约

`POST /api/v1/tasks/{task_id}/cancel`，无新增请求体。成功与幂等重放返回 200：

```json
{
  "task_id": "task_...",
  "task_type": "video_decompose",
  "status": "canceled",
  "previous_status": "queued",
  "canceled": true,
  "idempotent_replay": false,
  "finished_at": "2026-...Z+00:00",
  "execution_mode": "queue"
}
```

| 条件 | HTTP | 结果 |
|---|---|---|
| 本租户任务，状态 `pending|queued|running|polling`，queue 引擎 | 200 | 调 `QueueTaskEngine.cancel`；`status=canceled`；发布一次 `task.canceled` |
| 本租户任务，已 `canceled` | 200 | `idempotent_replay: true`，`previous_status: canceled`，不重复发事件 |
| 终态 `success|succeeded|partial|failed|timeout`（含同步引擎已完成的任务） | 409 | `error.code: task_not_cancelable`，`details.status` 为当前状态；审计 `task.cancel.rejected` |
| 非终态但引擎没有 cancel 能力（同步引擎） | 409 | `error.code: task_cancel_unsupported`，不声称已中断 |
| 不存在或不属于当前租户 | 404 | `not_found`；不泄露存在性 |
| 调用方缺乏权限 | 403 | 由既有中间件返回 `forbidden` 并写 `rbac.denied` |

### 6.2 领域落位与依赖

- `TaskLifecycleService` 位于 `app/application/orchestration/task_lifecycle_service.py`，构造注入 `db`（可选）、`task_repository`、`task_engine`、`audit` 鸭子类型；不 import infrastructure；终态/可取消集合在 application 本地定义：可取消 `{"pending","queued","running","polling"}`；`canceled` 特殊重放；其余视为终态拒绝。
- `app/api/v1/tasks.py` 只做身份解析、调用服务、响应形状与 best-effort 事件发布；不直接修改数据库。
- `app/container.py` 构造 `TaskLifecycleService(db=db, task_repository=task_repository, task_engine=task_engine, audit=audit)` 并挂到 `container.task_lifecycle_service`。

### 6.3 QueueTaskEngine 竞态修复（`app/infrastructure/tasks/queue_engine.py`）

- 新增 `self._state_lock = threading.RLock()`。`submit`、`cancel`、Worker 的每次状态写回都在锁内完成；`run()` 本身在锁外执行（不阻塞取消请求）。
- `cancel(task_id)`：在锁内重读任务；不存在/已在终态（`TERMINAL_TASK_STATES`）直接原样返回，不修改；否则记下 `previous_status`，加入 `_canceled`，`tasks.update(status=canceled, output={canceled:true, execution_mode, previous_status}, finished=True)`，审计 `task.canceled`。
- Worker `_worker_loop`：
  - 取到 job 时若 `task_id in _canceled` → 跳过执行（已 queued 不跑）。
  - `run()` 正常返回后，在锁内检查 `_canceled`：若已取消 → 丢弃结果，不更新 `task_run` 状态/输出，审计 `task.canceled_result_discarded`，继续下一 job。
  - `FutureTimeoutError` 分支同样先检查取消；已取消则不写 `timeout`。
  - `except Exception`：锁内若已取消 → 放弃重试/失败写回并审计丢弃；否则按既有重试/失败流程（`time.sleep` 在锁外）；退避结束后若已取消则不再入队。
  - 若 Worker 先拿锁写入终态，随后 `cancel()` 在锁内看到终态则原样返回；`TaskLifecycleService.request_cancel` 收到非 `canceled` 状态时按 409 `task_not_cancelable` 返回。
- 语义声明：取消是状态机/结果提交层面的 best-effort，不会抢占式中断已发起的 Provider 调用或回滚已发生的记忆写入；但取消后的任务状态不会被结果覆盖，也不会再次重试。

### 6.4 RBAC 与租户隔离

- `app/application/security/rbac.py`：`ALL_PERMISSIONS` 增加 `task:cancel`，`ROLE_PERMISSIONS['editor']` 增加 `task:cancel`（owner/admin 自动全部拥有；viewer/auditor 不拥有）。`required_permission`: `p.startswith('/api/v1/tasks')` 且 `m == 'POST'` 且 `p.endswith('/cancel')` → `task:cancel`，其余 tasks 仍 `task:read`。
- 既有 `SecurityContextMiddleware` 解析 Header/API Key 身份并对 `scopes` 检查该权限；不改中间件本身。跨租户取消由 `TaskLifecycleService` 的任务 tenant 比对返回 404。
- 幂等记录按 `tenant_id` 作为主键一部分，中间件先解析身份；不新增绕过路径。

### 6.5 事件、画布同步与审计

- `app/domain/models/events.py`：`EVENT_TYPES` 追加 `task.canceled`（仅清单补充；`EventEnvelope` 字段不变）。
- `app/api/v1/tasks.py` 取消成功（真正状态变更，不含重放）后调用既有 `publish_event(container, 'task.canceled', tenant_id=identity.tenant_id, user_id=task.user_id, project_id=..., canvas_id=..., task_id=..., trace_id=task.trace_id, payload={'task_type':..., 'status':'canceled', 'previous_status':..., 'video_id':...}, source='task-cancel', idempotency_key=f'task.canceled:{task_id}')`。project/canvas 从任务 `input_json.options`（拆解请求）或顶层字段安全提取。`publish_event` 既有 best-effort；`event_bus_enabled=false` 时返回 None，不报错。
- `app/application/events/canvas.py`：`_SOURCE_EVENTS` 追加 `task.canceled`；`_TASK_STATUS['task.canceled'] = 'canceled'`。`handle_event` 既有 upsert 逻辑复用，节点状态写 `canceled`，再发 `canvas.node.status`（`node_status: canceled`）。`canvas_sync_enabled=false` 时既有逻辑直接不注册/返回 None，不产生画布数据。
- 审计：引擎 `task.canceled`（detail `previous_status`、`execution_mode`）；丢弃结果时 `task.canceled_result_discarded`；服务对 409 写 `task.cancel.rejected`（detail 仅 reason 与当前状态，不含输入）。指标：取消成功 `metrics.incr('task.canceled', task_type=...)`（try/except）。

## 7. 默认 local/mock 路径如何保持可运行

- 无新外部依赖、无新密钥：`Settings` 默认 `profile=local`、`task_engine=synchronous`、`provider=mock`、`event_bus_backend=local` 均不变。
- SQLite：`Database.init_schema()` 执行 `SCHEMA_SQL` 自动创建 `idempotency_record`（新库/旧 SQLite 文件升级均无破坏性 ALTER）。
- 生成幂等：local/mock 下只对带 `Idempotency-Key` 的请求启用，首次请求仍走现有 orchestrator（mock provider、规则质量门禁、记忆写入）；重放不调用外部或内部模型。
- 取消：默认同步引擎下任务随 200 响应已终结，取消调用返回显式 409；只有显式设置 `MEMORY_GATEWAY_TASK_ENGINE=queue` 才可演示取消，queue 是既有进程内线程实现（`queue_engine.py`），不依赖 Redis/Kafka/Celery。
- 所有新增测试使用 `tmp_path` SQLite 与 TestClient；demo 使用临时目录与本地 queue app，可 `python scripts/demo_flows.py` 一键执行。

## 8. 兼容性、降级与回滚

- **不破坏既有契约**：新增 HTTP Header/新路径/新事件类型/新权限/新表/新设置，全部为可选增量。不携带 `Idempotency-Key` 时生成逻辑与旧版相同；`DecomposeTaskRequest.idempotency_key` 及 `idempotent_replay` 语义不变。
- **显式降级/拒绝**：幂等开关关闭 → 不提供幂等（不假装提供）；同步引擎取消 → 409 `task_cancel_unsupported`；终态取消 → 409 `task_not_cancelable`；事件发布失败 → 状态仍持久化且没有伪造事件。无真实外部依赖可失败时绝不报成功。
- **运行期回滚**：`MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false` 立即回退生成行为；停用取消端点/不调用即可；表保留不读。**数据回滚**：011 回滚仅 DROP `idempotency_record`；既有表无变更。**代码回滚**：见 proposal 的文件清单。
- **风险**：旧 API Key 无 `task:cancel` scope 时新端点 403；取消不中断已发起的上游调用；并发重复 key 返回 409 需重试。对应缓解见 proposal。

## 9. 测试策略

| 类型 | 文件 | 关键断言 |
|---|---|---|
| unit | `tests/unit/test_v5_1_idempotency.py` | key 校验/规范化指纹稳定性（dict 顺序无关、字段变化敏感）、TTL 过期、开关默认值/settings env、`IdempotencyService` 状态机（占位→完成→重放；冲突；in_progress；异常 abort；过期重建），不依赖网络。 |
| unit | `tests/unit/test_v5_1_task_cancel.py` | `QueueTaskEngine` queued 跳过、running 取消后正常结果/异常/超时不覆盖 canceled、不重试、重复取消不重复审计；并发竞态（事件控制 run 返回时机）；`CanvasSyncService` 映射 canceled 与关闭开关；`required_permission`/角色矩阵 `task:cancel`。 |
| contract | `tests/contract/test_v5_1_contracts.py` | OpenAPI 含新 cancel 路由；`Idempotency-Key` header 声明/文档登记；新响应字段；错误码；`ProviderRequest` 仍无 raw_prompt 且 extra=forbid；`QualityGate.evaluate` / `write_evaluate` / `dedup_relation` 冻结断言；`EVENT_TYPES` 含 `task.canceled`。 |
| integration | `tests/integration/test_v5_1_idempotency_cancel.py` | API 级：首次带 key 生成→重放同 task_id 且不新增 task 行/provider 调用（可通过 audit 或行计数）、响应头、409 冲突不新增行、422 非法 key、跨租户同 key 独立；RBAC viewer 403、editor 200、scoped key 403；queue 模式 queued 取消 200→404 跨租户→重放 200、running 取消竞态、终态 409、同步模式 409；`task.canceled` 事件/画布节点/审计；capacity 等。 |
| demo | `scripts/demo_flows.py` | 在既有 demo 后追加：带 `Idempotency-Key` 的生成回放打印 `Idempotency-Replayed=true` 与同 task_id；队列模式 app 的 queued `video_decompose` 任务经取消端点返回 canceled 并 `GET` 验证。全脚本可一键运行。 |
| 回归 | 既有全部 `tests/**` | 全量 `pytest -q` 通过（基线 209 个测试），`test_architecture.py` 依赖方向通过、`test_v4_contract_registration.py` 路由登记通过。 |

## 10. 文档同步与契约登记

- `docs/v1-contracts.md` 新增第 17 节：V5-1 幂等/取消增量（路径、Header、错误码、响应字段、RBAC 权限、事件、表、配置、默认 local 行为、冻结字段声明）。
- `docs/architecture-overview.md` 末尾追加 V5-1 落地补充：新服务/队列锁/事件映射/迁移 011/本地保持。
- `README.md` 末尾追加 V5-1 功能说明、调用示例（curl 带 `Idempotency-Key`、取消端点）、默认开关与已知限制。
- `.env.example` 末尾追加 V5-1 两变量（默认 true / 24），不新增密钥项。
- `migrations/README.md` 追加 011 说明与回滚。
- 变更规格四件套位于 `openspec/changes/v5-1-task-idempotency-cancel/`：`proposal.md`、`design.md`、`tasks.md`、`specs/{generation,video,events,security,platform}/spec.md`。
