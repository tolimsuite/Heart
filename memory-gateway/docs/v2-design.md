# V2 分阶段改造设计

> **文档状态：历史演进设计记录（V2）**。本文保留 V2-1～V2-4 的设计与验收依据；当前实现行为以 [openspec/specs/memory-gateway/](../../openspec/specs/memory-gateway/) 与现行契约 [v1-contracts.md](v1-contracts.md) 为准，本文与现行规格/契约冲突时以现行规格/契约优先。工程门禁见 [engineering-standards.md](../../docs/engineering-standards.md)。

> 基线：memory-gateway V1（收敛版 v0.1）
>
> 目标：在保持 V1 API/响应结构、默认 local/mock 可运行的前提下，分阶段接入真实 Provider、异步任务、真实媒体管线、PostgreSQL/pgvector、Mem0、Redis 与 Ayase 风格指标层。
>
> V3-1 记忆智能化（时序记忆 / 混合召回 / Rerank / 反馈衰减 / Qdrant 可选适配）见 v3-design.md。

## 1. 设计原则

- **兼容优先**：V1 的 `/api/v1/*` 路径、请求字段、响应必需字段保持不变；新增字段只做可选扩展。
- **默认可用**：未配置外部依赖时，`local/mock` 仍必须能启动并跑通生成和拆解闭环。
- **配置切换**：真实后端通过环境变量开启，不在数据库保存密钥。
- **接口替换不返工**：ProviderAdapter、TaskEngine、MemoryBackend、VectorStore、TextDeduper、VideoFingerprinter、QualityGate 及 Evaluator 接口保持稳定。
- **异步隔离**：媒体解码、PDQ、proven-audit、DeepJudge 等重任务进入异步 Worker，不阻塞主请求。

## 2. 配置开关总览

### 2.1 默认 V1 配置

```text
MEMORY_GATEWAY_PROFILE=local
MEMORY_GATEWAY_MEMORY_BACKEND=local
MEMORY_GATEWAY_VECTOR_BACKEND=sqlite
MEMORY_GATEWAY_TASK_ENGINE=synchronous
MEMORY_GATEWAY_MEDIA_BACKEND=mock
MEMORY_GATEWAY_VIDEO_FINGERPRINTER=mock
MEMORY_GATEWAY_QUALITY_JUDGE=mock
```

### 2.2 V2 外部依赖开关

```text
# Profile / Provider
MEMORY_GATEWAY_PROFILE=v2
MEMORY_GATEWAY_PROVIDER=mock | doubao | seedance
MEMORY_GATEWAY_PROVIDER_FALLBACK_TO_MOCK=false
MEMORY_GATEWAY_PROVIDER_TIMEOUT_MS=30000
DOUBAO_API_KEY=
DOUBAO_BASE_URL=
SEEDANCE_API_KEY=
SEEDANCE_BASE_URL=

# Task / Media
MEMORY_GATEWAY_TASK_ENGINE=synchronous | queue
MEMORY_GATEWAY_QUEUE_WORKERS=1
MEMORY_GATEWAY_TASK_TIMEOUT_MS=60000
MEMORY_GATEWAY_TASK_RETRY_MAX=1
MEMORY_GATEWAY_TASK_RETRY_BACKOFF_MS=500
MEMORY_GATEWAY_CALLBACK_SIGNING_SECRET=
MEMORY_GATEWAY_MEDIA_BACKEND=mock | pyav
MEMORY_GATEWAY_PREPROCESS_BACKEND=mock|pyav
MEMORY_GATEWAY_SCENE_BACKEND=mock|pyscenedetect|transnetv2
MEMORY_GATEWAY_KEYFRAME_BACKEND=mock|heuristic|learned
MEMORY_GATEWAY_OCR_BACKEND=mock|paddleocr|hunyuanocr
MEMORY_GATEWAY_ASR_BACKEND=mock|faster_whisper|qwen3_asr
MEMORY_GATEWAY_CAPTION_BACKEND=mock|doubao_vision|qwen_vl|wemm
MEMORY_GATEWAY_SUMMARY_BACKEND=mock|llm
MEMORY_GATEWAY_EMBEDDING_BACKEND=mock|qwen3_vl|clip
MEMORY_GATEWAY_VIDEO_FINGERPRINTER=mock | provena_audit
MEMORY_GATEWAY_OBJECT_STORE=local | minio | s3
MINIO_ENDPOINT=
MINIO_ACCESS_KEY=
MINIO_SECRET_KEY=
MINIO_BUCKET=
S3_ENDPOINT=
S3_ACCESS_KEY=
S3_SECRET_KEY=
S3_BUCKET=
S3_REGION=us-east-1

# Memory / Vector
MEMORY_GATEWAY_MEMORY_BACKEND=local | mem0
MEM0_BASE_URL=
MEM0_API_KEY=
MEMORY_GATEWAY_VECTOR_BACKEND=sqlite | json | pgvector | qdrant
MEMORY_GATEWAY_VECTOR_DIMENSIONS=96
MEMORY_GATEWAY_DB_URL=postgresql://...
MEMORY_GATEWAY_DB_CONNECT_TIMEOUT_SECONDS=3
REDIS_URL=
MEMORY_GATEWAY_REDIS_CONNECT_TIMEOUT_MS=1000

# Quality / Judge
MEMORY_GATEWAY_QUALITY_JUDGE=mock | llm
MEMORY_GATEWAY_VLM_JUDGE=mock | vlm
```

