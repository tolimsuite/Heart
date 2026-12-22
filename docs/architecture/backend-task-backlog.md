# Heart 后端补齐任务清单

> 基于代码快照 `main` @ `1220ded` 与 [后端缺口评估报告](./backend-gap-review.md) 整理。P0 第一批实现进度见下，其余仍待处理。

## 使用方式

- 先完成全部 P0，再进入 P1；P2 测试与发布门禁可以随各个任务逐步补，不要等到最后。
- 每个任务完成时至少交付：实现代码 + 契约/迁移更新 + 自动化测试 + 必要文档；P0 任务需要故障注入验证，不能只用 happy path 单测。
- 第一批建议：`p0-gen-async` → `p0-gen-worker` → `p0-callback` 作为一条线；同时并行 `p0-failclosed`、`p0-tx-outbox`、`p0-safe-fetch`、`p0-tenant-authz`。
- 依赖只表示建议的开工前置，不阻止先行做接口/测试设计。

## 当前进展（P0 与 P1）

- **已完成**：
  - `p0-gen-async`：`POST /api/v1/generation/tasks` 支持 `async_mode=true` 返回 202 + `task_id`，持久化进入 Durable 队列，支持查询、取消与 Idempotency-Key 重放；默认同步路径保持兼容。
  - `p0-oidc`：登录 state 改为数据库共享、单次消费（SQLite schema + PostgreSQL 迁移 014）；新增 `BRAINID_OIDC_ALLOW_NON_ADMIN_SESSIONS` 开关支持普通用户会话，管理员配置面仍只允许 admin；已验证跨实例 state 消费与普通用户权限边界。
  - `p0-failclosed`：生产 PostgreSQL/对象存储/向量后端构建失败不再静默降级；新增 `/health/ready`；新增 `evaluate_production_readiness()` 与 `MEMORY_GATEWAY_PRODUCTION_READINESS_STRICT` 严格门禁，将 mock provider/media、rule quality、同步任务引擎、本地对象存储、policy 禁用、未配置 Redis 提升为阻断项；`scripts/production_preflight.py --ready` 可单独运行 readiness 检查。本轮补齐：`/health/ready` 改为实时探测数据库（`SELECT 1`）、对象存储（local/S3 healthcheck）与向量库（Qdrant probe 等），启动期 degraded 保留阻断、运行期探测失败可追踪并可在恢复后重新 ready；`MEMORY_GATEWAY_PRODUCTION_READINESS_STRICT` 默认改为 true；媒体预检改查 9 个实际节点后端（preprocess/scene/keyframe/ocr/asr/caption/summary/embedding/video_fingerprinter），不再被未生效的 `media_backend` 单字段假绿。
  - `p0-safe-fetch`：URL Guard 对域名做 DNS 解析并校验全部解析地址，拒绝回环/私网/保留地址及解析失败；Webhook 每次发送前重新校验、固定连接到首个校验通过的 IP（Host 头与 TLS SNI 保留原始主机名）、禁止跟随重定向（3xx 视为失败），并校验端口。
  - `p0-gen-worker`：generation Durable handler 与故障恢复已补强。重试前优先复用已持久化的 `generation_task.result_json`（不重复写记忆/输出并跳过重复水印 provenance）；模拟“已写记忆但结果未落库”的崩溃后重跑会通过 `memory_write_event` 守卫跳过重复记忆写入；取消会在开始、Provider 调用前后传播并终止；幂等记录 `in_progress` 租约过期接管继续生效。
  - `p0-tenant-authz`：OIDC 会话禁止在普通 AI 接口覆盖 tenant/user；普通用户只能读取/维护自己的任务、记忆条目、视频分段与版本树，跨用户访问返回 404，管理员/服务令牌保留跨用户能力；新增 `MEMORY_GATEWAY_SERVICE_TOKEN_ALLOWED_TENANTS` 服务令牌租户白名单（越界 403 `service_tenant_forbidden` 并写审计）。
  - `p1-pricing`：新增 `pricing.py` 将 175 个模型的价格结构（Uniform/Tiered、per-million tokens、per-second、per-call、范围价、legacy flat）归一化并接入 `estimate_cost`；新增 `compute_usage_cost` 按 Provider usage 的 input/output/cache token、时长或调用次数计算实际成本；`model_usage` 新增 `cost_amount`（SQLite schema + PostgreSQL 迁移 016），`QuotaService.record` 记录真实成本并新增 `ledger()` 按 task 过滤/汇总；新增管理员 `GET /api/v1/quota/ledger` 对账导出接口；验证 175 个目录模型归一覆盖，除本身为 0 价目模型外估算非 0。
