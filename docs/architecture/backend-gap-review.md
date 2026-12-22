# Heart 后端缺口评估与处理建议

> 代码快照：`main` @ `1220ded`（2026-12-21）。基于源码静态核对，不包含运行态压测结论。

## 结论

Heart 的分层、端口和治理模块已经铺得比较完整，下一阶段的主要问题不是“目录里没有这个模块”，而是：

1. **部分能力只有领域模型/接口/规则模拟，真实执行闭环还没接上**；
2. **生产可靠性和一致性还依赖单进程、单库与人工触发**；
3. **不少安全/合规控制是规则、sidecar 或 fail-open 占位，不能直接当成生产保证**。

建议按下面的优先级推进，先补“会阻止上线”的闭环，再补真实适配器和管理面。

| 优先级 | 缺口 | 主要影响 |
| --- | --- | --- |
| P0 | 生成请求仍同步执行，异步 Provider 回调只收执不回写任务 | 长耗时请求占用连接/线程；超时、重启后无法续跑；客户端重试可能重复计费 |
| P0 | 生产关键后端可能静默降级到本地，跨表/跨存储写入无事务与 Outbox | 数据分裂、部分写入、向量/对象与主库不一致 |
| P0 | 多租户授权边界与 BrainID OIDC 登录闭环不完整 | 租户越权风险；多进程下 OIDC 登录失败；普通用户无法用 OIDC 会话 |
| P0 | URL Guard、回调验签、内容合规等控制存在占位或 fail-open 路径 | SSRF、未验签回调、合规标识不真实等风险 |
| P1 | 媒体/质量/知识图谱真实适配器大量为占位或未配置 | 生产仍会产出 mock 内容，质量门判断失真 |
| P1 | 没有调度器，事件/Webhook 同步投递并阻塞重试 | 重试依赖人工、慢投递拖慢主请求、留存/衰减等任务不会自动跑 |
| P1 | 成本、账单、配额仍是占位估算，价格 schema 与路由估算不匹配 | 无法做真实预算/计费/成本路由 |
| P1 | 冷热分层、删除和留存未真正处理对象存储字节与归档 | 合规删除不彻底，冷存储没有真正降本 |
| P1 | 熔断、指标、OIDC state 等为进程内状态，可观测偏被动 | 多副本状态不一致，指标不完整，告警只能被拉取 |
| P2 | 租户/用户/API Key/Provider 配置管理面不足，真实后端集成验证不足 | 运营和故障演练难以闭环 |

## P0：上线前必须先处理

### P0-1 生成任务异步化与 Provider 回调闭环

**现状**

- `POST /api/v1/generation/tasks` 在请求内直接调用 `GenerationOrchestrator.run_generation()`；长时间生成由 TokenHub 适配器在 `invoke()` 内同步轮询，默认轮询上限是 30 分钟（`app/capabilities/generation/orchestration/orchestrator.py:560`、`app/api/v1/generation.py:88`、`app/infrastructure/providers/tokenhub_adapter.py:386`、`app/core/config/settings.py:77`）。
- 持久任务引擎目前只注册了 `video_decompose` 处理器（`app/core/container.py:707`）；`TaskEngine` 的 durable 队列可以跑视频拆解，但不承载生成任务。
- 供应商回调 `ProviderCallbackService.handle()` 只校验签名、把事件写入 `provider_callback_receipt` 并返回 `accepted`/重复结果，并不更新 `generation_task` 状态、也不恢复轮询或触发后续处理（`app/capabilities/generation/orchestration/provider_callbacks.py:95`）。
- `TaskLifecycleService` 只支持 `pending/queued/running/polling` 状态的任务取消，同步生成请求没有取消语义（`app/capabilities/generation/orchestration/task_lifecycle_service.py:27`）。

**风险**

- 视频/多模态生成的长耗时调用会占住 FastAPI 线程池与客户端连接；并发上来后容易排队、超时或重试风暴。
- 进程崩溃、客户端断开或 Gateway 重启后，没有持久化任务状态机和恢复路径。
- 客户端带上不同 `Idempotency-Key` 重试会重复调用上游；`IdempotencyService` 只缓存成功结果，崩溃留下的 `in_progress` 记录还会阻塞同一 key 直到 TTL 过期（`.../idempotency.py:136`、`:192`）。

