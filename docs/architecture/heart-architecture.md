# Heart 项目架构说明

> 代码快照：`main` @ `1220ded`（2026-12-21） · 基于当前仓库实现与 `AGENTS.md` 整理

![Heart 项目架构全景](./heart-architecture.png)

矢量版：[heart-architecture.svg](./heart-architecture.svg)

## 1. 一句话概括

**Heart 是仓库内唯一的 FastAPI 编排网关，采用「模块化单体 + 端口/适配器」结构。** RightHand 业务层通过 HTTP 调用它；它在同一代码库内统一负责接入鉴权、生成编排、记忆、Harness、模型目录与路由、视频拆解、质量门、治理与数据持久化。

- 代码约 3.9 万行、200 个 Python 文件，分为 `app/api`、`app/core`、`app/domain`、`app/capabilities`、`app/infrastructure` 五层。
- 默认是本地可直接运行的 `local + mock + SQLite + 同步任务` 组合；生产配置要求 PostgreSQL、pgvector/Qdrant、OIDC、限流、非本地 KMS 等，并由启动时的 production preflight 强制检查。
- 默认只有一个 API 服务进程；`queue` / `durable` 模式另有独立 worker 入口 `python -m app.core.worker`，不需要为默认本地模式新增进程。

## 2. 分层与依赖方向

| 层 | 位置 | 当前职责 |
| --- | --- | --- |
| 接入层 | `app/api` | FastAPI 路由、请求绑定、Pydantic DTO、认证/限流中间件、HTTP 错误边界 |
| 应用能力层 | `app/capabilities` | 生成编排、Prompt/Harness、模型路由、视频流水线与质量、记忆、知识图谱、治理、合规、评测等用例 |
| 领域层 | `app/domain` | 框架无关的 Pydantic 模型、枚举、错误、领域策略与端口（`app/domain/ports`） |
| 基础设施层 | `app/infrastructure` | Provider、数据库/向量/对象存储/缓存、任务引擎、媒体与质量适配器、审计与遥测 |
| 组合与运行时 | `app/core` | `create_app`、唯一组合根 `build_container`、环境配置与 preflight、可观测、worker 入口 |

### 依赖规则

```text
app/api ───────────────▶ app/capabilities ─────▶ app/domain ◀───── app/infrastructure
      └─────────────────────────────────────────▶ app/domain        ▲
                                                                    │ 实现端口
app/core/container.py ───── 统一构造并注入具体实现（唯一组合根） ────┘
```

- `domain` 不依赖 FastAPI、SQLAlchemy、httpx、mem0、PyAV 或任何外层。
- `capabilities` 不导入 `app.infrastructure` / `app.api`；`infrastructure` 不导入 `capabilities` / `api`；`api` 不导入 `infrastructure`。
- 业务分支放在 capabilities 中；路由只负责绑定，适配器只负责 I/O；`app/core/container.py` 是唯一装配具体实现的位置。
- 以上规则由 `tests/unit/test_architecture.py` 直接做 AST 导入检查。

## 3. 接入与安全边界

`app/core/main.py` 通过 `create_app()` 创建 FastAPI 实例，默认 ASGI 入口为 `app.core.main:app`。`app/api/v1` 下共有 16 个路由模块（`auth` 挂在根路径 `/auth/...`，其余挂在 `/api/v1` 前缀下），按能力分为：

- 生成与转发：`generation`、`upstream`（按 `route_key` 透传到注册表上游）
- 视频、任务与回调：`video`、`tasks`、`versions`、`provider_callbacks`
- 记忆与知识：`memory`、`knowledge_graph`
- 质量、评测与认证：`quality`、`eval`、`auth`
- 治理与配置：`compliance`、`policies`、`storage`、`events`
- 模型与 Harness：`models`（暴露 `/api/v1/models/registry` 与 Harness profile 读写/激活）

`SecurityContextMiddleware` 统一处理 `/api/v1` 请求：

1. 根据 `Authorization: Bearer` 或 `X-API-Key` 识别服务令牌；或通过 BrainID OIDC 的 Bearer 会话 / 会话 Cookie 识别用户。
2. 普通 AI 接口按认证身份放行；治理、合规、策略、存储、事件等配置面要求 BrainID 管理员（`usertype=admin`）。服务令牌角色不能访问配置面。
3. 开启限流后按身份执行；将租户/用户上下文注入请求。
4. **本地默认 `auth_enabled=false`**，未认证请求会被视为本地管理员，仅用于本地开发，不能作为生产安全边界。

供应商回调 `POST /api/v1/provider-callbacks/{provider}` 在中间件中单独放行，由 `ProviderCallbackService` 做 HMAC 签名校验与事件级幂等去重。`/health`、`/metrics`、`/alerts` 不经过 `/api/v1` 中间件，由主应用直接作为运维出口暴露。

## 4. 核心运行链路

### 4.1 生成任务（同步主线）

入口：`POST /api/v1/generation/tasks`，可选 `Idempotency-Key` 请求头进行租户内幂等重放。