- 密钥只通过环境变量或 Secret Manager 注入；`product_harness_profile`、`memory_item` 等业务表不保存密钥。
- 上述真实后端开关默认值均指向 Mock/SQLite/本地对象存储；只有显式设置后才启用真实后端，未配置或初始化失败时回退本地。
- 所有配置解析必须保留 V1 的默认值，不因未配置 V2 项而启动失败。
- `MEMORY_GATEWAY_VECTOR_BACKEND` 逻辑分组为 `local`：V1 落地值 `sqlite`（默认）/ `json`；真实取值 `sqlite | json | pgvector | qdrant`。

## 3. V2-1 Provider Adapter + 异步 TaskEngine

### 目标

- 用 `BaseProviderAdapter` 实现真实豆包/Seedance 调用；保留 `ProviderRequest` 不含 `raw_prompt` 的边界。
- 将同步 `SynchronousTaskEngine` 替换为可切换的队列/Worker TaskEngine。
- 增加 Provider 能力注册、超时、重试、熔断、降级与配额占位。

### 工作项

1. 新增 `DoubaoProviderAdapter`、`SeedanceProviderAdapter`，实现 `invoke(request) -> ProviderResponse`。
2. Provider 注册表增加 `capabilities`、`health`、`quota`、`timeout_ms`、`retry_policy`。
3. 新增 `QueueTaskEngine`、Worker 入口和任务状态轮询/回调接口；V1 `task_run` 字段保持兼容。
4. Provider 失败映射到统一 `failure_modes` / `retry_action`，不改变响应外层结构。
5. 增加 Mock/Contract 兼容测试：Provider 替换后仍保持 `ProviderRequest`、`ProviderResponse` 字段不变。

V2-1 当前实现补充：

- `QueueTaskEngine` 为进程内队列/Worker 回退，外部依赖缺失时不需要启动额外服务；`python -m app.worker` 可作为独立 Worker 入口。
- 任务状态使用 `pending / queued / running / polling / success / partial / failed / timeout / canceled`。
- `/api/v1/provider-callbacks/{provider}` 提供回调入口；重复 `provider + event_id` 不重复落库；`X-Provider-Signature` 为占位签名校验，密钥只从环境变量读取。
- 回调幂等落库到 `provider_callback_receipt`，唯一键为 `(provider, event_id)`。
- `/api/v1/providers` 和 `/api/v1/providers/{provider}/health` 暴露 Provider 描述与 health 占位。

### 验收