**建议处理**

1. 新增统一的持久化生成任务状态机：`submitted → queued → running/polling → succeeded/failed/canceled`，把编排器拆成可重入的步骤，而不是一个全程阻塞的函数。
2. 生成接口改为提交后返回 `202 + task_id`（或保留同步模式作为显式选项），新增查询、等待/长轮询、取消、重试语义；把 `generation` 注册为 Durable 任务处理器，并使用数据库租约、心跳和超时回收。
3. 将 Provider 回调作为状态机的驱动事件之一：验签成功 → 幂等落库 → CAS 更新任务 → 入队后续步骤/唤醒等待者；保留主动轮询作为回调丢失时的兜底。
4. 定义回调重放、乱序、迟到事件、Provider 侧取消、租约丢失等状态转换；处理器必须可重入、可重复执行。
5. 对 `IdempotencyService` 增加 in_progress 租约过期接管、执行中查询语义以及跨进程一致性测试。

**验收标准**

- 提交接口的 P99 时延与 Provider 生成耗时脱钩；服务重启后 queued/running 任务可以继续或明确失败，不丢单。
- 回调重复投递不会重复写记忆/输出；取消后任务进入终态且上游请求尽量终止；以上均有故障注入测试。

### P0-2 关键后端 fail-closed、事务边界与 Outbox

**现状**

- 生产 preflight 是**静态配置检查**，只验证 URL 前缀、开关和凭据是否存在，不检查 PostgreSQL/Redis/对象存储真实连通性（`app/core/config/preflight.py:47`、`scripts/production_preflight.py:17`）。
- `build_database()` 在 PostgreSQL 连接或初始化失败时捕获所有异常，打印降级状态后返回本地 SQLite（`app/infrastructure/persistence/factory.py:22-42`）。也就是说，生产 DSN 配了但数据库暂时不可用时，进程可能带着本地 SQLite 启动，而不是启动失败。
- preflight 对 mock provider、mock media、rule quality、非 durable 任务引擎、本地对象存储、未配置 Redis 只记 warning；这些配置仍可通过 preflight（`app/core/config/preflight.py:112-129`）。
- `DatabasePort` 只暴露 `execute/executemany/fetchone/fetchall/table_names`，没有事务/Unit of Work 契约（`app/domain/ports/persistence.py:6`）；`Database.connection()` 只在持久化实现和 schema 初始化内部使用。业务服务通常连续调用多次 `db.execute()`，例如任务落库、质量结果、记忆写入、任务完成更新之间没有同一事务。
- SQL 之外还有向量索引、对象存储、外部 broker 与 Provider；当前没有 transactional outbox、补偿任务或一致性对账。

**风险**

- 生产库故障时静默写入本地 SQLite → 多实例数据分裂、重启后数据“消失”、审计链断裂。
- 生成/视频拆解任一步失败后，可能留下半成品：任务状态、质量记录、记忆条目、向量、对象文件互相不一致。

**建议处理**

1. 给 `Settings` 增加按环境的 fail-fast 策略：production 下数据库/必需对象存储/向量库连接失败必须直接退出或让 readiness 失败；降级只允许在 local/dev 或明确允许的组件上发生。启动探测和持续 readiness 检查分开。
2. 把 preflight 分成 `baseline`（现有阻断项）和 `production_ready`（根据部署目标强制真实 Provider/质量/durable/共享对象存储/Redis 等），避免只靠 warning。
3. 为 `DatabasePort` 增加 Unit of Work/事务上下文；把“任务+质量+记忆状态+幂等记录”等关键多表写入变成一个事务。
4. 引入 transactional outbox（或等价的事件表 + 可靠投递 worker）；向量、对象存储等外部副作用走幂等消费者/补偿任务，并提供按 tenant 的对账和重建索引工具。
5. 故障注入：启动时断开 PG、写入中途断开连接、向量库超时，验证没有静默降级和可见的部分写入。

**验收标准**

- `profile=production` 下 PG 不可用时不产生任何本地 SQLite 业务写入，服务不可就绪并有明确告警。
- 任一关键步骤失败后事务回滚、Outbox 可重放，最终主库/向量/对象状态收敛；有对应自动化验证。

### P0-3 多租户授权、OIDC 会话与管理面边界

**现状**

