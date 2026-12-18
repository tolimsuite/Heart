# video-decompose 能力域规格

## Purpose

定义视频源登记、同步/队列拆解、递归与增量/重跑、版本树与差异、任务取消、片段/产物/记忆血缘与原子的既有契约行为，保证反复拆解可追溯、租户隔离、队列竞态安全与默认 local/mock 可运行。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 3–4、11、14、17 节及 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md)。相关能力域：memory-service、dedup、quality-gate、events-webhooks、security-compliance、platform-governance。

## Requirements

### Requirement: 视频源登记必须返回指纹并保持幂等去重语义

`POST /api/v1/videos` MUST 接受 `VideoCreateRequest`（`tenant_id/user_id/uri/filename/mime_type/size_bytes/metadata`），保存视频源并返回 `video_id`、`uri`、`sha256`、`video_fingerprint`、`duplicate_of_video_id`、`status` 等既有字段。相同来源的指纹重复登记 MUST 标记 `duplicate_of_video_id` 而不抹除既有记录；指纹后端默认 mock，缺依赖 MUST 回退并显式 degraded。

#### Scenario: 正常登记视频源
- GIVEN 默认 local/mock 配置与合法 `uri`、`filename`
- WHEN 调用 `POST /api/v1/videos`
- THEN 返回 200 和既有 `video_id`/`sha256`/`video_fingerprint` 字段，`video_source` 新增一行，`status` 为可用状态
- AND 可继续用 `video_id` 提交拆解任务

#### Scenario: 相同来源重复登记被标记为重复
- GIVEN `mock://videos/same-source.mp4` 已登记
- WHEN 以相同 `uri` 与 `filename` 再次调用
- THEN 第二次响应的 `duplicate_of_video_id` 等于第一次的 `video_id`，`video_fingerprint.placeholder` 保持既有结构
- AND 不物理删除第一次记录

#### Scenario: 指纹真实后端缺失时显式回退
- GIVEN `MEMORY_GATEWAY_VIDEO_FINGERPRINTER=provena_audit`（代码值）但依赖/配置缺失
- WHEN 登记视频
- THEN 回退本地 Mock 指纹并在 `video_fingerprint`/`/health.backends` 标记 `degraded` 与脱敏 reason，不伪造真实 PyAV/PDQ 指纹

### Requirement: 拆解任务必须支持同步、队列与既有 idempotency_key 语义

`POST /api/v1/decompose-tasks` MUST 接受 `DecomposeTaskRequest`，校验 `trigger_type ∈ {initial,rerun,incremental,manual,recursive}`，读取 `video_id` 并创建 `task_run`（`task_type=video_decompose`）。同步模式 MUST 完成拆解并返回既有 `task_id/status/result/idempotent_replay` 字段；`MEMORY_GATEWAY_TASK_ENGINE=queue` 时 MUST 返回 `queued` 并可由既有队列 Worker 异步完成。相同请求的 `idempotency_key` 重试 MUST 返回相同 `task_id` 且 `idempotent_replay=true`。

#### Scenario: 同步拆解成功并产出片段/产物/记忆
- GIVEN 已登记 `video_id` 且默认 synchronous 引擎
- WHEN 调用 `POST /api/v1/decompose-tasks`（如 `idempotency_key=video-initial-1`）
- THEN 返回 200，`status` 为 `succeeded`，`result.counts` 含 `segments`、`artifacts`、`memory_written` 等既有计数
- AND `GET /api/v1/videos/{video_id}/segments` 返回至少 scene 与 shot 片段、父子关系、artifacts 与关联 memory_items

#### Scenario: 相同 idempotency_key 重试返回既有结果
- GIVEN 已用 `idempotency_key=demo-initial-1` 成功完成一次拆解
- WHEN 用同一请求体再次调用 `POST /api/v1/decompose-tasks`
- THEN 返回 200，`idempotent_replay: true`，`task_id` 与首次相同，不新增拆解任务或复制记忆

#### Scenario: 队列模式返回 queued 并可查询
- GIVEN `MEMORY_GATEWAY_TASK_ENGINE=queue` 启动成功的 queue app
- WHEN 提交合法拆解请求
- THEN 返回 200 且 `status=queued`，任务进入本地进程队列，可由 `GET /api/v1/tasks/{task_id}` 查询进度与终态

#### Scenario: 非法 trigger_type 或悬空父任务被拒绝
- GIVEN `trigger_type` 不在允许集合，或 `parent_task_id` 不存在，或 `depth` 小于父任务深度+1
- WHEN 调用拆解端点
- THEN 返回 422 校验错误或 404（父任务不存在），不创建 `task_run`

### Requirement: 反复拆解必须支持递归、重跑/增量与版本树/差异