- `local` 配置仍可启动、生成、拆解。
- 未配置密钥时使用 Mock，不抛启动错误。
- 异步任务可通过 `GET /api/v1/tasks/{task_id}` 查询状态与结果。

## 4. V2-2 媒体管线 + proven-audit + 对象存储

### 目标

- 在异步 Worker 中实现 PyAV 解码、PDQ 帧哈希、片段级时间偏移匹配。
- 视频指纹主选 `proven-audit`；`viddup` 仅作为可选轻量备选。
- 将视频、帧、音频、关键帧和中间产物切换到 MinIO/S3；本地仍保留 `LocalObjectStore`。
- 视频拆解节点统一按 `preprocess → scene_detect → keyframe → ocr / visual_caption / asr → summarize_entity → embedding → recursive/rerun` 编排；每个节点保持 Mock 与真实实现同接口。

### 节点后端与回退

| 节点 | V1 Mock 回退 | V2 真实实现 | 配置开关 | 执行与降级 |
|---|---|---|---|---|
| 预处理 | 本地元数据占位 | FFmpeg / PyAV | `MEMORY_GATEWAY_PREPROCESS_BACKEND=mock\|pyav` | 异步 Worker；失败回退 Mock |
| 场景镜头切分 | 确定性 Mock 场景 | PySceneDetect（默认）/ TransNetV2 | `MEMORY_GATEWAY_SCENE_BACKEND=mock\|pyscenedetect\|transnetv2` | 异步 Worker；失败回退 Mock |
| 关键帧 | 本地 JSON 占位 | 规则采样 + 清晰度筛选 | `MEMORY_GATEWAY_KEYFRAME_BACKEND=mock\|heuristic\|learned` | 异步 Worker；失败回退 Mock |
| OCR | 确定性 Mock 文本 | PaddleOCR / HunyuanOCR | `MEMORY_GATEWAY_OCR_BACKEND=mock\|paddleocr\|hunyuanocr` | 异步 Worker；失败回退 Mock |
| ASR | 确定性 Mock 语音文本 | faster-whisper / Qwen3-ASR | `MEMORY_GATEWAY_ASR_BACKEND=mock\|faster_whisper\|qwen3_asr` | 异步 Worker；失败回退 Mock |
| 视觉描述 | 复用镜头描述占位 | 豆包视觉 / Qwen-VL / WeMM | `MEMORY_GATEWAY_CAPTION_BACKEND=mock\|doubao_vision\|qwen_vl\|wemm` | 异步 Worker；失败回退 Mock |
| 摘要/实体 | 规则合并 + 实体抽取 | LLM API + 结构化 Prompt / Schema / 校验 | `MEMORY_GATEWAY_SUMMARY_BACKEND=mock\|llm` | 异步 Worker；失败回退 Mock |
| Embedding | 本地确定性向量 | Qwen3-VL-Embedding / CLIP | `MEMORY_GATEWAY_EMBEDDING_BACKEND=mock\|qwen3_vl\|clip` | 异步 Worker；失败回退 Mock |
| 视频指纹去重 | `ProvenaAuditFingerprinter` 占位 | `proven-audit` | `MEMORY_GATEWAY_VIDEO_FINGERPRINTER=mock\|provena_audit` | 异步 Worker；失败回退 Mock |

默认全部为 `mock`：不安装 PySceneDetect、PaddleOCR、faster-whisper、Qwen/VLM 等重依赖，不配置密钥也可启动并跑通 V1 闭环。

### 工作项

1. `ProvenaAuditFingerprinter` 替换当前 Mock 实现，输入输出保持 `VideoFingerprinter.fingerprint/compare` 与兼容的 `detect_segment_matches`。
2. 媒体 Worker 执行：文件 SHA256 → PyAV 解码 → 低方差帧过滤 → PDQ 帧哈希 → 片段级时间偏移匹配。
3. 去重顺序固定：文件 SHA256 → proven-audit 片段检测 → 文本精确/近重复 → 向量语义。
4. `dedup_relation` 写入 `time_offset_ms`、`source_segment_range`、`target_segment_range`、`decision`；灰区进入 `suspected_duplicate` 审核队列。
5. 未配置具体节点 backend、依赖缺失、凭据缺失或初始化失败时继续用对应 Mock；默认全部 `mock`，路径不变。
6. 节点后端由 `app/infrastructure/media/` 工厂按配置选择；业务代码不散落 `if mock`，真实适配器初始化失败时显式降级到同接口 Mock。