- **部分完成（进行中）**：
  - `p0-callback`：本轮已补真实异步提交/回调唤醒闭环。TokenHub 异步绑定在 durable 托管生成时带 `defer_polling` 提交后返回 pending（只提交、不在请求/worker 内等待），`GenerationOrchestrator` 将续跑上下文保存到 `generation_pending`（SQLite schema + PostgreSQL 迁移 023）并返回 `polling`；Durable 引擎支持 `polling` 中间态、释放租约，回调验签后在**同一事务**中幂等写 receipt、认领 `generation_pending`、把任务队列从 `polling` 重新入队并 `wake` worker；worker 通过 Provider `query_task` 查询终态后继续质量门/记忆写入/generation_task 落库/水印/完成事件，同一上游提交只发生一次。重复回调、回调竞态、仍 pending 时再次入队、Provider 失败、事务回滚和丢失回调后的 `generation.polling.reconcile`（scheduler 每 30 秒）均有测试覆盖。仍需真实 TokenHub 回调地址配置与线上联调验收。
  - 紧急端到端阻塞修复：含 `/` 的 `route_key` 上游 relay 改为按注册表最长前缀解析并支持 `%2F`；PromptValidator 对请求 resolution 归一化后比较；orchestrator 不再把 harness `sync_rules.require_audio_track` 当成模型硬性 `requires_audio`（仅真实音频意图触发，`kling-video-v4` 真实注册表项/`tokenhub.video` harness 回归通过）。
  - 紧急端到端阻塞修复（第二轮）：① TokenHub `_find_key` 支持 list/tuple 递归，Kling `data[0].status`、`outputs[0].url` 可解析；真实已成功 task `1470912044-kling_video_v4-44ca39cf44fd48a6be8ce4eb6e9d585b` 只读轮询验证 `remote_status=succeeded` 返回 https 视频 URL。② HarnessEngine 启动时把 `configs/harness/harness.*.json` 中缺失的 modality profile 幂等写入 DB，select 对缺失 product 懒加载配置；现有 tokenhub.text/image/video/audio/3d/embedding 均已落库且选择不再 degraded fallback（profile 是 modality 通用配置，model_name 是代表值，实际路由模型仍由 route_key 决定）。③ FastGate 识别纯媒体 URL 输出，跳过文本长度/关键词/embedding/幻觉规则，真实图片 COS URL 不再因文本规则误判失败；非 URL 的无关文本仍按原规则判失败。新增 `tests/unit/test_rh_media_regressions.py` 与 Kling list 响应回归，全量 452 passed。
  - `p0-compliance`：病毒扫描启用时，mock/缺配置/ClamAV 不可用均改为拒绝（`allowed=false`）；上游文本流已接入 `StreamModerationService`，检测到拦截块立即停止输出；可见水印在文本结果上实际追加 `[AI生成]` 标记，对本地图片工件使用 Pillow 写入像素水印（96×96 测试样本哈希变化、尺寸保留）；远程图片 URL 已支持经 UrlGuard 校验 + 固定 IP 下载并写入本地 `watermarked/` 工件，`artifact_uri` 重写为本地水印副本，下载/校验失败返回 `applied=false` 与具体原因（新增远程图片水印测试）；视频工件现已用 PyAV 逐帧解码并烘焙可见水印后重编码为 MPEG-4（本地路径原地替换，远程视频经 UrlGuard+固定 IP 下载后输出 `watermarked/*.watermarked.mp4` 并重写 `artifact_uri`）；新增本地视频逐帧测试验证 3 帧 128×96 全部保留、文件哈希改变。任务完成。
  - `p0-tx-outbox`：已新增 `Database.transaction()` 线程本地事务上下文（SQLite 使用 `BEGIN IMMEDIATE`，PostgreSQL 使用单连接提交/回滚，支持嵌套复用）；新增 `outbox_message` 表（SQLite schema + PostgreSQL 迁移 015）和 `OutboxService`（幂等入队、租约 claim、ack、退避重试、失败终态、按 topic 分发）；异步生成提交已把 `task_run` 创建、`task_queue_job` 入队和 `task.created`/`task.queued` 事件 Outbox 写入包在同一事务中，入队失败会整笔回滚；新增 `OutboxWorker` 后台线程并在 app lifespan 启停，异步提交后立即 drain 一次，未成功事件由 worker 持续重试；单测覆盖 worker 后台投递、事件入队回滚与 Outbox 幂等/租约/ack。记忆写入已包入数据库事务（`MemoryService.write` 在支持 transaction 的 DB 上原子提交；外部 Qdrant 等非事务副作用仍待补偿）。已新增 `MemoryVectorReconciler.reconcile(tenant_id)`：按租户比对 active 记忆与向量索引，重建缺失向量、删除失效 staled 向量并重复执行幂等（新增 tests/unit/test_p0_memory_reconcile.py）。后续新增 `ArtifactObjectReconciler`：按租户扫描 artifact 对象引用，校验对象存在性并读取字节重算 sha256/size，报告缺失/元数据漂移；可选 `repair_metadata` 以实际字节重建 sha256/size 并记录 `storage.object_reconcile.metadata_repaired` 审计（不伪造/不自动删除缺失对象）；结果写 `storage.object_reconcile.completed` 审计和 metrics，接入每小时 scheduler job `storage.object_reconcile` 及管理员端点 `POST /api/v1/admin/storage/reconcile-artifacts`。新增 `tests/unit/test_p0_artifact_reconcile.py`。本轮已补：生成收尾把记忆写入（memory.write 可嵌套复用事务）与 `generation_task` 落库包在同一事务中，`_save_generation_task` 失败会回滚 `memory_write_event`/`memory_item`/向量索引（新增 `tests/integration/test_generation_result_transaction.py`）。仍待补：缺失对象的可恢复来源/人工修复队列、质量评测与其他关键多表写入接事务、外部对象/向量 Outbox 投影消费与补偿队列。