拆解 MUST 支持 `initial/rerun/incremental/manual/recursive` 触发与 `options.recursive`、`options.max_depth` 递归子任务，并 MUST 记录父子任务、depth、lineage 与版本差异。网关 MUST 提供 `GET /api/v1/videos/{video_id}/version-tree`、`GET /api/v1/tasks/{task_id}/version-tree` 与 `GET /api/v1/tasks/{task_id}/diff?against_task_id=`，并按身份租户隔离。

#### Scenario: 重跑保留父任务与血缘
- GIVEN 首次拆解任务成功
- WHEN 以 `parent_task_id=首次任务`、`trigger_type=rerun`、`rerun=true` 提交拆解
- THEN 新任务 `parent_task_id` 指向首次任务、`depth` 为父深度+1，血缘记录 `rerun_of`/`derived_from`
- AND 版本树接口返回父子节点，diff 接口返回与父任务的差异摘要

#### Scenario: 递归拆解生成 scene/shot/segment 子任务
- GIVEN 视频片段满足递归条件且请求 `options.recursive=true, max_depth>=1`
- WHEN 任务执行
- THEN 生成按 scope 限定的子任务并记录 `child_task_ids`/`recursive_plan`，子任务仍受同一租户和父任务血缘约束

#### Scenario: 跨租户查询版本树/差异被拒绝
- GIVEN 版本树/差异属于租户 A 的任务
- WHEN 租户 B 用其身份查询这些端点
- THEN 返回 404，不返回节点或差异内容

### Requirement: 队列任务可取消且取消结果不可被 Worker 覆盖

`MEMORY_GATEWAY_TASK_ENGINE=queue` 时，`POST /api/v1/tasks/{task_id}/cancel` MUST 可取消本租户内处于 `pending/queued/running/polling` 的任务并返回 200、`status=canceled` 与 `previous_status`。取消 MUST 使 queued job 不再执行；运行中的 Worker 完成/异常/超时后 MUST 丢弃结果且不重试。已取消重放 MUST 返回 200 `idempotent_replay=true`。同步引擎或终态任务 MUST 显式返回 409；不存在或跨租户 MUST 返回 404。

#### Scenario: 取消 queued 拆解任务
- GIVEN queue 模式下租户 A 的 `video_decompose` 任务处于 `queued`（如测试中暂停 Worker 启动）
- WHEN 租户 A 调用取消端点
- THEN 返回 200，`task_id` 正确，`status=canceled`、`previous_status=queued`、`canceled=true`、`finished_at` 非空、`execution_mode=queue`
- AND `GET /api/v1/tasks/{task_id}` 返回 `status=canceled`，后续 Worker 不执行该任务、不产生 segment

#### Scenario: 取消 running 任务后 Worker 结果被丢弃
- GIVEN 任务处于 `running`，Worker 即将返回 success、抛异常或超时
- WHEN 调用取消端点成功
- THEN 最终 `task_run.status` 保持 `canceled`，Worker 的结果/异常/超时不会覆盖它、不进入重试，并写 `task.canceled_result_discarded` 审计

#### Scenario: 重复取消与终态取消
- GIVEN 任务已是 `canceled`
- WHEN 再次调用取消端点
- THEN 返回 200、`idempotent_replay=true`、`status=canceled`，不重复发 `task.canceled` 事件或审计
- AND 对 `success/succeeded/partial/failed/timeout` 终态调用返回 409 `task_not_cancelable`，不改状态

#### Scenario: 同步引擎或跨租户取消被拒绝
- GIVEN 默认 `synchronous` 引擎或任务属于其他租户
- WHEN 调用取消端点
- THEN 已终态同步任务或非终态同步任务返回 409（错误码分别为 `task_not_cancelable`/`task_cancel_unsupported`），跨租户/不存在返回 404
- AND 不修改任务状态、不发布 `task.canceled` 事件

### Requirement: 拆解结果查询、任务查询与事件必须租户隔离且可追溯

`GET /api/v1/tasks/{task_id}`、`GET /api/v1/tasks/{task_id}/audit`、`GET /api/v1/videos/{video_id}/segments` MUST 按身份租户校验并返回既有必需字段。拆解生命周期 MUST 发布既有事件（`task.created`、`task.queued`、`task.running`、终态与 `video.decompose.completed`），取消发布 `task.canceled`；`task.canceled` 事件见 events-webhooks 规格。

#### Scenario: 查询任务详情与片段
- GIVEN 租户 A 已成功完成拆解
- WHEN 查询 `GET /api/v1/tasks/{task_id}` 与 `GET /api/v1/videos/{video_id}/segments`
- THEN 任务详情包含 `task_id`、`status`、`output`、`children`、`lineage`、`segment_count`；片段响应含 `video_id`、`video`、`count`、`segments`
- AND 片段项包含 `segment_type`、`parent_segment_id`、`artifacts`、`memory_items` 等既有字段