- `SecurityContextMiddleware` 在认证后，会用请求头、查询参数或 body 中的 `tenant_id/user_id/project_id/canvas_id` 覆盖 token 中的身份（`app/api/security_middleware.py:135-184`），没有校验调用者是否属于该租户。服务令牌场景可能是刻意代理，但普通 OIDC 用户不能这样放开。
- RBAC 目前实质只有“管理员可访问配置面/其余通过认证即可”两档，没有租户成员关系、作用域（scope）或对象级授权模型；`IngressGateway` 还会按请求中的 tenant/user 自动 upsert 主体（`app/capabilities/generation/orchestration/ingress.py:19-45`）。
- BrainID OIDC 登录回调要求 `usertype=admin`，且 `verify_session()` 也只接受 admin；也就是说目前 OIDC 会话只能作为管理员后台登录，普通用户会话链路并不存在（`app/core/brainid_oidc.py:188-195`、`:247`）。
- OIDC `state` 存在 `BrainIdOidcService._states` 进程内字典（`app/core/brainid_oidc.py:43`、`:88-105`）；多 worker、多实例或滚动发布时，回调落到另一个进程会登录失败。
- 代码里有 `tenant/user` 表和自动 upsert，但没有租户、用户、API Key 的管理路由；`/api/v1/api-keys` 只出现在中间件的注入前缀中（`app/api/security_middleware.py:24`），旧的 API Key 表在迁移 013 中已移除。

**建议处理**

1. 明确两种身份语义：服务令牌只用于 RightHand 可信代理，保留显式受托的 tenant/user 作用域；终端用户 OIDC 会话必须绑定 token 的 tenant 和角色，禁止用请求体/头随意切换租户。
2. 补 RBAC/策略层：租户成员、角色/scope、资源归属校验（任务、记忆、视频、质量复核、版本树等），统一记录拒绝审计。
3. 如果产品需要普通用户登录，补非 admin 的 OIDC 会话签发、用户映射、刷新/过期、登出撤销（或接受短会话）与前端跳转；如只需要管理员后台，则在接口文档中明确当前边界。
4. OIDC state/一次性 nonce 改存 Redis 或数据库并设 TTL；如果多实例共享 session，确认同一 `admin_session_secret` 轮换策略。
5. 按产品需要补租户/用户/API Key 生命周期与配额策略管理；否则明确由外部 IAM/运营系统负责，避免表存在但接口缺失。

**验收标准**

- 普通用户 token 携带其他 tenant 的头/参数会被拒绝；服务令牌的受托范围有显式白名单和审计。
- 两个 worker 之间 OIDC 登录回调可正常完成；管理员与普通用户路由权限有契约测试。

### P0-4 安全/合规控制从占位变为真实控制

**现状与具体落点**

- **Provider 回调验签 fail-open**：未配置 `callback_signing_secret` 时 `_verify_signature()` 返回 `False`，但 `handle()` 仍将其作为 `accepted` 回调入库；路由又绕过中间件鉴权（`app/capabilities/generation/orchestration/provider_callbacks.py:47-68`、`:95-188`、`app/api/security_middleware.py:80-83`）。目前只落 receipt 影响有限，一旦接入状态机就会成为高权限入口。
- **URL Guard 是 SSRF 占位**：只检查字面 host/IP，不做 DNS 解析、私网重绑定防护，也不对真实重定向链逐跳调用 `validate_redirects`；域名解析到 `127.0.0.1`/云元数据地址可通过（`app/capabilities/governance/compliance/url_guard.py:67-80`）。Webhook 订阅创建时会调用它（`.../webhooks.py` 约 50 行），视频 URL 也使用它。
- **流式审核未接入真实出流**：`StreamModerationService` 目前只由合规管理接口调用（`app/api/v1/compliance.py:105` 附近），没有挂到 `/api/v1/upstream` 的流式透传，也没有接生成流；规则本身也基于关键词/PII 正则。
- **可见水印是 sidecar 占位**：`visible/both` 模式只写入 `sidecar_metadata_placeholder`，没有改动实际媒体文件或输出画面（`app/capabilities/governance/compliance/watermark.py:87-92`）。
- **病毒扫描默认关闭或 mock**：mock 后端对非 EICAR 文件返回 `unscanned + degraded` 且 `allowed=True`；ClamAV 缺配置/连接失败同样放行（`app/capabilities/governance/compliance/virus_scan.py:85-121`）。
- 提示注入/记忆投毒守卫是规则与启发式，不是模型防线；作为第一层可以保留，但需要标注覆盖范围与误报/漏报评估。