V2-2 当前实现补充：`app/infrastructure/media/adapters.py` 提供懒加载适配器，组合根 `app/media_factory.py` 选择节点；`app/infrastructure/media/fingerprint.py` 提供 proven-audit 风格的 PyAV + PDQ + 片段匹配适配器。所有真实节点只在 `MEMORY_GATEWAY_TASK_ENGINE=queue` 的 Worker 路径尝试；同步默认路径使用 Mock。降级事件写入节点输出、任务输出 `media_degradations` 和审计；任务状态为 `partial`。

### 验收

- 相同/近似视频能产生 `dedup_level=video_segment` 的关系与时间偏移。
- 媒体 Worker 不阻塞生成主请求。
- 本地对象存储与 MinIO/S3 可切换，API 字段不变。

## 5. V2-3 PostgreSQL/pgvector + Mem0 + Redis

### 目标

- PostgreSQL 承载元数据、任务、审计、记忆与去重关系；V1 SQLite 保留为本地回退。
- pgvector 作为**可选**生产向量后端（需 `MEMORY_GATEWAY_DB_URL` 指向 PostgreSQL 且 `MEMORY_GATEWAY_VECTOR_BACKEND=pgvector`），与 PostgreSQL 同库；默认仍为 `MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`。Qdrant 仅在规模/过滤性能成为瓶颈时可选启用，非默认依赖。
- Mem0 作为 `MemoryBackend` 实现；本地 `LocalMemoryBackend` 继续可用。
- Redis 用于工作记忆、短期会话、幂等键和轻量队列。

### 边界说明：Mem0Backend 与 VectorStore

- `Mem0Backend` 负责记忆抽取、更新与冲突判断，保持 `MemoryBackend.add/search/get/update/delete` 五方法不变。
- 向量索引统一由 `VectorStore` / pgvector 承载；配置 Mem0 使用外部 pgvector 或关闭其内置向量库，避免双份向量存储。
- `MemoryService` 召回只走一个入口，禁止 Mem0 与 `VectorStore` 双写或双读合并导致语义不一致。

### 工作项

1. 新增 PostgreSQL Repository/迁移适配，不改 V1 表语义；新增字段只允许可空或默认值。
2. 新增 `PgVectorStore`，实现 `upsert/search/filter_search/delete`。
3. 新增 `Mem0Backend` 真实客户端，保持 `add/search/get/update/delete` 五方法；本地回退仍默认。
4. 接入 Redis 缓存与幂等辅助；不可用时自动回退内存/本地。
5. 配置密钥全部来自环境变量，不写入数据库。

### 验收

- `MEMORY_GATEWAY_MEMORY_BACKEND=local` / `sqlite` 仍本地跑通。
- 切换 `mem0` / `pgvector` 后 API 响应结构不变。
- 数据库迁移可向前兼容，既有 V1 数据可读。

V2-3 当前实现补充：

