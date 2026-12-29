# Heart 发布与运维手册

本手册面向 Heart 网关的上线、升级、回滚、值班与降级处置。它不替代环境专属的变更单；所有会改动生产数据的命令都必须先备份并在预发演练。不要把任何真实令牌写入仓库、工单、聊天或日志。

## 1. 发布门禁

发布候选必须依次通过以下门禁：

1. **结构一致性**：`python scripts/check_schema_parity.py` 返回 0。
   - 自动从 SQLite `Database.init_schema()` 建表结果与 `migrations/*.sql` 静态解析结果比较最终表名、列名、显式索引名/列/唯一性。
   - 当前允许的两个方言差异只有：PostgreSQL 迁移台账 `schema_migration`，以及迁移 002 的可选 pgvector 列 `vector_index.embedding`。其余任何差异都应视为失败，不能直接放宽脚本。
2. **全量测试**：`python -m pytest -q`。必须报告 passed/skipped 数量；真实外部后端所需的 DSN/依赖缺失导致的 skip 不算通过这些外部验证。
3. **生产配置预检**：`python scripts/production_preflight.py` 返回 0。就绪检查另跑 `python scripts/production_preflight.py --ready`。`MEMORY_GATEWAY_PRODUCTION_READINESS_STRICT` 默认 true，生产启动会执行 readiness 严格门禁；仅允许在明确记录的例外场景覆盖为 false。必须修复错误，不能只用 `MEDIA_BACKEND` 等未生效字段绕过媒体 mock 检查，必须配置实际的 preprocess/scene/keyframe/ocr/asr/caption/summary/embedding/video_fingerprinter 节点后端。
4. 在一个实际 worker + 生产等价存储的预发环境完成一次最小生成/任务轮询/查询链路，以及一次备份恢复演练。

`.github/workflows/ci.yml` 已把结构一致性和全量测试设为持续集成门禁。

## 2. 配置与密钥注入

- 基线模板是 `.env.example`；密钥只能来自部署平台的 Secret 或 Vault，由进程环境或 KMS 读取，不要放进镜像、仓库或命令行回显。
- 认证相关：`MEMORY_GATEWAY_SERVICE_TOKEN`（服务到服务）、BrainID OIDC 配置（管理员与普通会话）。服务令牌只有 service 角色，不能调用 `/api/v1/admin/**` 等管理员配置路由。
- 生产档位使用 `MEMORY_GATEWAY_PROFILE=production`，同时配置 PostgreSQL、向量存储、对象存储与 Redis；关键后端不可用时不得静默降级到本地/mock。
- 真实 embedding 使用 `MEMORY_GATEWAY_EMBEDDING_BACKEND=doubao` 并配置 `DOUBAO_API_KEY`、`DOUBAO_EMBEDDING_MODEL`（`vector_dimensions` 必须与模型输出维度一致）；容器会包装向量存储，使写入与检索共用同一真实 embedding 空间，媒体 `DoubaoEmbeddingAI` 也会把真实向量落库。未配置凭据时保持原本地路径并在节点输出中显式 degraded。
- 生产 KMS 不能为 `local`：使用 `env` 时配置 `MEMORY_GATEWAY_API_KEY_PEPPER`/`API_KEY_PEPPER`；使用 `vault` 时配置 `KMS_VAULT_URL`、`KMS_VAULT_TOKEN` 并安装可选 `hvac`。
- 滚动更换服务令牌或 OIDC 凭据时，先在所有实例注入新值并重启完成切换，再在下游同步轮换；不要先撤销旧值导致在途请求全部失败。
- 任何日志/审计排障输出必须脱敏，不得包含令牌、API Key、数据库 URL 密码或完整凭据。
- Provider 凭据以引用形式管理：迁移 020 新增 `provider_credential`，管理员通过 `PUT /api/v1/admin/provider-credentials/{ENV_NAME}` 写入形如 `env:OTHER_ENV_NAME` 或 `vault:secret/data/heart/provider#api_key` 的引用，绝不保存/回显原始密钥。写入前会验证引用可解析；校验失败拒绝保存。Provider adapter 与上游 relay 在每次调用时解析引用，因此切换引用或更新 Vault 中的密钥值无需重启即可生效；删除引用则回退到原环境变量。Vault 引用要求 `MEMORY_GATEWAY_KMS_BACKEND=vault` 且 hvac 可用，本地 `env:` 引用只用于本地/受控环境。

### 多实例熔断状态