**建议处理**

1. Provider 回调：未配置 secret 或签名缺失/不匹配时一律拒绝（fail-closed）；事件去重与状态更新放在同一事务或幂等消费流程中。
2. URL 获取统一走安全 HTTP 客户端：DNS 解析后校验全部 A/AAAA，连接使用已校验 IP（防重绑定），重定向逐跳校验，限制协议/端口/内网段和响应体大小；用于 Webhook 与视频 URL。
3. 可见水印接入实际媒体处理/输出链；流式审核做成真正的流式过滤器（首块/重叠窗口、阻断策略、可终止连接），并覆盖 upstream relay 场景。
4. 根据合规等级把病毒扫描设为开启且真实后端，缺配置时拒绝上传/处理；mock 仅用于本地测试。
5. 对规则守卫报道真实指标；如果要强安全声明，引入模型/第三方内容安全并保留规则作为纵深防御。

**验收标准**

- 无签名/错误签名回调返回 401；无法配置 secret 时服务不接收回调（或生产 preflight 直接阻断）。
- 针对 DNS 指向回环、302 重定向到内网、IPv6 映射地址等 SSRF 测试全部被拦截；mock 扫描不能在生产作为 clean 通过。

## P1：真实能力补齐与运营闭环

### P1-1 媒体、质量与知识图谱的真实适配器

**现状**

- 媒体节点的可选项看起来很多，但相当一部分 `_run_real()` 直接抛 `*_adapter_placeholder` / `*_model_not_configured`，然后被 `_FallbackAdapter` 悄悄降级到 Mock（`app/infrastructure/media/adapters.py:223-350`、`app/infrastructure/media/backends.py`）。典型占位包括 TransNetV2、HunyuanOCR、Qwen3-ASR、QwenVL/WeMM caption、Qwen3VL/CLIP embedding；PaddleOCR、FasterWhisper 也只是检查依赖后抛 `model_not_configured`，没有真正调用模型。
- 关键帧的 `heuristic` 选项实际复用 mock 节点；真正有实现的主要是 PyAV 元数据读取、PySceneDetect 场景切分，以及通过 `Doubao*AI` 接入的 caption/summary/embedding（`app/core/media_factory.py:38-96`、`app/infrastructure/media/doubao_ai.py`）。
- 真实视频指纹（PyAV + PDQ）只处理本地文件，且要求 `queue/durable` 任务引擎；远程 URL/对象存储 URI 或同步模式会退化到确定性 Mock（`app/infrastructure/media/fingerprint.py:95-110`、`:220-225`）。
- ~~知识图谱的 `graphiti`、`neo4j` 后端无论依赖是否安装都会标记 `*_adapter_placeholder` 并降级到本地 SQL 表~~ → 已移除 `knowledge_graph_backend` 与 `neo4j_*` 占位配置和分支，健康状态明确为 local-only，不再宣称图数据库后端；真实 VLM/跨模态判官现已接收本地图片/视频帧并发送 OpenAI `image_url` content blocks（HTTPS 图片透传、远端视频不下载并明确 unavailable）；校准与人工复核链路保持通过。
- 质量判官默认 `MockTextJudge/MockVLMJudge`；`cross_modal_judge` 默认始终是 Mock，只有显式启用 semantic judge 运行时才可能替换（`app/core/quality_factory.py:110-122`）。OpenAI-compatible judge 的 VLM 适配仅发送文本 prompt/content，没有直接把图片/视频帧作为多模态输入（`app/infrastructure/quality/judge_adapters.py:69-93`）。

**建议**：先定义“生产可交付适配器清单”，逐项选定要落地的真实后端并实现/联调；未实现的配置项在 production 配置校验阶段直接报错或在前端隐藏，不要只看 `degraded` 标记。视频节点建议先做 OCR/ASR/关键帧/视觉描述的最小闭环，再做 embedding 与跨模态 judge。

### P1-2 后台任务调度与事件/Webhook 可靠投递

**现状**