- 配置默认值保持 `MEMORY_GATEWAY_MEMORY_BACKEND=local`、`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`、`MEMORY_GATEWAY_OBJECT_STORE=local`；`MEMORY_GATEWAY_DB_URL`、`REDIS_URL`、`MEM0_BASE_URL`、`MEM0_API_KEY`、`MINIO_*`、`S3_*` 均为可选。
- `app/infrastructure/persistence/postgres.py` 提供 `PostgresDatabase`，在持久层内部把现有 V1 SQL 的 `?` 占位符、`INSERT OR IGNORE/REPLACE`、`datetime('now')`、`rowid` 与 PostgreSQL 保留字表名 `user` 转换为 PostgreSQL 语义；业务仓储/服务不需要改 SQL。
- `migrations/001_v2_3_postgres.sql` 提供核心表 DDL，`migrations/002_v2_3_pgvector.sql` 提供 pgvector 扩展与向量列；新增列均为可空或带默认值，不删除/重命名 V1 字段。
- `PgVectorStore` 使用 `vector_index.embedding vector(96)`；`filter_search` 支持 `tenant_id` / `user_id` / `project_id` / `canvas_id` / `memory_type` 与 `time_range`（`created_at` / `updated_at`，支持 `{"start","end"}` 或二元数组）。
- `Mem0Backend` 通过 `MEM0_BASE_URL` + `MEM0_API_KEY` 调用 Mem0 管理接口；本地 `MemoryStore` 保留权威元数据，`search` 固定走共享 `VectorStore`，不读取 Mem0 内置向量索引。未配置、依赖缺失或调用失败时使用 `LocalMemoryBackend` 并把 `degraded`/`degradation_reason` 写入状态与审计。
- `build_cache` 在 `REDIS_URL` 配置且可用时返回 `RedisCache`，不可用/依赖缺失时返回内存缓存并标记降级；缓存接口同时提供 TTL、JSON、计数与轻量队列方法，`VideoService` 使用其做幂等键辅助。
- `MinioObjectStore` / `S3ObjectStore` 使用可选 `boto3`，`FallbackObjectStore` 在对象存储调用失败时回退 `LocalObjectStore` 并标记降级。
- 降级状态不包含连接串或密钥，`GET /health` 的 `backends` 字段及 `audit_log` 的 `backend.degraded` 事件仅记录组件、requested/effective 与脱敏原因。
- 可选安装：`pip install -e ".[v2_3]"`；未安装可选依赖时默认 local 路径不受影响。

## 6. V2-4 Ayase 指标层 + 基础安全/可观测

### 目标

- 接入 Ayase 风格基础指标计算层，但保留 V1 的 Evaluator 接口和 `QualityResult` 输出。
- FastGate 每次必跑；DeepJudge 在可疑/失败/重点任务异步或抽样执行。
- 补齐安全、审计、指标、链路与配置可观测。

### 工作项

1. 新增 Ayase 指标适配器：视觉、时序、音频、感知、安全基础指标。
2. 保留 `TextEvaluator` / `ImageEvaluator` / `AudioEvaluator` / `VideoEvaluator` / `SubtitleEvaluator` / `CrossModalEvaluator` / `DecompositionEvaluator` 输出字段。
3. FastGate：规则、关键词、时间轴、负面约束、向量相似、Ayase 基础指标。
4. DeepJudge：Text LLM Judge、VLM Judge、跨模态一致性；异步/抽样，不阻塞主链路。
5. 增加 OpenTelemetry/metrics、Provider/Worker 成本、延迟、失败率、审核指标；审计继续写 `audit_log`。

### 验收

- V1 `QualityGate.evaluate` 的字段保持稳定：`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`。
- DeepJudge 不可用时可自动降级到 FastGate，不改变响应外层结构。
- 敏感/违规内容经过拦截、审计和人工复核状态流转。

### V2-4 当前实现补充

- 新增配置（默认全部为 rule/mock；DeepJudge 默认 off，不改变 V1 选项行为）：

  ```text
  MEMORY_GATEWAY_QUALITY_BACKEND=rule | ayase
  MEMORY_GATEWAY_QUALITY_JUDGE=mock | llm
  MEMORY_GATEWAY_VLM_JUDGE=mock | vlm
  MEMORY_GATEWAY_FAST_GATE_ENABLED=true
  MEMORY_GATEWAY_DEEP_JUDGE_MODE=off | suspect_or_fail | sampled | always
  MEMORY_GATEWAY_DEEP_JUDGE_SAMPLE_RATE=0.1
  LLM_JUDGE_API_KEY=  LLM_JUDGE_BASE_URL=
  VLM_JUDGE_API_KEY=  VLM_JUDGE_BASE_URL=
  ```