- **P1 进行中**：
  - `p1-quota`：新增 `quota_limit` 租户/项目额度覆盖表与 `quota_reservation` 预留表（SQLite schema + PostgreSQL 迁移 017）；`QuotaService` 新增 `limits_for` / `set_limits` / `reserve` / `settle` / `release`，check 将未过期 reserved 计入已用量；`reserve` 在事务内做额度检查并插入预留，成功调用后 `settle` 原子结算并写 `model_usage`，失败释放；orchestrator 在 Provider 调用前预留、成功后结算、全失败时释放（quota_fallback_to_mock 场景跳过预留保持既有回退行为）；新增管理员 `GET/POST /api/v1/quota/limits`。新增 `tests/unit/test_p1_quota_reservations.py` 覆盖超额阻断、结算入账、释放、租户/项目覆盖与过期预留。后续已补：多线程并发预留测试（6 并发仅 1 成功）、`max_cost_amount` 成本预算与全局 `MEMORY_GATEWAY_QUOTA_MAX_COST_AMOUNT`、额度变更 `quota.limits.updated` 审计。任务完成。
  - `p1-scheduler`：新增 `scheduled_job` 表（SQLite schema + PostgreSQL 迁移 018）与 `SchedulerService`/`SchedulerWorker`：支持间隔任务、单次任务、租约 claim、过期回收、成功重排、失败指数退避重试/最大尝试后禁用；`scheduler_enabled` 默认关闭，启动后随 app lifespan 运行；容器注册 `memory.vector_reconcile` 与 `memory.decay` 维护处理器；新增管理员 `GET/POST /api/v1/maintenance/jobs`、enable/disable 与管理 tick 接口。新增 `tests/unit/test_p1_scheduler.py` 覆盖间隔/单次、重试、租约回收、后台 worker、API 注册执行。后续已接入维护处理器：`compliance.retention`、`storage.tiering`、`events.webhooks.process_pending`、`events.outbox.dispatch`；`scheduler_enabled=true` 时自动注册默认排期（向量对账 1h、衰减 24h、留存 24h、冷热分层 24h、Webhook 待投递 30s、Outbox 10s）。后续已补：`events.dlq.replay` 处理器与默认排期（每 300s，按 open DLQ 重放并统计 replayed）；`SchedulerService.metrics_summary()`（total/enabled/due/leased/failed/retrying/by_job_type）并写入 `/metrics` 的 `scheduler` 字段；新增 metrics 摘要测试。默认单线程 worker 串行执行，多实例由数据库租约保证不重复；任务完成。
  - `p1-events`：新增可选 `MEMORY_GATEWAY_WEBHOOK_ASYNC_DELIVERY_ENABLED`（默认 false 保持同步兼容）；开启后 `WebhookService.deliver_event` 只写入 pending `event_delivery` 记录，不再在请求线程同步 HTTP/重试；新增 `process_pending_deliveries` 与 `WebhookDeliveryWorker` 后台线程，接入容器与 app lifespan；处理成功/失败后仍走既有 attempts/signature/DLQ 记录。新增 `tests/unit/test_p1_webhook_async.py` 验证异步发布仅入队、worker 投递更新成功状态，默认同步路径不回归。后续已补：`event_delivery` 新增 `lease_owner/lease_expires_at`（SQLite schema + PostgreSQL 迁移 019），`process_pending_deliveries` 通过 `_claim_pending_deliveries` 原子 claim（pending 或过期 dispatching），终态清租约，多 worker 不会并发重复发送，过期可回收；Webhook 与事件消费者重试改为指数退避+25% 随机抖动。后续已补：`MEMORY_GATEWAY_EVENT_BUS_ASYNC_DISPATCH_ENABLED`（默认 false）；开启后 `EventBusService.publish` 在请求线程只写 `event_store` 并将 `event.dispatch` 消息幂等入 Outbox，OutboxWorker 的 `event.dispatch` handler 再调用 `dispatch_event` 驱动普通消费者/Webhook；新增 `tests/unit/test_p1_event_async_dispatch.py`（异步消费者在 worker 执行、默认同步不回归）。事件/Webhook 的既有 `metrics_summary()` 已通过 `/metrics` 的 `events`/`webhooks` 暴露。任务完成。
  - `p1-admin`：新增管理员任务队列运营接口：`GET /api/v1/maintenance/task-queue`（状态计数/按状态筛选）、`POST /api/v1/maintenance/task-queue/{task_id}/requeue`（仅 failed/canceled 可重入队，事务重置 job attempts/lease 与 task_run 为 queued，并写 `task.queue.requeued` 审计）、`POST /api/v1/maintenance/task-queue/replay-failed`（批量重放）。新增 `tests/unit/test_p1_admin_queue.py` 覆盖查询、单条重入队、重复重入 409 与审计。后续已补：管理员租户与成员目录接口 `GET/POST /api/v1/admin/tenants`、`GET/PATCH /api/v1/admin/tenants/{id}`、`GET/POST /api/v1/admin/tenants/{id}/members`、`PATCH /api/v1/admin/tenants/{id}/members/{user_id}`；`/api/v1/admin` 纳入 admin OIDC 配置门禁（service token 403），所有创建/更新写 `admin.tenant.*`/`admin.member.*` 审计；新增 `tests/unit/test_p1_admin_tenants.py`。旧 `api_key` 表已由迁移 013 明确退役，不重启该机制。Provider 凭据已补：迁移 020 新增 `provider_credential` 仅保存 `env:`/`vault:` KMS 引用（不存原始密钥）；`GET/PUT/DELETE /api/v1/admin/provider-credentials[/{env_name}]` 校验引用可解析、版本递增并以 `admin.provider_credential.*` 审计，响应只返回 env_name/provider/source/version 等不含引用路径或值；`ProviderCredentialResolver` 在每次调用时经 KMS 解析，注入 Registry/TokenHub adapter 与上游 relay，切换 env 引用后同一 adapter 立即返回新值无需重启，删除后回退原环境变量。新增 `tests/unit/test_p1_admin_provider_credentials.py`。注意：Vault 路径需生产安装 hvac 并配置有效 Vault；本次仅本地 env 引用做了实测，未连接真实 Vault。任务完成。
  - `p1-lifecycle`：`StorageTieringService` 已注入 `ObjectStore`。未配置 `storage_archive_prefix` 时真实归档写入对象存储 `archive/{tenant}/{table}/{source_id}.json`，DB `storage_archive.archived_json` 只留 `{}`；热表对大字段做可逆压缩（task_run input/output/scope、generation_task 提示/结果/质量、audit_log detail、event_store payload、artifact metadata），归档对象仍保存完整行；恢复时从对象存储读取归档并回填压缩字段，再标记 hot/restored。新增 `tests/unit/test_p1_lifecycle_archive.py` 验证热行压缩、对象归档可读、恢复内容一致；既有 tiering/restore 测试保持通过。后续已补：`ObjectStore` 新增 `delete()`（Local/S3/Fallback）；`ComplianceDeletionService` 硬删除会先删除关联 artifact 对象字节与 task 的归档对象/归档行（`artifact_objects_deleted`、`archived_objects_deleted`），`purge_restored_archive` 同步删除对象存储中的归档对象；新增 `tests/unit/test_p1_lifecycle_deletion.py` 验证对象与归档被删。后续已补：删除请求结果包含 `proof`（request_id/mode/selectors/object_failures/completed_at），逐对象删除失败写入 `object_delete_failures` 并将请求标为 `partial_failed`；新增 `POST /api/v1/compliance/deletion-requests/{id}/retry` 重试遗留对象，成功后置 `completed` 并写 `compliance.deletion.retried` 审计；新增失败注入+重试测试。任务完成。
  - `p1-quality-kg`（进行中）：知识图谱已明确为仅本地 SQL 后端，移除了 `knowledge_graph_backend` 和无效 `neo4j_*` 配置项及 placeholder 分支，健康状态不再伪称 graphiti/neo4j；相关单测/集成测试已改为验证本地真实 CRUD 与健康状态。Graphiti 保留仅用于可选 memory timeline，不属于 KG 后端承诺。真实多模态判官已补：新增 `app/infrastructure/quality/media_inputs.py`，从 provider `artifact_uri` 安全读取对象存储内本地图片/视频并生成受限数量的 JPEG 帧（单图 10MB/视频 100MB 上限、视频最多 4 帧、只允许本地对象目录/HTTPS 图片，远端视频明确 unavailable）；`_OpenAICompatibleJudge` 与 `ApiSemanticJudge` 的 VLM/cross_modal 模式支持 OpenAI `image_url` content blocks，`DeepJudge`/`QualityGate` 按能力转发 media 并在报告中记录输入诊断；新增 `tests/unit/test_p1_multimodal_vlm_judge.py` 覆盖本地图片/视频帧、拒绝越界路径/远端视频、真实 OpenAI-compatible 载荷与 QualityGate 全链路。原有校准、人工复核测试全量通过。未用真实外部 VLM 凭据做联网调用（本环境无配置），仅以 OpenAI 兼容客户端桩验证。任务完成。
  - `p1-scale-obs`（开始推进）：新增可选外部告警通知 `AlertNotificationService`，从 metrics 快照读取 active alerts；默认关闭，启用后经 UrlGuard 校验目标并 pinned IP 发送签名 webhook，支持 active 冷却、失败指数退避、恢复通知，状态存 `alert_notification`（迁移 021）可跨实例去重，写审计与 `alert.notification.*` metrics；接入 30 秒 scheduler job `alerts.notify` 和管理员手工触发端点 `POST /api/v1/admin/alerts/dispatch`，新增 `tests/unit/test_p1_alert_notifications.py`。已补 W3C trace 传播：新增 dependency-free `app/core/observability/tracing.py`（严格解析 `traceparent`/`tracestate`，每个 HTTP 请求生成 server span 并通过响应 `traceparent` 与 `X-Trace-Id` 返回）；Provider registry/TokenHub（invoke 与 poll）/UpstreamRelay/Doubao/Seedance 以及质量 VLM/semantic judge 的 outbound 请求携带同 trace-id 的新 child span；durable generation worker 按持久化 trace_id 派生并绑定 W3C 上下文，执行后清理；relay 不再透传客户端旧 traceparent，而改写为下游 child。新增 `tests/unit/test_p1_trace_context.py` 与 relay 集成断言，全量 433 passed。新增可选共享熔断状态：`CircuitBreaker` 支持 `state_db`，容器在 `MEMORY_GATEWAY_CIRCUIT_BREAKER_SHARED_STATE=true` 时以数据库 `circuit_breaker_state`（迁移 022）持久化 closed/open/half_open、失败/成功计数、opened_at、冷却与最近失败原因；allow/record/state/snapshot/reset 均跨实例可见，shared 模式使用 wall-clock epoch。新增 `tests/unit/test_p1_shared_circuit_breaker.py`，全量 435 passed。仍是轻量自研 trace context（未接 OTel exporter/完整 span 后端），限速已 Redis 共享、OIDC state 已 DB 共享；每进程 metrics 跨副本聚合仍待处理。
  - `p1-media-base`（开始推进）：`KeyframeInput` 新增 `video_uri`，pipeline 传入预处理视频 URI；`HeuristicKeyframeExtractor` 由原先复用 mock JSON 改为真实 PyAV 逐帧解码、按 shot 中点选取最近帧、Pillow 编码 JPEG 并写对象存储，输出 `content_type=image/jpeg`、`metadata.kind=extracted_frame`、timestamp/frame_index/width/height；支持 `local://` 受管对象路径，文件缺失/解码失败明确 degraded 到 mock 并带原因。新增 `tests/unit/test_p1_real_keyframes.py`（5 帧小视频输出真实 JPEG 64×48，缺失文件显式降级），全量 437 passed。OCR 也已真实化：新增 `OpenAICompatibleOCRAdapter`（`MEMORY_GATEWAY_OCR_BACKEND=openai_compatible` + `MEMORY_GATEWAY_OCR_BASE_URL`/`OCR_API_KEY`/`MEMORY_GATEWAY_OCR_MODEL`），读取关键帧真实 JPEG 经 media_inputs 数据 URI，OpenAI 兼容 VLM chat 请求要求只返回 text/blocks/confidence JSON；解析 markdown JSON 围栏、限制置信度、原样返回识别 blocks；超时/HTTP错误/响应非法/缺凭据/缺图像明确 degraded 回退并带原因，支持同步/队列引擎（不强制 queue），带 traceparent。新增 `tests/unit/test_p1_real_ocr_adapter.py`（真实 PNG 编码、请求载荷、返回解析、503/缺配置显式降级、factory选择），全量 439 passed。ASR 已真实化：新增 `OpenAICompatibleASRAdapter`（`MEMORY_GATEWAY_ASR_BACKEND=openai_compatible`，配置 `MEMORY_GATEWAY_ASR_BASE_URL`/`ASR_API_KEY`/`MEMORY_GATEWAY_ASR_MODEL`/`TIMEOUT_MS`），把受管对象中的真实音/视频（上限 25MB，支持 `local://`）以 multipart `file` + model 上传到 OpenAI-compatible `/audio/transcriptions`，解析 text/transcript、language、confidence 或由 segments 的 avg_logprob 计算置信度；空转写是有效真实结果，HTTP 错误/超时/响应非法/缺凭据/缺文件明确降级原因并回退 mock；不强制 queue，带 traceparent。pipeline 的 ASR audio_uri 修正为 preprocess.uri（真实视频），不再误传关键帧图片。新增 `tests/unit/test_p1_real_asr_adapter.py`，全量 441 passed。场景检测也已真实化：新增本地 `PyAvSceneScanner`（`MEMORY_GATEWAY_SCENE_BACKEND=pyav`），PyAV 逐帧转 32×32 灰度并计算平均像素差，阈值 `MEMORY_GATEWAY_SCENE_CUT_THRESHOLD` 默认 0.25、最短场景 200ms，输出真实切分边界与每场两段 shots；支持受管 `local://`，无切点生成单场景，缺失/无视频流/解码失败明确 degraded 回退并带原因；不强制 queue。新增 `tests/unit/test_p1_real_scene_scanner.py`（真实 12 帧 5fps 明暗突变检测到 2 场景、恒定视频单场景、缺文件显式降级、factory选择），全量 443 passed。`p1-media-base` 的 OCR/ASR/关键帧/场景真实适配均已实现并通过高保真回归：关键帧/场景在真实合成视频上输出非 Mock 帧/边界，OCR/ASR 真实协议路径用真实媒体字节与 HTTP 客户端桩验证（外部真实凭据验收受环境限制，未伪造为已联网验证）。任务完成。caption/summary/embedding 属于 `p1-media-ai`。