#### Scenario: 跨租户读取或取消被拒绝
- GIVEN 任务与视频属于租户 A
- WHEN 租户 B 查询任务、审计、片段或调用取消
- THEN 返回 404（取消/不存在资源），不返回租户 A 内容、不修改其数据

#### Scenario: 终态失败/降级不伪造成功
- GIVEN 拆解中真实媒体后端缺失、队列任务超时或下游失败
- WHEN 执行或查询任务
- THEN 任务状态显式记为 `failed`/`timeout`/`partial` 或对应 degraded 字段与原因，不写成 `succeeded`
- AND 已成功产出的片段/记忆保持可查询，不因失败被伪造补齐

### Requirement: durable 模式下视频拆解任务、递归子任务与取消/重试必须跨 Worker 正确

durable 模式下 `POST /api/v1/decompose-tasks` MUST 先把 `video_decompose` job 持久入队并返回 `status=queued`（execution_mode=durable）；Worker MUST 在无原进程闭包的情况下通过 task_id/payload 重建执行上下文并运行视频拆解，成功写回 task_run 输出与终态。递归子任务 MUST 同样作为持久 job 入队。队列重试 MUST 遵循既有 max_retries 与 backoff，超时写 timeout，取消 MUST 能阻止未执行任务并在运行任务返回后丢弃结果，不得覆盖 canceled。

#### Scenario: durable API 提交与恢复执行
- GIVEN Settings(task_engine=durable) 且无真实外部依赖的 local/mock 环境，已登记视频源
- WHEN 调用 POST /api/v1/decompose-tasks 获得 queued，然后（同一或新的）Worker 引擎领取执行
- THEN 响应 status=queued/execution_mode=durable，最终 task_run 为 success（或 partial）并有 segments/artifacts/counts；旧 synchronous/queue 的响应字段与流程不变

#### Scenario: 失败重试、超时与终止
- GIVEN durable job handler 第一次抛异常、第二次成功，max_retries>=1
- WHEN Worker 执行后
- THEN 第一次失败产生 task.retry 并重新可用，第二次成功产生 task.finished；attempts 与 max_attempts 恰当；超时不重试并写 timeout；attempts 超过 max_attempts 写 failed 且有 task.failed 审计

#### Scenario: 取消与完成竞态不覆盖
- GIVEN queued/运行中的 durable job
- WHEN 调用 cancel_task 或 API 取消后 Worker 返回成功/异常/超时
- THEN queued 不执行；运行中的 task_run 保持 canceled 且不写结果/finished，审计 task.canceled_result_discarded；终态任务取消返回 applied=false，不重复发 task.canceled

#### Scenario: 递归子任务也持久入队
- GIVEN durable job 的拆解结果含 recursive_plan 且 options.recursive=true
- WHEN handler 返回并调用 _spawn_recursive_children
- THEN 每个子任务创建 queued 的 task_run 与 `task_queue_job` 行（job_type=video_decompose，payload 含 scope/recursive/max_depth 等 options），不依赖原进程闭包；子任务 Workers 可独立领取并产出 child 结果

### Requirement: 可选真实 AI 节点必须可手工配置并具备 mock 契约回退

当 `MEMORY_GATEWAY_CAPTION_BACKEND=doubao_vision` 且设置 `DOUBAO_API_KEY`、`DOUBAO_VISION_MODEL` 时（summary 对应 `MEMORY_GATEWAY_SUMMARY_BACKEND=llm` 与 `DOUBAO_SUMMARY_MODEL`，embedding 对应 `MEMORY_GATEWAY_EMBEDDING_BACKEND=doubao` 与 `DOUBAO_EMBEDDING_MODEL`），并且 task engine 为 queue/durable 时，video pipeline 的对应节点 MUST 通过 OpenAI-compatible `/chat/completions` 或 `/embeddings` 使用真实服务；默认 mock 配置 MUST 保持原行为。

#### Scenario: mock 契约请求与结果
- GIVEN 用 httpx.MockTransport 配置 Doubao 适配器对应模型和 key
- WHEN 执行 caption/summary/embedding 节点
- THEN 请求包含 Bearer 鉴权、预期模型与 messages/base64 图片/input；输出为对应 schema（caption/摘要 JSON/向量并 upsert）；backend/requested_backend/degraded 标记正确

### Requirement: 缺配置或上游失败必须显式降级且不泄露密钥

缺少 API Key、模型名、图片材料或上游 HTTP 错误、JSON 解析失败时，适配器 MUST 回退到既有 Mock 输出并标 degraded=true、degradation_reason 包含缺失/错误原因；不得把 Key 放入输出、metrics 或 audit；不得伪造 backend 真实成功。

#### Scenario: 降级与密钥边界
- GIVEN 无 `DOUBAO_API_KEY` 或上游返回 500
- WHEN 调用适配器
- THEN backend=mock、degraded=true、reason 为 missing_credentials 或 doubao_http_status:500；输出与 metadata 不包含 key；默认 local 全量测试与 demo 不变