- 分层门禁：`FastGate`（默认每次必跑）在 `QualityResult.details.fast_gate` 输出文本格式/长度、关键词覆盖、负面约束、ASR-字幕-音画时间轴对齐（读取 `quality_metrics`）、向量/Embedding 相似度（`embed_fn` 或 `embedding_similarity`）以及 Ayase 基础指标（可用时）。`QualityResult.details.deep_judge` 输出 DeepJudge 是否触发/执行、各 Judge 结论、`degraded`、`fallback` 与原因；`details.safety`、`details.degraded` 同步暴露安全与降级状态。`QualityGate.evaluate` 的 9 个既有输出字段、三个门禁作用点和 `quality_evaluation` 持久化保持不变。
- DeepJudge 模式：`off`（默认）、`suspect_or_fail`（仅可疑/失败触发）、`sampled`（按 `MEMORY_GATEWAY_DEEP_JUDGE_SAMPLE_RATE` 抽样）、`always`；`options.deep_judge=true` / `options.priority=high|critical` 或 provider metadata `deep_judge_requested=true` 视为重点任务。触发后依次调用 Text LLM Judge（指令遵循/幻觉/跑题）、VLM Judge（文→图/文→视频/角色/风格/首尾帧一致性）、跨模态一致性综合评分。V2-4 默认使用 `MockTextJudge` / `MockVLMJudge` / `MockCrossModalJudge`；真实 Judge 依赖 `openai` 可选包懒加载，缺依赖/缺密钥/初始化或调用失败一律回退 FastGate，不外抛异常、不改变响应外层结构。
- Ayase 指标层：`app/infrastructure/quality/ayase_adapter.py` 的 `AyaseMetricsAdapter` 延迟 import 可选 `ayase` / `ayase_metrics`（`analyze(payload)` 或 `compute_metrics(payload)`），覆盖视觉（清晰度/模糊/黑帧/冻结/伪影）、时序（帧间一致性/闪烁/连续性）、音频（静音/削波/响度/时长对齐/ASR 置信度）与安全（NSFW/敏感/toxicity）基础项。`MEMORY_GATEWAY_QUALITY_BACKEND=ayase` 且依赖缺失或执行失败时回退 `rule_metric_groups` 结果，并在 `fast_gate.degraded`、`degradation_reason`、`/health` 的 `backends.quality_backend` 与 `audit_log`（`backend.degraded` / `quality.backend.degraded`）显式记录；不会伪造成功。
- 安全基础占位：`app/domain/policies/safety.py` 提供敏感词/越狱注入规则与 PII 检测（email/phone/id_card/bank_card/secret）和脱敏文本；输入预检、生成后输出、拆解产物入记忆前与 `write_evaluate` 都接入。原有 `system` / `harness` / `enhanced_prompt` 禁止回灌、灰区 quarantine、`write_evaluate` 的既有必需字段保持不变；命中只向 audit 写分类与计数，不记录完整敏感原文或密钥。
- 人工审核：`fail` / `suspect` 继续令 `human_review_required=true`；`suspected_duplicate` 新增 `DedupDecision.human_review_required` 与 `dedup_relation.human_review_required`（默认 0，复核后清零）。新增只读 `GET /api/v1/quality/reviews`（可按 `tenant_id`、`kind`、`limit` 查询质量门禁、疑似重复与隔离候选）。
- 可观测与成本：`app/observability/logging.py` 输出带 `trace_id` 的 JSON 结构化日志；`app/observability/metrics.py` 提供进程内指标，覆盖任务耗时/成功率、质量门禁 pass/suspect/fail、去重率、降级次数、Provider 调用/延迟、安全计数与成本占位。新增 `GET /metrics`，`/health` 同时内嵌 `metrics`，`/health.backends` 增加 `quality_backend` / `quality_judge` / `vlm_judge` / `deep_judge` 状态。生成响应新增可选 `cost_placeholder`（provider/worker 占位）并随 `task_run.output_json`、`generation_task.result_json` 写入；`provider_telemetry` 增加 `worker_cost_placeholder` / `total_cost_placeholder`；视频结果同样带 `cost_placeholder`。
- 数据库兼容：SQLite 新库与既有库通过 `_ensure_columns` 增量添加 `dedup_relation.human_review_required`；PostgreSQL 使用 `migrations/003_v2_4_quality_review.sql`（`ADD COLUMN IF NOT EXISTS`）。可选安装：`pip install -e ".[v2_4]"`（`openai`，仅真实 Judge 使用）；Ayase 可选包按部署提供，未安装时降级。
- V2-4 测试位于 `tests/unit/test_v2_4_quality.py` 与 `tests/integration/test_v2_4_safety_observability.py`，覆盖 Ayase 缺失/运行时降级、FastGate 必跑、DeepJudge 模式/失败回退、安全/PII、审核队列、指标/成本、结构化日志 trace_id 与网络隔离。