- **P1 媒体 AI 进行中**：`p1-media-ai` 新增 `OpenAICompatibleCaptionAdapter` 与 `OpenAICompatibleSummarizer`（`caption_backend`/`summary_backend=openai_compatible`），共用 `MEMORY_GATEWAY_MEDIA_AI_BASE_URL`、`MEDIA_AI_API_KEY`、caption/summary 模型与超时：caption 把真实关键帧 JPEG 作为 image_url 请求视觉模型并解析 grounded caption/confidence；summary 只用 description/caption/ASR/OCR 证据生成结构化 summary/entities/keywords/title/quality_score；错误/缺凭据/空结果显式 degraded 并带原因，支持同步执行与 traceparent。新增 `tests/unit/test_p1_real_caption_summary_adapters.py`，全量 446 passed。视频指纹已开始支持受管对象 URI：`ProvenaAuditFingerprinter` 可通过注入的 `object_store` 读取 `local://`/`s3://`/`minio://` 对象字节到隔离临时文件，完成真实 PyAV+PDQ 非 placeholder 指纹后清理临时文件；读取失败、未配置对象存储及 HTTP(S) 远程拉取均返回明确 degraded 原因（当前不绕过 UrlGuard 直接下载远端视频）。容器已注入 object_store。新增 `tests/unit/test_p1_object_fingerprint.py` 用真实合成视频验证对象 URI 的 PDQ 帧指纹、缺对象与远端拒绝原因，全量 447 passed。本轮已补真实 embedding：新增 `DoubaoEmbeddingClient`（OpenAI 兼容 `/embeddings`，校验维度）与 `RemoteEmbeddingVectorStore`，容器在 `embedding_backend=doubao` 且配置密钥/模型时包装向量存储；`upsert`/`search` 均使用同一真实向量空间（SQLite/JSON/pgvector/Qdrant 的 `vector`/`query_vector` 可选参数已贯通），记忆写入复用已算 embedding，媒体 `DoubaoEmbeddingAI` 不再丢弃真实向量。新增 `tests/unit/test_real_embedding_store.py`。仍待：安全远程视频拉取、指纹并发队列调度，以及真实外部模型/凭据联网验收。
- **P2 进行中**：
  - `p2-release`：新增 `scripts/check_schema_parity.py`，从 SQLite 自动建表与 PostgreSQL 迁移静态解析比较最终表/列/显式索引，发现并补齐 SQLite 缺失的 6 个索引（harness product/status、memory temporal、policy lookup、storage archive tenant、kg entity tenant、kg relation tenant），仅允许 `schema_migration` 台账与可选 pgvector `vector_index.embedding` 两处方言差异；新增 `tests/unit/test_schema_parity.py` 与 `.github/workflows/ci.yml`；新增 `docs/operations/release-runbook.md`（门禁、配置密钥、迁移、Web/worker、优雅停机、备份恢复、值班降级）。全量 420 passed。尚未在真实预发执行迁移/备份恢复演练，故任务保持进行中。