```text
SecurityContextMiddleware
  → IdempotencyService（可选）
  → GenerationOrchestrator.run_generation()
      1. IngressGateway.begin：租户/用户校验、trace_id、任务落库
      2. PromptInjectionGuard 输入检查
      3. PromptParser → PromptEnhancer
      4. MemoryService.recall → inject 召回注入
      5. HarnessEngine.select → render → PromptValidator.validate
      6. QualityGate.precheck 预检
      7. 路由/熔断/配额：DefaultModelRouter.select 或 legacy 选择
      8. ProviderRegistry → ProviderAdapter.invoke
      9. QualityGate.evaluate + 输出安全守卫
     10. ResponsePostProcessor → MemoryService.write → 任务完成落库
     11. ShadowEval / 自动重试 / 审计与指标
  → 水印服务（可配置）→ 事件发布 → 返回
```

说明：生成链在当前请求内同步执行，**不经过 TaskEngine 队列**；长耗时的 TokenHub 异步模型由 `TokenHubProviderAdapter` 在 `invoke` 内按 `taskQuery*` 模板轮询到终态，仍属于这次同步请求。总算力/成本字段目前是占位。

### 4.2 视频创建与拆解（可同步、可后台）

```text
POST /api/v1/videos
  → 校验 URL / 可选病毒扫描 → 指纹 → 精确/视频指纹去重 → video_source

POST /api/v1/decompose-tasks
  → VideoService.submit_decompose：幂等、任务谱系、scope、depth
  → TaskEngine（按 MEMORY_GATEWAY_TASK_ENGINE）
      synchronous：请求内执行
      queue：进程内 QueueTaskEngine
      durable：数据库租约队列 DurableQueueTaskEngine + 独立 worker
  → VideoPipeline:
       preprocessing → scene_detect → keyframe → ASR / OCR →
       visual_caption → summarize_entity → embedding → recursive_plan
  → segment / artifact / lineage 落库 + 记忆写入 + 质量评估
  → 可选递归子任务（scope=scene/shot/segment）与版本 diff
```

当前 `container.py` 只给 durable 引擎注册了 `video_decompose` 处理器；因此持久化队列目前服务视频拆解，不承载生成主线。递归子任务在 durable 模式下同样以 `video_decompose` 入队。

### 4.3 记忆与知识

- **召回**：`MemoryService.recall` 支持关键词 BM25 与向量混合打分（`hybrid.py` 中归一化后以 0.45/0.55 为主权重融合，并叠加少量一致性/importance 小项），再做过滤、时间线、重排与注入。配置 Redis 后启用带 TTL 的召回缓存。
- **写入**：`write_evaluate` 做准入分类、内容安全、投毒风险、质量/置信度与 TTL 评估；经 `write` 做过滤、清洗、去重（文本/文件/视频片段指纹、语义阈值）与向量化，结果写入 `memory_item`、`vector_index`、`memory_write_event` 等表。隔离候选进入 `memory_candidate`，可人工 promote。
- **生命周期**：支持更新、遗忘、撤销批次写入、反馈、衰减、合并血缘、Dedup 审核；知识图谱实体/关系落 `kg_entity` / `kg_relation`（默认关闭）。
- **后端**：`LocalMemoryBackend` 为默认，`Mem0Backend` 可选并在失败时回退本地；向量实现可在 SQLite、pgvector、Qdrant 间切换。

## 5. 模型目录、Harness 与 Provider

- **模型目录单一权威**：`configs/models/registry*.json` 当前有 23 份厂商配置，共 175 个模型，覆盖 19 类任务与 23 个 vendor；所有模型的 provider 字段均为 `tencent`。模型条目同时描述能力定义、参数 schema、协议 binding 与上游配置，RightHand 通过 `GET /api/v1/models/registry` 读取，不在业务层重复维护能力表。
- **Harness 单一权威**：`configs/harness/harness.tokenhub.json` 提供 7 个 profile（`tokenhub.text/image/video/audio/3d/embedding` 与 `seedance_mock`），支持灰度、版本与激活/回滚；`HarnessEngine` 负责按租户/用户/路由选择、渲染和持久化。
- **Provider 适配**：`ProviderRegistry` 预置 `MockProvider`、`DoubaoProviderAdapter`、`SeedanceProviderAdapter`；当前目录中的 `tencent` 会注册 `TokenHubProviderAdapter`，它是 `RegistryProviderAdapter` 的特化：按 `capability_code` / `binding_code`（缺省用默认定义与 binding）组包，读取 `taskQuerySuffix / taskQueryMethod / taskQueryBodyTemplate` 对异步任务轮询，支持同步/异步响应归一化。
- **模型路由默认关闭**；请求显式携带 `route_key` 时进入注册表选路，`MEMORY_GATEWAY_MODEL_ROUTING_ENABLED=true` 后可按 `quality / cost / availability / balanced` 策略筛选候选，并结合熔断器、配额与可配置的 Mock 回退。未启用路由时走配置的 provider / Harness 默认路径。
- **上游透传**：`/api/v1/upstream/{route_key}/...` 由 `UpstreamRelay` 按路由取上游 base URL、认证方式和 header 后直接流式透传，不经过生成编排器。