## 7. 契约与回滚

- V2 任何阶段都必须通过 `memory-gateway/tests/contract/` 的 V1 契约测试。
- V2-1～V2-4 每个阶段合入前必须运行 `tests/contract/`，且默认 local/mock 路径的 `demo_flows.py` 必须通过。
- API 路径、请求字段和响应必需键变更视为 breaking change，禁止在本阶段合入。
- 新增配置项必须有默认值；新增数据库字段必须为空或提供默认值。
- 任一 V2 后端初始化失败时，回退到 local/mock 并显式记录 `degraded` 状态，不返回伪造成功。
- Provider/媒体/质量 Judge 的密钥不得进入 `product_harness_profile`、`memory_item`、`audit_log.detail` 或任何数据库表。

## 8. 阶段交付清单

| 阶段 | 交付物 | 默认回退 |
|---|---|---|
| V2-1 | Provider Adapter、QueueTaskEngine、Worker、Provider 配置 | Mock + synchronous |
| V2-2 | PyAV/PDQ proven-audit Worker、对象存储适配 | Mock fingerprinter + LocalObjectStore |
| V2-3 | PostgreSQL/pgvector、Mem0Backend、Redis、迁移 | SQLite + LocalMemoryBackend + SqliteVectorStore |
| V2-4 | Ayase 指标适配、DeepJudge、安全与可观测 | 规则/Mock Evaluator |

## 9. 目录落位

```text
app/
├─ api/v1/                       # 路径与协议转换；V2 不新增 breaking 路径
├─ application/
│  ├─ orchestration/             # 生成/视频用例、任务状态、回调
│  ├─ prompt/                    # Prompt 解析、增强、Harness、校验、映射
│  ├─ video/                     # 拆解管线、节点、递归计划
│  ├─ memory/                    # 记忆服务、准入与治理
│  ├─ dedup/                     # 去重编排
│  ├─ quality/                   # 质量门禁
│  └─ response/                  # 响应后处理
├─ domain/{models,enums,errors,policies,ports}/
├─ infrastructure/
│  ├─ persistence/               # PostgreSQL/SQLite 仓储
│  ├─ vector/                    # pgvector / SQLite / JSON
│  ├─ memory/                    # LocalMemoryBackend / Mem0Backend
│  ├─ providers/                 # Mock / 豆包 / Seedance
│  ├─ tasks/                     # synchronous / queue
│  ├─ media/                     # PyAV、PySceneDetect、PaddleOCR、ASR、VLM 等节点适配器
│  ├─ dedup/                     # 自研文本去重 / proven-audit 适配器
│  ├─ quality/                   # Ayase / Judge 适配器
│  └─ storage/                   # LocalObjectStore / MinIO / S3
├─ config/settings.py
├─ observability/
└─ container.py                  # V2 适配器由组合根按配置选择
```

V2 只把真实实现放入 `infrastructure/`，`application/` 继续依赖 `domain/ports`；迁移不得改变 API 路径与响应必需字段。