- **未开始 / 待继续**：剩余 P0、P1、P2 任务见下方清单与任务计划。
- 验证：本轮完成后完整 `python -m pytest -q -rs` 退出码 0，共 472 项收集、468 passed、4 skipped（skip 仍为真实 PostgreSQL DSN 未设置 3 项与 openai 已安装导致缺依赖路径不适用 1 项）；`scripts/check_schema_parity.py` 通过（SQLite 54 表 / PostgreSQL 55 表，索引各 45），`git diff --check` 通过。另新增 `tests/integration/test_right_hand_gateway_integration.py`，按 RightHand `HeartOrchestrationService` 的实际请求形状（service token、X-Tenant-Id、Idempotency-Key、route_key、parameters/options）验证未传 `async_mode` 时 Heart 仍同步执行完整生成编排并返回 `task_id`/`status`/`result` 供 RightHand 解析，重复请求可幂等重放。仍需真实 PostgreSQL/pgvector、TokenHub 回调、真实 embedding 凭据的预发/线上验收，以及真实预发迁移与备份恢复演练。

## P0 · 上线阻断项

先补真实请求闭环、生产 fail-closed、数据一致性、租户授权与安全合规。

| ID | 任务 | 交付/验收 | 依赖 |
| --- | --- | --- | --- |
| `p0-gen-async` | 异步生成契约与任务状态机 | 提交接口不再等待 Provider 完成，返回 task_id；状态迁移原子、可审计；取消/重试语义与兼容旧同步调用策略写入契约测试。 | — |
| `p0-gen-worker` | 生成任务 Durable Worker 与故障恢复 | worker 重启或租约过期后可恢复任务；重复执行不重复写记忆/输出；取消可传播；故障注入测试覆盖失联与超时。 | `p0-gen-async` |
| `p0-callback` | Provider 回调闭环与验签 fail-closed | 无签名/错签名/未配置 secret 一律拒绝；重复回调不产生重复副作用；回调丢失时轮询能收敛；有端到端契约与故障测试。 | `p0-gen-async`、`p0-gen-worker` |
| `p0-failclosed` | 生产关键后端 fail-closed 与就绪分层 | 生产 PG 不可用时不产生 SQLite 业务写入且 readiness=false；目标生产档位的 mock/同步引擎/本地对象存储不再仅告警。 | — |
| `p0-tx-outbox` | 事务边界、Outbox 与跨存储对账 | 写入中途故障无部分提交；Outbox 可重放；主库、向量索引与对象存储最终一致且有自动验证。 | — |
| `p0-tenant-authz` | 租户隔离、服务令牌范围与对象级授权 | 跨租户访问自动化测试全部被拒；服务令牌委托范围显式可审计；任务、记忆、视频、质量复核等关键资源有归属校验。 | — |
| `p0-oidc` | BrainID OIDC 会话补齐与多实例 state | 多 worker/多实例登录回调成功；state 重放或过期被拒；管理员与普通用户权限边界有集成测试。 | `p0-tenant-authz` |
| `p0-safe-fetch` | URL 获取与 SSRF 防护真实化 | DNS 指向回环/私网、302 跳转内网、IPv6 映射等 SSRF 测试均被拦截；日志不含敏感地址凭据。 | — |
| `p0-compliance` | 水印、流式审核与病毒扫描真实化 | 开启控制后实际媒体/流发生变化或可被阻断；缺配置时拒绝而非放行；相关合规契约测试通过。 | `p0-callback` |