- 没有通用调度器：`app/core/worker.py` 只启动任务引擎的 `run_forever()`；当前 durable handler 只有 `video_decompose`。记忆中台衰减是召回时惰性触发（`memory/service.py:475-479`），保留期清理、冷热分层、离线评测、幂等过期清理、开放 DLQ 重放等主要靠 API 手工触发（`app/api/v1/compliance.py:54`、`app/api/v1/storage.py:14`、`app/api/v1/events.py`）。
- 事件发布在请求线程内自动派发订阅与 Webhook（`app/capabilities/governance/events/bus.py:219-228`）；Webhook 投递对每个订阅串行执行，失败时用同步 `sleep` 做线性退避，最多重试 `webhook_max_retries` 次，耗尽才进 DLQ（`.../events/webhooks.py:323-370`、`:471-512`）。请求路径会被慢订阅方拖慢。
- `publish()` 整个执行包在宽泛的 `try/except` 中并吞掉异常（`bus.py:174-236`）；`dispatch_event()` 对单个消费者/Webhook 的异常也吞掉，然后直接把事件置为 dispatched（`:390-409`）。重试依赖手工 `POST .../retry` 或 `flush`。

**建议**：增加独立 scheduler/worker 进程或复用通用 durable 队列，支持 cron/延时任务、租约、错过执行补偿、并发限制与指标；将事件分发改为 outbox/队列驱动，Webhook 用指数退避+抖动，失败可自动重试；把事件状态细分为 pending/dispatching/failed 等，禁止吞异常后误标 dispatched。第一批定时任务：留存清理、冷热分层、Webhook/DLQ 重试、幂等与事件表清理、离线评测/校准、索引重建。

### P1-3 成本、账单与配额

**现状**

- 代码明确把成本字段标为占位：`cost_placeholder`、`total_cost_placeholder`、`worker_cost_placeholder` 一律为 0，货币为 `placeholder`（`app/capabilities/generation/orchestration/orchestrator.py:1871-1884`）。
- 路由的 `estimate_cost()` 只识别 `price.per_second`、`price.per_1k_tokens`、`price.per_1000_tokens`；当前 175 个 TokenHub 模型全部使用 `price.charging[]` 结构，没有任何一个存在这些扁平字段（`app/capabilities/generation/routing/router.py:117-130`，对比 `configs/models/registry.tokenhub.hunyuan.json:50-80`）。因此 `quality` 之外的成本估算、`cost/balanced` 排序和成本指标事实上没有真实价格依据。
- token 缺失时用“字符数/4”估算（`.../routing/quota.py:11-29`）；配额检查与记录分离、没有预留/并发占用，多个并发请求可能同时通过检查并超额；配额上限来自全局 Settings，不支持按租户/项目配置不同额度（`:32-59`、`:112-236`）。
- 没有账单/充值/对账/成本导出接口；`tenant`、`model_usage` 只是基础数据表。

**建议**：先统一价格模型（把 TokenHub `charging[]` 归一为可计算的单价表，处理阶梯/条件/币种/缓存价），再把 Provider 实际 usage 写进不可变用量账本；配额改为带预算预留/结算的原子流程，支持租户级额度配置；最后补账单查询、对账（按 task_id/provider/model）和成本告警。

### P1-4 数据生命周期：冷热分层、删除与留存

**现状**

- 冷热分层只把整行 JSON 复制进 `storage_archive` 表并修改 `storage_tier='cold'`；`archive_uri` 只是拼接字符串，没有写入对象存储，也没有移除/压缩热数据（`app/capabilities/governance/storage/tiering.py:78-118`）。因此既没有真实降本，也没有独立归档副本。
- 合规删除服务有 `db`、`vector_store`，但没有 `object_store`；硬删除只删除 `artifact` 等数据库记录，软删除也只改 URI/文本字段，不删除 S3/MinIO/本地对象文件，也不清 `storage_archive` 里的归档副本（`app/capabilities/governance/compliance/deletion.py:360-415`，构造函数约 30-45 行）。
- 留存清理同样主要处理业务表行；对象存储生命周期、Qdrant/外部向量残留和归档备份依赖人工。

**建议**：把冷热层做成真正的存储迁移器（DB → 对象存储/归档存储，热表只留索引/元数据）并支持完整恢复校验；删除请求做成可追踪异步作业，覆盖主库、向量库、对象存储、缓存、归档与审计最小保留，并返回删除证明/失败重试明细；配合定时调度器跑留存策略。