## 6. 数据、缓存、任务与外部依赖

| 维度 | 本地默认 | 可切换 / 可选实现 | 说明 |
| --- | --- | --- | --- |
| 主存储 | SQLite | PostgreSQL | SQLite 自动建表；PostgreSQL 使用 `migrations/` 下 13 个 SQL 迁移；当前 schema 定义 47 张表 |
| 向量 | SQLite 向量表 | pgvector、Qdrant、JSON | 适配 `VectorStore` 端口，不可用时按兜底策略降级 |
| 对象存储 | 本地目录 | S3、MinIO | 适配 `ObjectStore` 端口；S3/MinIO 用 boto3 |
| 缓存与限流 | 进程内 | Redis | 记忆召回缓存、视频幂等缓存、限流；Redis 不可用时回退进程内 |
| 记忆后端 | Local | Mem0 外部服务 | 不可用/缺凭据时回退 Local |
| 任务引擎 | Synchronous | Queue（内存）、Durable（DB 租约队列） | 仅 `video_decompose` 注册为 durable handler；worker 入口 `app/core/worker.py` |
| Provider | Mock | TokenHub、Doubao、Seedance | TokenHub 为当前注册表全部模型的执行适配器 |
| 媒体 / 质量 | Mock / rule | PyAV + PaddleOCR/HunyuanOCR、FasterWhisper/Qwen3-ASR、VLM/LLM judges 等 | 许多为可选依赖，通过 `app/core/media_factory.py` 与 `quality_factory.py` 装配 |
| 事件 | 本地 DB 事件 + 内置分发 | Redis / Kafka / RabbitMQ / NATS、Webhook | 事件持久化、消费回执、DLQ 与重放；外部 broker 懒加载，失败降级 |
| 身份 | 本地管理员（仅开发） | BrainID OIDC + 服务令牌 | 配置面仅管理员；生产 preflight 强制 `auth_enabled=true` 且 OIDC 配置齐全 |

`DegradationTracker` 记录每个后端的 requested/effective/degraded/reason，`/health` 展示降级状态与依赖状态，`/metrics`（支持 Prometheus 格式）与 `/alerts` 暴露指标和告警。

## 7. 生产化与当前状态要点

- `profile=production/prod` 时，`create_app()` 先执行 `evaluate_production_preflight()`，只要出现 error 即抛 `RuntimeError`，不会启动应用。强制项包括 PostgreSQL、pgvector/Qdrant、BrainID OIDC、限流、KMS strict（非 local）、URL guard 不允许 localhost、合规与 Prompt/记忆投毒守卫开启等。
- 未通过 preflight 的本地模式保留 mock、同步引擎、本地存储和简化鉴权，适合开发和单机验证；不具备生产安全与可用性保证。
- 当前是模块化单体，不是微服务：各能力共享一个容器、一个数据库抽象与一套领域端口。可拆分边界主要是端口和适配器，而不是独立服务。
- 任务执行存在混合模式：HTTP 入口同步调用生成编排器，视频拆解可以交给队列；不要把这套任务引擎误认为所有生成请求都自动后台化。
- 不少高阶能力默认关闭或使用规则/模拟实现：模型路由、知识图谱、多模态、存储分层、Webhook、DeepJudge、自动重试等。启用前应结合对应配置与契约测试。
- 修改路由、请求/响应模型或注册表定义字段时，需要同步更新 `tests/contract` 与 `tests/integration`，并运行完整的 `python -m pytest -q`。

## 8. 读图索引

| 图中区域 | 主要源码 |
| --- | --- |
| 应用入口 / 中间件 / 路由 | `app/core/main.py`、`app/api/security_middleware.py`、`app/api/v1/*.py` |
| 组合根 | `app/core/container.py`、`app/core/media_factory.py`、`app/core/quality_factory.py` |
| 生成主链 | `app/capabilities/generation/orchestration/orchestrator.py`、`.../prompt/*`、`.../routing/*`、`.../response/postprocess.py` |
| 视频拆解 | `app/capabilities/generation/orchestration/video_service.py`、`app/capabilities/media/video/pipeline.py` |
| 模型目录与 Provider | `configs/models/registry*.json`、`app/infrastructure/providers/*`、`app/domain/models/model_registry.py` |
| 记忆与质量 | `app/capabilities/memory/memory/service.py`、`app/capabilities/media/quality/*`、`app/capabilities/media/dedup/*` |
| 存储 / 任务 / 观测 | `app/infrastructure/persistence/*`、`app/infrastructure/tasks/*`、`app/infrastructure/vector/*`、`app/core/observability/*` |
| 架构约束 | `tests/unit/test_architecture.py`、`AGENTS.md` |