## P1 · 能力闭环与规模化

补真实媒体/质量适配、统一调度、事件投递、计费配额、生命周期与多实例运行能力。

| ID | 任务 | 交付/验收 | 依赖 |
| --- | --- | --- | --- |
| `p1-media-base` | 媒体基础节点真实化：OCR / ASR / 关键帧 / 场景 | 目标节点在真实样本上输出非 Mock 结果；缺失依赖/模型时明确失败或可观测降级；端到端视频拆解覆盖。 | — |
| `p1-media-ai` | 多模态节点与视频指纹真实化 | 配置真实后端时不再输出占位内容；真实指纹非 placeholder；远程 URL/对象 URI 在测试样本上完成指纹与检索。 | `p1-media-base` |
| `p1-quality-kg` | 质量判官与知识图谱真实后端 | 真实判官接收多模态输入且输出可校准；质量门/人工复核链路可验证；图数据库后端有集成测试或无占位承诺。 | — |
| `p1-scheduler` | 通用调度器与维护作业 | 维护作业无需手工 API 即可按计划运行；多实例不重复执行；失败可重试并有积压/失败指标。 | `p0-tx-outbox` |
| `p1-events` | 事件与 Webhook 异步可靠投递 | 慢/失败 Webhook 不阻塞主请求；自动重试与 DLQ 生效；重复投递幂等；状态与指标可观测。 | `p0-tx-outbox`、`p1-scheduler` |
| `p1-pricing` | 价格模型归一与真实用量账本 | 所有在架模型成本估算非零占位且与价目样本一致；每个任务可追溯 provider/model/usage/cost；对账报表可按 task 复核。 | — |
| `p1-quota` | 配额原子预留与租户级预算 | 高并发下不超额；额度生效可审计；预算超限在调用前拒绝或按策略降级；有契约与集成测试。 | `p1-pricing` |
| `p1-lifecycle` | 真实冷热分层、留存清理与可证明删除 | 归档后热库占用下降且可完整恢复；删除对象和归档不留业务副本；删除请求有状态、证明和失败重试明细。 | `p1-scheduler`、`p0-compliance` |
| `p1-scale-obs` | 多实例状态、分布式追踪与主动告警 | 多副本下熔断/指标一致；一次请求可追完整链路；关键故障主动触发外部告警并被演练验证。 | `p0-failclosed`、`p0-oidc` |
| `p1-admin` | 管理与运营接口：租户 / 凭据 / 任务队列 | 管理操作有 RBAC 与审计；密钥轮换不需重启；队列积压可查询与安全重放；OpenAPI/契约测试更新。 | `p0-tenant-authz` |