默认 `MEMORY_GATEWAY_CIRCUIT_BREAKER_SHARED_STATE=false` 使用每进程内存状态。生产多副本应启用该开关并执行迁移 022：熔断 open/half-open/closed 转换、失败计数、冷却时间和最近失败原因均写入 `circuit_breaker_state`，任一实例触发 open 后其他实例立即拒绝该模型路由。跨进程时间使用 UTC epoch；缓存/内存状态不替代数据库持久状态。

### 追踪上下文

Heart 接受/生成 W3C `traceparent`，在响应头和下游 Provider/relay/判官请求中传播；durable generation worker 用任务持久化的 `trace_id` 派生同 trace-id 的子上下文。排障时以 `X-Trace-Id`（32 位十六进制）串联入口、审计与 Provider 调用；当前未部署独立 OTel collector/span 存储，因此不要宣称具备完整分布式 span 查询。

## 3. 数据库迁移

1. 在变更窗口先对生产 PostgreSQL 做一致性备份并验证备份可读。
2. 用新版本环境运行：

   ```powershell
   python scripts/migrate_postgres.py
   ```

   默认读取 `MEMORY_GATEWAY_DB_URL`；也可用 `--url`，但不要在共享终端回显带密码的 DSN。执行器按编号顺序仅应用未记录在 `schema_migration` 的迁移，并在单事务内执行，失败会回滚当前迁移且不会写入伪成功版本。
3. 预期返回 `ok=true`，`applied` 含新版本，`skipped` 含已应用版本；重复执行应无新增 applied。
4. SQLite 仅用于本地/测试；`Database.init_schema()` 新库会建全量表，旧库会补列并执行幂等 `CREATE INDEX IF NOT EXISTS`。新增的六个 SQLite 索引（provider/harness/memory-temporal/policy/storage-archive/kg）会在启动建表路径自动补齐。
5. 本版本迁移只做加法（建表/加列/索引），未删除业务列。本轮新增迁移 023 `generation_pending`（保存 Provider 延迟轮询的续跑上下文与回调认领标记）；升级时由同一迁移执行器应用，旧库无需手工补表。**应用回滚不是数据库回滚**：回滚旧二进制前先确认其不依赖新对象；若需回退结构，使用备份恢复到新库并校验后再切换，禁止在生产直接手写 `DROP TABLE`/`DROP COLUMN` 应急。

## 4. 启动 Web 与 worker

- Web：`python -m uvicorn app.core.main:app --host 0.0.0.0 --port 8000`（TLS 通常由反向代理终止）。
- 生产异步引擎设置 `MEMORY_GATEWAY_TASK_ENGINE=durable`。独立 worker 进程：`python -m app.core.worker`。synchronous 模式没有可独立部署的 worker。
- Web 进程的 lifespan 还会启动 Outbox worker、按配置启用的 scheduler（`MEMORY_GATEWAY_SCHEDULER_ENABLED=true`）与异步 Webhook 投递 worker；多实例通过数据库租约 claim 防重复。
- 启动探针：`GET /health` 用于进程存活；`GET /health/ready` 每次调用都会实时探测数据库（`SELECT 1`）、对象存储（本地根目录权限或 S3 head_bucket）与向量库（Qdrant probe 等），同时保留启动期 degraded 阻断。任一项失败返回 503 并给出 `blockers` 与 `components[].live_reason`，依赖恢复后再次探测成功可重新返回 ready。负载均衡只把流量发给 ready 实例。
- 异步生成闭环：durable 生成遇到 TokenHub 异步绑定时提交后返回 `polling`（`generation_pending` 保存续跑上下文），不占用 worker 等待。Provider 回调需配置 `MEMORY_GATEWAY_CALLBACK_SIGNING_SECRET`，回调在单个数据库事务中幂等写 receipt、将队列任务从 `polling` 重新入队并唤醒 worker；worker 调 `query_task` 后在原任务上继续完成质量/记忆/结果落库。**生产应启用 scheduler**：`MEMORY_GATEWAY_SCHEDULER_ENABLED=true` 时会注册 `generation.polling.reconcile`（默认每 30 秒，可通过 `MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS` 调整，最小 1 秒），在回调丢失时自动重入队并查询 Provider 兜底；若 scheduler 关闭，则只能依赖 Provider 回调触发续跑。

### 优雅停机

停止 Web 时先摘除入口流量（Kubernetes preStop / 负载均衡 deregister），再向 Uvicorn 主进程发送 SIGTERM，等待进程退出后由编排器再 SIGKILL。应用的关闭阶段会停止 webhook/scheduler/outbox 后台线程并停止任务引擎；依赖租约的在途队列任务会在租约过期后被其他 worker 回收，不能期待停机瞬间完成所有重任务。worker 同理先停止接收新任务再终止进程。不要用强杀 Web 代替常规滚动发布。