### P1-5 多实例状态、观测与告警

**现状**

- 熔断器状态在进程内 dict（`app/capabilities/generation/routing/circuit_breaker.py:22-37`），指标注册表也是内存计数（`app/core/observability/metrics.py:33-44`）；多 worker 下每个进程看到的健康、熔断、指标都不同，`/metrics` 只是一次进程内快照加数据库查询，不是跨实例聚合。
- OIDC state、限流内存回退也属于进程内；若 Redis 未配置，多实例下限流/缓存/事件发布降级不共享。
- 告警只有 `GET /alerts` 的按需阈值评估，未见告警推送（webhook/邮件/钉钉等）；没有 OpenTelemetry 等分布式追踪，只有 trace_id 结构化日志；`/health` 中的 `degraded` 信息丰富但需要接入编排系统 readiness。

**建议**：多副本时强制 Redis/共享存储，或把熔断/限流/指标改为共享状态；Prometheus 用 multiprocess 模式或 OpenTelemetry Collector 导出，trace 贯穿 API → worker → Provider；建立真实外部告警通道和关键 SLO（队列账龄、Provider 失败率、质量门失败率、积压、DLQ、成本）。

### P1-6 管理与配置面

**现状**

- 目前模型目录、Harness 主要来自配置文件与只读/有限写接口；渠道密钥只从环境变量读取（`registry.adapter` / provider 配置），没有运行时密钥轮换、健康检查与供应商配置管理接口。
- 没有租户/用户管理或 API Key 管理路由（只有 `auth` 和模型/Harness 的有限管理接口）。
- 任务队列缺少运营接口：`/tasks/{task_id}`、审计、取消之外，没有重新入队/查看队列任务详情/批量重放的专门接口（事件 DLQ 有重放，任务队列没有）。

**建议**：如果目标是平台化对外服务，补租户/项目/成员/API Key/Provider 凭据的管理 API 与审计（密钥只写不回显，KMS 封装）；补任务队列管理和重放入口；如果是内部系统，则可明确由外部控制面负责并在文档中划边界。

## P2：工程化与验收

- **真实后端集成测试与故障演练**：当前大量测试使用 fake/mock，可选后端在缺依赖或凭据时会 skip；需要在 CI/预发环境跑真实 PostgreSQL + pgvector、Qdrant、Redis、S3/MinIO、TokenHub 协议桩，并覆盖断连、租约过期、回调乱序、重复投递、回滚与迁移一致性。注意 `pytest` 需先安装测试依赖；本次检查环境未安装 pytest，未执行完整测试套件。
- **SQLite / PostgreSQL 双路径一致性**：当前有 47 张表、13 个 SQL 迁移，且 SQLite 使用自动建表/补列，PostgreSQL 使用迁移文件；需要把 schema/索引/迁移测试纳入 CI，尤其是新增功能时两边同时更新。
- **部署与运行文件**：仓库按约定不含部署目录；真正上线前需在部署仓库/流程中补容器、反向代理、多进程 worker 启动、优雅停机、备份恢复、数据库迁移步骤和密钥注入方案。
- **契约防回归**：新增生成异步接口、回调状态、错误码、分页/租户隔离字段时，同步更新 `tests/contract` 与 `tests/integration`，避免 RightHand 集成漂移。

## 推荐推进顺序

1. **先做 P0-1 + P0-4 回调/安全闭环**：生成异步状态机与任务队列、回调验签 fail-closed、SSRF 防护和真实水印/流式审核至少先决定是否作为上线门槛。
2. **再做 P0-2 + P0-3**：生产 fail-closed、事务/UoW/Outbox、租户授权与 OIDC state 共享；这三件决定数据是否可信、能否多实例部署。
3. **补 P1-1 + P1-2**：用真实媒体适配器和统一调度器/异步事件投递完成视频内容生产闭环。
4. **最后补 P1-3 ~ P1-6 与 P2**：计费配额、真实冷热归档/删除、观测告警、管理面和真实集成测试。

> 说明：`mock`、`rule`、可选后端降级本身是当前本地开发模式的刻意设计，不等于缺陷；真正的缺口是**生产模式仍可能静默落到这些路径而未阻断**，以及若干模块只有占位实现尚未补真实执行。