## P2 · 验证与发布工程

把真实后端验证、双库兼容、故障演练与发布运维补成持续门禁。

| ID | 任务 | 交付/验收 | 依赖 |
| --- | --- | --- | --- |
| `p2-integration` | 真实后端集成测试与故障注入矩阵 | 关键 P0 路径都有真实后端或高保真故障测试；必须项不因缺凭据静默跳过；测试报告可作为发布门槛。 | — |
| `p2-release` | 双库 schema 校验、CI 与发布运维手册 | 双库差异检查进 CI；预发升级/回滚/备份恢复演练通过；生产发布清单与值班/降级处置路径可执行。 | `p2-integration` |

## 详细范围与验收

### P0 · 上线阻断项

#### `p0-gen-async` · 异步生成契约与任务状态机
- **处理内容**：定义可持久化的生成任务状态、合法迁移、异步提交与查询/取消/重试接口，并同步 RightHand 契约。
- **验收标准**：提交接口不再等待 Provider 完成，返回 task_id；状态迁移原子、可审计；取消/重试语义与兼容旧同步调用策略写入契约测试。
- **依赖**：无

#### `p0-gen-worker` · 生成任务 Durable Worker 与故障恢复
- **处理内容**：将生成编排拆为可重入步骤并注册为 Durable 处理器，接入租约、心跳、超时、重试与并发控制，处理幂等 in_progress 遗留。
- **验收标准**：worker 重启或租约过期后可恢复任务；重复执行不重复写记忆/输出；取消可传播；故障注入测试覆盖失联与超时。
- **依赖**：`p0-gen-async`

#### `p0-callback` · Provider 回调闭环与验签 fail-closed
- **处理内容**：强制回调 HMAC 验签；验签后幂等落库、CAS 更新任务并入队后续步骤，保留主动轮询兜底，覆盖重放、乱序与迟到事件。
- **验收标准**：无签名/错签名/未配置 secret 一律拒绝；重复回调不产生重复副作用；回调丢失时轮询能收敛；有端到端契约与故障测试。
- **依赖**：`p0-gen-async`、`p0-gen-worker`

#### `p0-failclosed` · 生产关键后端 fail-closed 与就绪分层
- **处理内容**：生产环境数据库/向量库/对象存储/Redis 不可用不得静默降级；拆分 baseline 与 production_ready 检查，并补启动探测、liveness/readiness。
- **验收标准**：生产 PG 不可用时不产生 SQLite 业务写入且 readiness=false；目标生产档位的 mock/同步引擎/本地对象存储不再仅告警。
- **依赖**：无

#### `p0-tx-outbox` · 事务边界、Outbox 与跨存储对账
- **处理内容**：为持久化端口增加事务/Unit of Work；关键多表写入原子化；引入 Outbox、幂等消费者、补偿与按租户对账/重建工具。
- **验收标准**：写入中途故障无部分提交；Outbox 可重放；主库、向量索引与对象存储最终一致且有自动验证。
- **依赖**：无

#### `p0-tenant-authz` · 租户隔离、服务令牌范围与对象级授权
- **处理内容**：区分服务令牌受托代理与终端用户身份；用户 token 绑定租户/角色且禁止请求参数随意覆盖；补 RBAC、资源归属校验和拒绝审计。
- **验收标准**：跨租户访问自动化测试全部被拒；服务令牌委托范围显式可审计；任务、记忆、视频、质量复核等关键资源有归属校验。
- **依赖**：无

#### `p0-oidc` · BrainID OIDC 会话补齐与多实例 state
- **处理内容**：将 OIDC state/nonce 外置 Redis/数据库并设 TTL；确认是否支持普通用户会话；按结论补非 admin 登录、用户映射、登出/过期与密钥轮换。
- **验收标准**：多 worker/多实例登录回调成功；state 重放或过期被拒；管理员与普通用户权限边界有集成测试。
- **依赖**：`p0-tenant-authz`

#### `p0-safe-fetch` · URL 获取与 SSRF 防护真实化
- **处理内容**：封装统一安全 HTTP 客户端：解析并校验全部 A/AAAA、连接固定到校验 IP、重定向逐跳校验、限制协议/端口/响应体；接入 Webhook 与视频 URL。
- **验收标准**：DNS 指向回环/私网、302 跳转内网、IPv6 映射等 SSRF 测试均被拦截；日志不含敏感地址凭据。
- **依赖**：无

#### `p0-compliance` · 水印、流式审核与病毒扫描真实化
- **处理内容**：可见水印落真实媒体；流式审核接入真实出流与 upstream relay；病毒扫描按合规等级强制真实后端并取消 mock 放行；记录规则守卫覆盖指标。
- **验收标准**：开启控制后实际媒体/流发生变化或可被阻断；缺配置时拒绝而非放行；相关合规契约测试通过。
- **依赖**：`p0-callback`

### P1 · 能力闭环与规模化

#### `p1-media-base` · 媒体基础节点真实化：OCR / ASR / 关键帧 / 场景
- **处理内容**：为 OCR、ASR、关键帧等选定真实后端并实现/联调，移除未配置必占位；明确本地文件与远程对象/URL 的输入适配。
- **验收标准**：目标节点在真实样本上输出非 Mock 结果；缺失依赖/模型时明确失败或可观测降级；端到端视频拆解覆盖。
- **依赖**：无

#### `p1-media-ai` · 多模态节点与视频指纹真实化
- **处理内容**：补 caption/summary/embedding 的选定后端，支持远程媒体素材；让 PyAV+PDQ 真实指纹覆盖远程拉取/对象存储和并发队列。
- **验收标准**：配置真实后端时不再输出占位内容；真实指纹非 placeholder；远程 URL/对象 URI 在测试样本上完成指纹与检索。
- **依赖**：`p1-media-base`