## 5. 备份与恢复

- **PostgreSQL**：使用 `pg_dump --format=custom` 定期备份到独立故障域并加密，记录校验和；恢复使用 `pg_restore --clean --if-exists`（或恢复到全新库再切连接）。恢复后运行 `python scripts/migrate_postgres.py` 对齐迁移台账，再启动一次 Web 检查 `/health/ready`。
- **向量库**：嵌入式/本地向量文件随数据库备份；独立 Qdrant 需用其快照 API。恢复后用管理员端点 `POST /api/v1/admin/storage/reconcile-artifacts` 做对象对账、由 `memory.vector_reconcile` 维护作业重建缺失索引。
- **对象存储**：启用版本化/生命周期备份；恢复时保持对象 key/URI 不变。`ArtifactObjectReconciler` 会报告缺失对象及 SHA-256/大小漂移，管理员可显式 `repair_metadata=true` 以实际字节重建元数据，但它**不能凭空恢复丢失的对象字节**；缺失对象必须从备份/上游取回。
- **演练**：季度至少一次把备份恢复到隔离库/隔离桶，启动指向恢复数据的预发实例，验证登录、只读查询、生成任务查询和对象对账；记录 RPO/RTO、恢复耗时和失败项。

## 6. 发布步骤（建议顺序）

1. 冻结变更，记录当前运行镜像版本和迁移版本。
2. 备份 PostgreSQL、对象存储元数据/桶快照、向量库。
3. 演练门禁项 1–3 全通过。
4. 应用数据库迁移并确认返回。
5. 滚动发布 Web/worker；观察 `/health/ready`、`/metrics` 与 `/alerts`。
6. 做真实健康检查：模型注册表、一个低成本的生成路由（如允许）与任务终态查询；不要在生产首次验证高风险大额任务。
7. 完成观察窗口后才能解除变更冻结。

## 7. 值班与降级处置

| 症状 | 先检查 | 处置 |
|---|---|---|
| `/health/ready` 503 | `/health` 的 blockers、配置预检、数据库/对象存储/向量/Redis 连通性 | 摘除不健康实例；恢复依赖或回滚刚发布版本。不要通过强改 `MEMORY_GATEWAY_PROFILE=local` 绕过 fail-closed。 |
| `/alerts` 有 `degraded_backend` | `/metrics` 对应后端状态与降级原因 | 确认是否为真实依赖故障；修复依赖后确认状态恢复，不长期带病运行。 |
| 外部告警未收到 | 检查 `MEMORY_GATEWAY_ALERT_NOTIFICATIONS_ENABLED/ALERT_WEBHOOK_URL`、`alert_notification` 表状态与审计 | 通知默认关闭。启用后 scheduler 任务 `alerts.notify` 每 30 秒评估并推送，失败按指数退避重试，冷却状态跨实例持久化；也可由管理员调用 `POST /api/v1/admin/alerts/dispatch` 手工触发。URL 经 UrlGuard 校验，配置 `ALERT_WEBHOOK_SECRET` 时带 `X-Heart-Alert-Signature` HMAC。 |
| 任务积压 | `GET /api/v1/maintenance/task-queue` 的 counts/items | 检查 worker 存活与 durable 配置；确认失败原因后可对 failed/canceled 使用单条 requeue 或 `replay-failed`，该操作会重置任务并写审计，禁止盲目批量重放。 |
| 事件/Webhook 丢投递 | 事件指标、`event_dlq`、webhook delivery 状态 | 先用幂等 DLQ replay；确认签名和网络出口；不要手工改状态跳过签名。 |
| Provider 5xx/超时 | 路由摘要、Provider 审计与熔断状态 | 让退避/熔断生效，检查上游健康；不要直接改注册表状态掩盖故障。 |
| 419/401/403 | 网关认证配置、service token 委托租户、管理员 OIDC 会话 | 核对凭据与权限；service token 无管理员权限是设计约束，不能放宽。 |
| 对象对账报 missing/mismatch | 管理端点的 artifact id 列表与存储桶生命周期 | 缺失对象从备份恢复；元数据漂移在确认对象可信后显式修复；不要盲目删除数据库行。 |

升级失败时优先摘流量、停止滚动、恢复上一版镜像（保持向后兼容的加法迁移通常无需回滚 DB），并依据备份恢复演练流程处理数据损坏。所有降级/回滚必须在值班记录中写明版本、时间、受影响路由和验证结果。