#### `p1-quality-kg` · 质量判官与知识图谱真实后端
- **处理内容**：实现真实 VLM 图像/视频帧判官与跨模态 judge；落地 Graphiti/Neo4j 至少一个后端，或删除占位配置项并明确只支持本地。
- **验收标准**：真实判官接收多模态输入且输出可校准；质量门/人工复核链路可验证；图数据库后端有集成测试或无占位承诺。
- **依赖**：无

#### `p1-scheduler` · 通用调度器与维护作业
- **处理内容**：新增可部署的 scheduler/worker，支持定时与延时任务、租约、错过补偿、并发限制和指标；先接入留存、冷热分层、清理、重放等维护作业。
- **验收标准**：维护作业无需手工 API 即可按计划运行；多实例不重复执行；失败可重试并有积压/失败指标。
- **依赖**：`p0-tx-outbox`

#### `p1-events` · 事件与 Webhook 异步可靠投递
- **处理内容**：事件发布与 Webhook 投递解耦为 Outbox/队列驱动，指数退避+抖动，明确 pending/dispatching/failed 状态，禁止吞异常后误标 dispatched。
- **验收标准**：慢/失败 Webhook 不阻塞主请求；自动重试与 DLQ 生效；重复投递幂等；状态与指标可观测。
- **依赖**：`p0-tx-outbox`、`p1-scheduler`

#### `p1-pricing` · 价格模型归一与真实用量账本
- **处理内容**：把 TokenHub charging[] 归一为可计算价目（阶梯、条件、缓存、币种）；路由估算与 usage 账本使用真实 Provider 用量与价格，附对账导出。
- **验收标准**：所有在架模型成本估算非零占位且与价目样本一致；每个任务可追溯 provider/model/usage/cost；对账报表可按 task 复核。
- **依赖**：无

#### `p1-quota` · 配额原子预留与租户级预算
- **处理内容**：配额检查改为原子预留/结算，防并发超额；支持按租户/项目配置额度与预算告警，区分调用/时长/token/成本维度。
- **验收标准**：高并发下不超额；额度生效可审计；预算超限在调用前拒绝或按策略降级；有契约与集成测试。
- **依赖**：`p1-pricing`

#### `p1-lifecycle` · 真实冷热分层、留存清理与可证明删除
- **处理内容**：分层迁移从 DB 到对象/归档存储并校验恢复；删除作业覆盖主库、向量、对象字节、缓存、归档与审计最小集，产出可追踪结果。
- **验收标准**：归档后热库占用下降且可完整恢复；删除对象和归档不留业务副本；删除请求有状态、证明和失败重试明细。
- **依赖**：`p1-scheduler`、`p0-compliance`

#### `p1-scale-obs` · 多实例状态、分布式追踪与主动告警
- **处理内容**：熔断/限流/指标/OIDC state 改共享；接入 Prometheus 多进程或 OTel，trace 贯穿 API→worker→Provider；告警推送到外部通道并对接 SLO。
- **验收标准**：多副本下熔断/指标一致；一次请求可追完整链路；关键故障主动触发外部告警并被演练验证。
- **依赖**：`p0-failclosed`、`p0-oidc`

#### `p1-admin` · 管理与运营接口：租户 / 凭据 / 任务队列
- **处理内容**：按平台定位补租户/成员/API Key/Provider 凭据管理（KMS 封装、只写不回显）及任务队列查询/重放/批量运维接口。
- **验收标准**：管理操作有 RBAC 与审计；密钥轮换不需重启；队列积压可查询与安全重放；OpenAPI/契约测试更新。
- **依赖**：`p0-tenant-authz`

### P2 · 验证与发布工程

#### `p2-integration` · 真实后端集成测试与故障注入矩阵
- **处理内容**：在 CI/预发接入真实 PostgreSQL+pgvector、Qdrant、Redis、S3/MinIO、TokenHub 协议桩；覆盖断连、租约过期、回调乱序/重放、回滚与恢复。
- **验收标准**：关键 P0 路径都有真实后端或高保真故障测试；必须项不因缺凭据静默跳过；测试报告可作为发布门槛。
- **依赖**：无

#### `p2-release` · 双库 schema 校验、CI 与发布运维手册
- **处理内容**：自动校验 SQLite 自动建表与 13+ PostgreSQL 迁移的表/列/索引一致性；补容器/worker/迁移/备份恢复/密钥注入/优雅停机与排障手册。
- **验收标准**：双库差异检查进 CI；预发升级/回滚/备份恢复演练通过；生产发布清单与值班/降级处置路径可执行。
- **依赖**：`p2-integration`

## 建议里程碑

| 里程碑 | 包含任务 | 退出条件 |
| --- | --- | --- |
| M1 生成异步闭环 | `p0-gen-async`、`p0-gen-worker`、`p0-callback` | 生成可异步提交、可恢复、可取消；回调验签与幂等闭环；故障注入通过 |
| M2 生产安全基线 | `p0-failclosed`、`p0-tx-outbox`、`p0-tenant-authz`、`p0-oidc`、`p0-safe-fetch`、`p0-compliance` | 关键后端 fail-closed；事务/Outbox 收敛；租户隔离与合规控制真实可验证 |
| M3 真实媒体与运营 | `p1-media-base`、`p1-media-ai`、`p1-quality-kg`、`p1-scheduler`、`p1-events`、`p1-scale-obs` | 真实媒体/质量结果、自动维护作业、异步事件投递、多实例观测可用 |
| M4 商业化与治理 | `p1-pricing`、`p1-quota`、`p1-lifecycle`、`p1-admin`、`p2-integration`、`p2-release` | 真实计费配额、可证明删除、管理面与发布门禁完成 |