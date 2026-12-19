# heart 契约冻结清单（V1 基线 + V2–V5 可选增量）

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 项目：heart
>
> 状态：**现行契约冻结（只增不改）**——包含 V1 基线契约与 V2-1～V5-4 全部可选增量；V5-2 无 API 增量，V5-3 追加第 18 节 durable 执行增量，V5-4 追加第 19 节只读诊断增量。
>
> 规范关系：行为真相源见 openspec/specs/heart/；工程标准见 [engineering-standards.md](../../docs/engineering-standards.md)；总体架构见 [architecture-overview.md](architecture-overview.md)；[v2-design.md](v2-design.md) / [v3-design.md](v3-design.md) / [v4-design.md](v4-design.md) 为历史演进设计记录（当前行为以 openspec/specs 与本契约清单为准）。
>
> 原则：不改变 V1 主链路、API 响应结构和默认本地可运行能力；后端替换必须保持既有字段语义。新增字段只允许可选、向后兼容的形式。**契约按行为/字段冻结，不按文件路径冻结。**

## 1. 兼容性规则

1. `/api/v1/*` 既有路径、HTTP 方法、请求字段和响应字段不得删除、重命名或改变类型。
2. 新增字段必须是可选的；客户端必须容忍响应中出现新增字段。
3. `ProviderRequest` 继续禁止携带 `raw_prompt`；真实 Provider 也必须调用增强并经 Harness 后的 Prompt。
4. 本地默认路径仍为 SQLite + 本地对象存储 + `SqliteVectorStore` + `MockProvider`。
5. 契约测试位于 `tests/contract/`，替换后端前必须全部通过。
6. 契约按 API 路径、请求/响应字段和组件行为冻结，不按文件路径冻结；目录整理不改变契约。

## 2. HTTP API 契约

### 2.1 通用错误结构

网关业务错误统一返回：

```json
{
  "error": {
    "code": "validation_error",
    "message": "human readable message",
    "details": {}
  }
}
```

常见 HTTP 状态：`400`、`404`、`409`、`422`、`500`。

FastAPI 默认 422 校验错误在 V1 可能返回 `detail` 结构；V2 如需统一包装，必须兼容保留 `detail` 字段，不破坏既有调用方。

### 2.2 路径总表

| 方法 | 路径 | 请求模型 | 说明 |
|---|---|---|---|
| POST | `/api/v1/generation/tasks` | `GenerationTaskRequest` | 创建生成任务 |
| POST | `/api/v1/videos` | `VideoCreateRequest` | 创建视频源 |
| POST | `/api/v1/decompose-tasks` | `DecomposeTaskRequest` | 创建拆解任务 |
| GET | `/api/v1/tasks/{task_id}` | path | 查询任务与结果 |
| GET | `/api/v1/tasks/{task_id}/audit` | path | 查询任务审计事件 |
| GET | `/api/v1/videos/{video_id}/segments` | path | 查询视频片段、产物、关联记忆 |
| POST | `/api/v1/memory/search` | `MemorySearchRequest` | 记忆检索/召回 |
| POST | `/api/v1/memory/write` | `MemoryWriteRequest` | 写入门禁、治理、去重后写入 |
| GET | `/api/v1/memory/{memory_id}` | path | 查询记忆 |
| GET | `/api/v1/memory/{memory_id}/lineage` | path | 查询记忆血缘 |
| PATCH | `/api/v1/memory/{memory_id}` | `MemoryUpdateRequest` | 版本更新/合并 |
| DELETE | `/api/v1/memory/{memory_id}` | path | 软遗忘 |
| GET | `/api/v1/memory/metrics/summary` | query `tenant_id` | 记忆指标 |
| GET | `/api/v1/memory/candidates` | query `tenant_id/status/limit` | 查询隔离候选 |
| POST | `/api/v1/memory/candidates/{candidate_id}/promote` | path | 晋升候选记忆 |
| POST | `/api/v1/memory/revoke` | `MemoryRevokeRequest` | 按 task_id/batch_id 撤销写入 |
| POST | `/api/v1/dedup/review` | `DedupReviewRequest` | 人工复核去重关系 |
| POST | `/api/v1/memory/feedback` | `MemoryFeedbackRequest` | 记忆反馈 |

V2-1 可选增量路径（不影响 V1 路径）：`GET /api/v1/providers`、`GET /api/v1/providers/{provider}/health`、`POST /api/v1/provider-callbacks/{provider}`。

### 2.3 V2-1～V5-4 可选端点登记索引

| 版本 | 新增/可选端点组 | 详细登记 |
|---|---|---|
| V2-1 | providers / provider health / provider callbacks | §2.2 尾注 |
| V2-2、V2-3 | 不新增 `/api/v1/*` 路径；仅配置与可选后端切换（见 v2-design.md） | §8（V2-3） |
| V2-4 | quality reviews（只读审核队列 `GET /api/v1/quality/reviews`）；`/health`、`/metrics` 非 /api/v1 诊断 | §9 |
| V3-2 | models registry、harness profiles（list/compare/get/create/activate/rollback）、quota usage | §10 |
| V3-3 | video/task version-tree、task diff | §11 |
| V3-4 | eval offline-runs（POST/GET/list/compare）、eval shadow、calibration suggestions/apply、quality reviews（POST /reviews、/{item_id}/decision、/{item_id}、/actions） | §12 |
| V4-1 | tenants usage、billing summary、billing costs、api-keys（list/create/delete/rotate） | §13 |
| V4-2 | events、events/dlq、dlq replay、events/flush、webhooks subscriptions/deliveries、canvas task-status | §14 |
| V4-3 | compliance deletion-requests、retention/run、provenance、virus-scan、stream/scan | §15 |
| V4-4 | policies（list/get/validate/activate/rollback）、storage tiering（run/status）、knowledge-graph（entities/relations/search） | §16 |
| V5-1 | tasks/{task_id}/cancel；generation 可选 `Idempotency-Key` 请求头（不新增路径） | §17 |
| V5-2 | 不新增 `/api/v1/*` 路径；仅生产配置 preflight、PG 迁移 CLI 与验收 | 单独变更记录 |
| V5-3 | 不新增 `/api/v1/*` 路径；`decompose-tasks` 支持 `task_engine=durable` 执行模式（`result.execution_mode=durable`） | §18 |
| V5-4 | 不新增 `/api/v1/*` 路径；`/metrics?format=prometheus`、`/alerts` 为只读诊断面 | §19 |

说明：上表为索引，具体请求/响应/默认值与权限以各节正文为准；`/health`、`/metrics` 及 `/docs` 不是 `/api/v1/*` 契约，但属于只读诊断面。

## 3. API 请求模型

### 3.1 GenerationTaskRequest

字段：`tenant_id`、`user_id`、`project_id`、`canvas_id`、`raw_prompt`、`product`、`model`、`duration_ms`、`aspect_ratio`、`audio`、`subtitles`、`references`、`options`。

- `raw_prompt` 必填，最长 20,000 字符。
- 默认租户/用户：`tenant_demo` / `user_demo`。
- `options` 可携带 `simulation_mode=quality_fail` 进行失败路径演示。

### 3.2 VideoCreateRequest

字段：`tenant_id`、`user_id`、`uri`、`filename`、`mime_type`、`size_bytes`、`metadata`。

### 3.3 DecomposeTaskRequest

字段：`tenant_id`、`user_id`、`video_id`、`parent_task_id`、`depth`、`pipeline_version`、`scope_json`、`trigger_type`、`idempotency_key`、`rerun`、`options`。

- `trigger_type`：`initial` / `rerun` / `incremental` / `manual` / `recursive`。
- `options.recursive=true` 时支持递归子任务；`options.max_depth` 控制递归深度。

### 3.4 记忆相关请求

| 模型 | 字段 |
|---|---|
| `MemorySearchRequest` | `tenant_id`、`user_id`、`query`、`project_id`、`canvas_id`、`scope`、`memory_types`、`top_k` |
| `MemoryWriteRequest` | `tenant_id`、`user_id`、`project_id`、`canvas_id`、`memory_type`、`scope`、`title`、`content`、`metadata`、`source_type`、`source_id`、`file_sha256` |
| `MemoryUpdateRequest` | `content`、`tenant_id` |
| `MemoryRevokeRequest` | `tenant_id`、`task_id`、`batch_id` |
| `DedupReviewRequest` | `relation_id`、`decision`（`keep` / `duplicate`）、`note` |
| `MemoryFeedbackRequest` | `tenant_id`、`user_id`、`task_id`、`memory_id`、`feedback`（`adopted` / `corrected` / `rejected`）、`detail` |

## 4. API 响应模型

> 当前 FastAPI 请求模型由 OpenAPI 暴露；响应 JSON 以本清单为规范，后续不得删除既有键。

### 4.1 POST /api/v1/generation/tasks

顶层字段：`task_id`、`trace_id`、`status`、`enhanced_prompt`、`memory_refs`、`quality_result`、`result`、`harness`、`provider_input`、`precheck`、`memory_write`。

- `status`：`succeeded`、`succeeded_with_suspect`、`failed_quality_gate`。
- `quality_result`：见 5.5；失败时追加 `retry_policy`（位于顶层）。
- `enhanced_prompt`：`subject`、`scene`、`action`、`camera`、`style`、`lighting`、`duration_ms`、`aspect_ratio`、`audio`、`subtitles`、`references`、`negative_constraints`、`memory_refs`、`enhanced`、`enhancement_notes`；不返回 `raw_prompt`。
- `memory_refs`：`MemoryRef[]`。
- `result`：`content`、`artifact_uri`、`provider`、`model_version`、`citations`。
- `harness`：`version`、`model_version`、`params`。
- `provider_input`：`prompt_sha256`、`prompt_preview`、`raw_prompt_passthrough`（固定为 `false`）。
- `precheck`：`QualityResult`。
- `memory_write`：`written`、`memory_id`、`candidate_id`、`decision`、`dedup_decision`、`dedup_relation_id`。
- V2-1 可选增量字段：顶层 `provider_telemetry`（provider/model/latency_ms/cost_placeholder/degraded）；`result.provider_degraded`、`result.provider_status`。V1 local/mock 默认不依赖这些字段。

### 4.2 POST /api/v1/videos

字段：`video_id`、`tenant_id`、`user_id`、`uri`、`filename`、`sha256`、`size_bytes`、`video_fingerprint`、`duplicate_of_video_id`、`status`。

`video_fingerprint`：`phash`、`pdq_hash`、`frame_count`、`low_variance_frames`、`duration_ms`、`frames`、`segments`、`placeholder`；V2-2 可选增量字段 `backend`、`requested_backend`、`degraded`、`degradation_reason`。

### 4.3 POST /api/v1/decompose-tasks

顶层字段：`task_id`、`status`、`parent_task_id`、`depth`、`pipeline_version`、`trigger_type`、`idempotent_replay`、`result`。

`result`：`task_id`、`video_id`、`status`、`counts`、`segments_preview`、`artifacts_preview`、`recursive_plan`、`pipeline_version`、`depth`、`parent_task_id`、`quality_summary`、`memory_duplicates_detail`、`run_id`、`scope`；递归执行时追加 `child_task_ids`。

V2-2 可选增量字段：`result.status` 可为 `partial`，并追加 `result.media_degraded`、`result.media_degradations`；既有必需字段保持。

`counts`：`segments`、`artifacts`、`memory_written`、`memory_duplicates`、`memory_skipped`、`quality_gate_failed`、`quality_gate_suspect`、`quality_gate_passed`、`quality_failed`、`quality_suspect`、`scenes`、`shots`。

> V2-1 `MEMORY_GATEWAY_TASK_ENGINE=queue` 为可选模式：首次响应仍保留 `result` 及其既有必需键，`status` 可为 `queued`；后续通过 `GET /api/v1/tasks/{task_id}` 查询。V5-3 追加可选 `MEMORY_GATEWAY_TASK_ENGINE=durable`：同样返回 `status=queued`，`result.execution_mode=durable`；默认 `synchronous` 与旧 `queue` 行为不变。

### 4.4 GET /api/v1/tasks/{task_id}

字段：`task_id`、`task_type`、`status`、`parent_task_id`、`depth`、`pipeline_version`、`trigger_type`、`idempotency_key`、`trace_id`、`created_at`、`started_at`、`finished_at`、`error`、`output`、`generation`（生成任务可选）、`children`、`lineage`、`segment_count`（视频任务可选）。

`children[]`：`task_id`、`status`、`parent_task_id`、`depth`、`pipeline_version`、`trigger_type`。

`generation`（存在时）：`task_id`、`tenant_id`、`user_id`、`project_id`、`canvas_id`、`raw_prompt`、`enhanced_prompt`、`memory_refs`、`harness_profile_id`、`harness_version`、`model_version`、`provider`、`quality_result`、`result`、`status`、`created_at`。`raw_prompt` 仅用于任务审计/回放展示，严禁进入 `ProviderRequest`；按租户/权限返回，必要时可脱敏。

### 4.5 GET /api/v1/tasks/{task_id}/audit

字段：`task_id`、`trace_id`、`events`。

`events[]`：`id`、`tenant_id`、`user_id`、`trace_id`、`action`、`resource_type`、`resource_id`、`status`、`detail`、`created_at`。

### 4.6 GET /api/v1/videos/{video_id}/segments

字段：`video_id`、`video`、`count`、`segments`。

`segments[]`：`id`、`tenant_id`、`video_id`、`task_id`、`parent_segment_id`、`segment_type`、`sequence`、`start_ms`、`end_ms`、`text`、`summary`、`entities`、`asr_text`、`ocr_text`、`quality_score`、`status`、`embedding_preview`、`metadata`、`artifacts`、`memory_items`、`created_at`。

`artifacts[]`：`id`、`tenant_id`、`task_id`、`video_id`、`segment_id`、`artifact_type`、`uri`、`sha256`、`size_bytes`、`metadata`、`created_at`。

`memory_items[]`：`id`、`memory_type`、`status`、`duplicate_of_memory_id`、`similarity`、`importance`、`ttl_at`。

### 4.7 记忆相关响应

`POST /memory/search`：`query`、`count`、`memory_refs`、`items`（两者均为 `MemoryRef[]`，`items` 额外保留完整引用）。

`POST /memory/write`：`written`、`memory`、`evaluation`、`filter`、`clean`、`quality_score`、`dedup`、`skipped_reason`、`candidate`、`admission`。

`GET /memory/{id}` / `PATCH` / `DELETE`：返回 `MemoryItem`；`DELETE` 返回 `status=forgotten` 的软遗忘记录。

`GET /memory/{id}/lineage`：`memory_id`、`memory`、`lineage[]`。

`MemoryRef`：`memory_id`、`memory_type`、`content`、`score`、`importance`、`project_id`、`canvas_id`、`title`、`lineage`。

`MemoryItem`：`id`、`tenant_id`、`user_id`、`project_id`、`canvas_id`、`memory_type`、`scope`、`title`、`content`、`content_hash`、`keywords`、`embedding`、`importance`、`quality_score`、`ttl_at`、`status`、`version`、`parent_memory_id`、`source_type`、`source_id`、`duplicate_of_memory_id`、`similarity`、`metadata`、`batch_id`、`valid_time`、`transaction_time`、`superseded_by`、`created_at`、`updated_at`、`last_accessed_at`、`access_count`。

`MemoryWriteEvaluation`：见 5.6。

`DedupDecision`：`decision`、`level`、`similarity`、`candidate_type`、`candidate_id`、`duplicate_of_memory_id`、`relation_id`、`reasons`。

`Candidate`（隔离区）：`id`、`status`、`decision`、`memory_type`、`scope`、`content`、`confidence`、`pollution_risk`、`ttl_at`、`source_type`、`source_id`、`batch_id`、`reason`、`created_at`。

`GET /memory/metrics/summary`：`tenant_id`、`write_attempts`、`write_rejection_rate`、`quarantine_promotion_rate`、`conflict_rate`、`user_deletion_rate`、`counts`。

`counts`：`rejects`、`candidates`、`promoted`、`conflicts`、`memories`、`forgotten`。

`POST /memory/revoke`：`revoked_memory_count`、`task_id`、`batch_id`。

`POST /memory/feedback`：`feedback_id`、`task_id`、`feedback`、`memory_id`、`memory_ids`、`adjustment`、`delta`、`adjustments`、`adjusted_count`、`count`、`memory_count`、`updated`。

`POST /dedup/review`：返回 `dedup_relation` 行，字段见第 6 节。

## 5. 内部组件契约

### 5.1 ProviderAdapter / ProviderRequest

`ProviderAdapter.invoke(self, request: ProviderRequest) -> ProviderResponse`。

`ProviderRequest` 固定字段：`task_id`、`trace_id`、`provider`、`model`、`prompt`、`params`、`metadata`；`extra="forbid"`；**不存在 `raw_prompt` 字段**。

`ProviderResponse` 固定字段：`content`、`artifact_uri`、`provider`、`model_version`、`metadata`。

### 5.2 MemoryBackend 五方法

| 方法 | 输入 | 输出 |
|---|---|---|
| `add(memory)` | `MemoryItem` 或等价 dict | `MemoryItem` |
| `search(query, filters, top_k)` | query、过滤条件、数量 | `MemorySearchHit[]` |
| `get(memory_id)` | memory_id | `MemoryItem \| None` |
| `update(memory_id, content, **fields)` | id、新内容、可选字段 | `MemoryItem` |
| `delete(memory_id)` | memory_id | 软遗忘后的 `MemoryItem` |

### 5.3 VectorStore 四方法

| 方法 | 输入 | 输出 |
|---|---|---|
| `upsert(item_id, text, metadata)` | id、文本、元数据 | `None` |
| `search(query_text, top_k, filters)` | 查询文本、数量、过滤 | `VectorHit[]` |
| `filter_search(filters, top_k)` | 过滤条件、数量 | `VectorHit[]` |
| `delete(item_id)` | id | `None` |

`embed(text)` 是当前实现辅助方法，不替代上述四种契约方法。

### 5.4 TextDeduper

`TextDeduper.compare(left: str, right: str) -> TextDedupResult`。

`TextDedupResult`：`similarity`、`method`、`decision`、`exact`。

`decision`：`duplicate` / `suspected_duplicate` / `unique`。

### 5.5 VideoFingerprinter

必需方法：

- `fingerprint(video_uri, metadata) -> VideoFingerprint`
- `compare(left: VideoFingerprint, right: VideoFingerprint) -> float`

当前 proven-audit 兼容扩展：`detect_segment_matches(query, candidate) -> SegmentMatch[]`。

`VideoFingerprint` 核心字段：`phash`、`pdq_hash`、`frame_count`、`low_variance_frames`、`duration_ms`、`frames`、`segments`、`placeholder`。

`SegmentMatch`：`query_video_id`、`candidate_video_id`、`query_segment_id`、`candidate_segment_id`、`offset_ms`、`similarity`、`method`、`placeholder`。

### 5.6 QualityGate.evaluate 输出

`QualityGate.evaluate(provider_response, prompt_schema, profile) -> QualityResult`。

`QualityResult`：`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`。

- `decision`：`pass` / `suspect` / `fail`。
- `modality_scores`：text / image / audio / video / subtitle / safety / decomposition 等。
- `retry_policy` 位于 `details`，失败响应顶层另带 `retry_policy`。

### 5.7 MemoryService.write_evaluate 输出

`MemoryService.write_evaluate(content, context) -> MemoryWriteEvaluation`。

必需字段：`worth_remembering`、`memory_type`、`scope`、`importance`、`confidence`、`ttl_at`、`source_type`、`pollution_risk`、`decision`。

- `decision`：`accept` / `quarantine` / `reject`。
- 兼容字段：`worthy` 与 `worth_remembering` 同值；`reason`、`suggested_title` 保留。
- `scope`：`session` / `canvas` / `project` / `user`。

## 6. dedup_relation 数据契约

表字段：

| 字段 | 类型/语义 |
|---|---|
| `id` | relation id |
| `tenant_id` | 租户隔离键 |
| `source_type` | memory / artifact / video / video_segment 等 |
| `source_id` | 来源 id |
| `candidate_type` | 候选类型 |
| `candidate_id` | 候选 id |
| `level` | 兼容既有字段：file / text / semantic / video_segment |
| `dedup_level` | 语义别名，至少支持 `video_segment` |
| `similarity` | 0–1 相似度 |
| `time_offset_ms` | 片段级时间偏移，毫秒 |
| `source_segment_range` | 来源片段范围（JSON/text） |
| `target_segment_range` | 目标片段范围（JSON/text） |
| `decision` | `duplicate` / `suspected_duplicate` / `unique` |
| `reviewed_decision` | `keep` / `duplicate` 或空 |
| `review_note` | 人工复核备注 |
| `created_at` / `updated_at` | 时间戳 |

冻结规则：新增字段只允许向后兼容；不物理删除去重记录；保留 `duplicate_of_memory_id` 关联。

## 7. 验收映射

契约测试位于 `tests/contract/`，至少覆盖：

- `/api/v1/*` 路径存在性和请求字段；
- 生成/记忆/视频响应的必需键；
- `ProviderRequest` 无 `raw_prompt`；
- MemoryBackend / VectorStore / TextDeduper / VideoFingerprinter 方法存在；
- QualityGate 与 write_evaluate 输出字段；
- `dedup_relation` 新增兼容字段可查询。

## 8. V2-3 可选后端兼容性（不改变 V1 契约）

- V1 默认路径仍为 `MEMORY_GATEWAY_MEMORY_BACKEND=local`、`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`、`MEMORY_GATEWAY_OBJECT_STORE=local`、`MEMORY_GATEWAY_PROFILE=local`。
- 新增可选配置：`MEMORY_GATEWAY_DB_URL`、`REDIS_URL`、`MEM0_BASE_URL`、`MEM0_API_KEY`、`MINIO_ENDPOINT`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY`、`MINIO_BUCKET`、`S3_ENDPOINT`、`S3_ACCESS_KEY`、`S3_SECRET_KEY`、`S3_BUCKET`、`S3_REGION`、`MEMORY_GATEWAY_VECTOR_DIMENSIONS`、`MEMORY_GATEWAY_DB_CONNECT_TIMEOUT_SECONDS`、`MEMORY_GATEWAY_REDIS_CONNECT_TIMEOUT_MS`。
- 真实后端不可用/未安装/缺密钥时必须回退 local/sqlite 路径；`GET /health` 的新增 `backends`、`degraded` 为可选诊断字段，不属于 `/api/v1/*` 响应契约，也不改变任何既有响应必需字段。
- 密钥与连接串只从环境变量读取；降级原因只记录脱敏后的 reason，不写入 `audit_log.detail`。

## 9. V2-4 指标层/分层门禁可选增量（不改变 V1 契约）

- 默认值不变：`MEMORY_GATEWAY_PROFILE=local`、`MEMORY_GATEWAY_QUALITY_BACKEND=rule`、`MEMORY_GATEWAY_QUALITY_JUDGE=mock`、`MEMORY_GATEWAY_VLM_JUDGE=mock`、`MEMORY_GATEWAY_FAST_GATE_ENABLED=true`、`MEMORY_GATEWAY_DEEP_JUDGE_MODE=off`、`MEMORY_GATEWAY_DEEP_JUDGE_SAMPLE_RATE=0.1`。
- 新增可选配置：`LLM_JUDGE_API_KEY`、`LLM_JUDGE_BASE_URL`、`VLM_JUDGE_API_KEY`、`VLM_JUDGE_BASE_URL`。密钥只从环境变量读取；不得写入数据库、日志或 `audit_log.detail`。
- `QualityGate.evaluate` 的 9 个必需输出字段（`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`）保持不变；`details` 仅为可选增量，新增 `fast_gate`、`deep_judge`、`safety`、`degraded`。
- `/api/v1/generation/tasks` 顶层新增可选 `cost_placeholder`（provider/worker 成本 0 占位）；`provider_telemetry` 仅新增可选 `worker_cost_placeholder`、`total_cost_placeholder`。既有请求字段与响应必需字段不变，`ProviderRequest` 仍无 `raw_prompt` 且 `extra="forbid"`。
- `dedup_relation` 新增可选列 `human_review_required INTEGER NOT NULL DEFAULT 0`（V1/V2-3 既有字段不变）；`DedupDecision` 新增可选字段 `human_review_required`；`write_evaluate` 新增可选字段 `safety_categories`，原有必需字段和既有 decision 语义不变。
- 新增只读内部/可选端点（不修改既有 `/api/v1/*` 路径）：`GET /metrics`、`GET /api/v1/quality/reviews`；`GET /health` 增加 `metrics` 与 `backends` 中的 `quality_backend` / `quality_judge` / `vlm_judge` / `deep_judge` 诊断项。
- Ayase/LLM/VLM Judge 与可选依赖均懒加载；依赖缺失、缺密钥、初始化或执行失败时回退规则/Mock/FastGate，`degraded` 显式记录到 quality `details`、`/health.backends` 与 `audit_log`，不伪造成功。安全拦截/降级事件只记录分类、计数与脱敏原因，不记录完整敏感原文或密钥。

## 10. V3-2 多产品 Harness/模型路由可选增量（不改变 V1 契约）

- 默认值保持全本地：`MEMORY_GATEWAY_PROFILE=local`、`MEMORY_GATEWAY_MODEL_ROUTING_ENABLED=false`、`MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED=false`、`MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED=false`、`MEMORY_GATEWAY_HARNESS_GRAYSCALE_ENABLED=false`；`MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY=quality`、`MEMORY_GATEWAY_CIRCUIT_BREAKER_FAILURE_THRESHOLD=3`、`MEMORY_GATEWAY_CIRCUIT_BREAKER_COOLDOWN_SECONDS=60`、`MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS=86400`。其余可选配置见 `.env.example`。
- 新增可选管理/查询端点（仅追加，不修改既有 `/api/v1/*` 路径）：`GET /api/v1/models/registry`、`GET /api/v1/harness/profiles`、`GET /api/v1/harness/profiles/compare`、`GET /api/v1/harness/profiles/{profile_id}`、`POST /api/v1/harness/profiles`、`POST /api/v1/harness/profiles/{profile_id}/activate`、`POST /api/v1/harness/profiles/{profile_id}/rollback`、`GET /api/v1/quota/usage`。
- `/api/v1/generation/tasks` 及任务查询仅追加可选字段：顶层 `routing`（selected_provider/selected_model/reason/fallbacks/attempts/selection_attempts/degraded 等）、`harness_version`、`harness_selection`、`quota_state`、`degraded`；`provider_telemetry` 追加 `routing_reason`、`route_target_provider`、`route_target_model`、`routing_cost_placeholder`、`routing_degraded`。既有必需字段不变。
- 既有 `ProviderRequest` 字段集合仍为 `task_id/trace_id/provider/model/prompt/params/metadata`，`extra="forbid"`，无 `raw_prompt`；Harness 选择、约束校验、协议映射仍发生在 ProviderRequest 构造之前，原始 Prompt 不得直通上游。
- 数据增量（均向后兼容）：`product_harness_profile` 增加 `model_name/status/scope_type/user_id/rollout_ratio`；`prompt_enhancement_run` 增加 `harness_profile_id/harness_status/selection_json`；`generation_task` 增加 `routing_json/quota_state_json/harness_selection_json`；新增 `model_usage` 表。SQLite 由 `Database.init_schema()` 增量补齐，PostgreSQL 使用 `migrations/005_v3_2_routing_harness.sql`。
- `/health.backends` 增加可选诊断项 `model_registry`、`model_routing`、`circuit_breaker`、`quota`、`harness_selector`；`/health`、`/metrics` 追加可选 `circuit_breaker`（及 health 的 `model_routing`）快照。新增审计动作 `model.route.selected`、`model.route.failed`、`model.route.quota_exceeded`、`provider.circuit.open`、`provider.circuit.closed`、`harness.selection.degraded`、`harness.profile.*`；detail 不含密钥。
- 熔断 open/缺失真实模型/配额超限时显式 degraded 或返回明确 `provider_unavailable`(503)/`quota_exceeded`(429)，不伪造成功。标为 `deprecated` 的 `QualityGate.evaluate`、`write_evaluate` 必需字段与 `dedup_relation` 既有字段均未修改。

## 11. V3-3 反复拆解/语义去重/SemanticJudge/自动重试可选增量（不改变 V1 契约）

- 默认值保持本地 mock/规则：`MEMORY_GATEWAY_RECURSIVE_DECOMPOSE_ENABLED=true`、`MEMORY_GATEWAY_INCREMENTAL_DECOMPOSE_ENABLED=true`、`MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED=true`、`MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND=mock`、`MEMORY_GATEWAY_AUTO_RETRY_ENABLED=false`、`MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS=2`、`MEMORY_GATEWAY_FAILURE_MODE_LIBRARY_PATH=`；可选 `SEMANTIC_JUDGE_API_KEY`/`SEMANTIC_JUDGE_BASE_URL`/`SEMANTIC_JUDGE_MODEL` 仅从环境变量读取，不入库/日志/audit_log.detail。
- 新增可选查询端点（仅追加）：`GET /api/v1/videos/{video_id}/version-tree`、`GET /api/v1/tasks/{task_id}/version-tree`、`GET /api/v1/tasks/{task_id}/diff?against_task_id=`。既有 `/api/v1/*` 路径与请求字段不变。
- 拆解结果仅追加可选字段：`reused_segment_count`、`recomputed_segment_count`、`reused_segment_ids`、`diff_summary`、`semantic_duplicates_detail`；`counts` 追加 `semantic_duplicates`/`recomputed_segments`/`reused_segments`，既有 counts 键不变。
- 生成响应仅追加可选字段：`retry_count`、`retry_reason`、`auto_retry`、`parent_task_id`、`root_task_id`；重试任务 task_run 的 parent_task_id/depth/trigger_type 与 lineage `auto_retry_of` 保留；审计新增 `generation.retry.scheduled`/`declined`/`exhausted`。`ProviderRequest` 字段集合仍为 task_id/trace_id/provider/model/prompt/params/metadata（extra=forbid，无 raw_prompt），重试仍完整经过 Harness/约束校验/路由。
- `dedup_relation` 既有必需字段不变；V3-3 语义层写 `level=semantic`、`dedup_level=semantic_segment`、source/candidate_type=segment 并沿用 similarity/time_offset_ms/source_segment_range/target_segment_range/decision/human_review_required；灰区 decision=suspected_duplicate 进入既有审核队列，不物理删除。`QualityGate.evaluate` 9 个必需输出字段与 `write_evaluate` 既有字段不变；`details` 仅追加 `failure_mode_resolution`、deep_judge 降级明细等；`/health.backends` 追加可选 `semantic_judge`、`failure_mode_library`。


## 12. V3-4 离线回归评估 / 阈值校准 / 人工复核 / 影子评估可选增量

- 新增可选端点：`POST /api/v1/eval/offline-runs`、`GET /api/v1/eval/offline-runs/{run_id}`、`GET /api/v1/eval/compare`、`GET /api/v1/eval/shadow`、`GET /api/v1/calibration/suggestions`、`POST /api/v1/calibration/apply`、`POST /api/v1/quality/reviews`、`POST /api/v1/quality/reviews/{item_id}/decision`（别名 `POST /api/v1/quality/reviews/{item_id}`）、`GET /api/v1/quality/reviews/actions`。既有接口不改。
- 新增可选配置项与默认值：`MEMORY_GATEWAY_OFFLINE_EVAL_BACKEND=mock`、`MEMORY_GATEWAY_OFFLINE_EVAL_DATASET_PATH=`、`MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED=false`、`MEMORY_GATEWAY_SHADOW_EVAL_ENABLED=false`、`MEMORY_GATEWAY_SHADOW_EVAL_SAMPLE_RATE=0.0`、`OFFLINE_EVAL_API_KEY=`、`OFFLINE_EVAL_BASE_URL=`、`OFFLINE_EVAL_MODEL=`。
- `/metrics` 追加可选顶层计数 `offline_eval`、`calibration`、`review_feedback`、`reviews`（同 review_feedback）、`shadow_eval`；`/health.backends` 追加可选 `offline_eval` 状态。`quality_evaluation` 新增可空列 `reviewed_decision`/`review_note`/`reviewed_by`/`reviewed_at`；`human_review_action` 等新表字段均带可空/默认值。原 `quality_evaluation.decision` 永不改写。
- 所有复核/校准/离线评估/影子操作均写 audit 且 detail 不含密钥；测评/校准默认关闭自动生效，仅显式 apply 写 threshold_config；真实 VLMEvalKit/API 依赖懒加载，缺失/失败回退本地 Mock 并显式 degraded。`ProviderRequest`、`QualityGate.evaluate` 必需字段、`write_evaluate` 既有字段、`dedup_relation` 必需字段不变。


## 13. V4-1 多租户隔离 / RBAC / API Key / 限流 / 账单用量可选增量

- 新增可选端点（仅追加）：`GET /api/v1/tenants/{tenant_id}/usage`、`GET /api/v1/tenants/{tenant_id}/billing/summary`、`GET /api/v1/billing/costs?group_by=tenant|project|model|day`、`GET /api/v1/api-keys`、`POST /api/v1/api-keys`、`DELETE /api/v1/api-keys/{key_id}`、`POST /api/v1/api-keys/{key_id}/rotate`。既有 `/api/v1/*` 路径/方法/请求字段与必需响应字段不变。
- 新增可选配置默认值：`MEMORY_GATEWAY_AUTH_ENABLED=false`、`MEMORY_GATEWAY_RBAC_ENABLED=false`、`MEMORY_GATEWAY_API_KEY_AUTH_ENABLED=false`、`MEMORY_GATEWAY_RATE_LIMIT_ENABLED=false`、`MEMORY_GATEWAY_RATE_LIMIT_RPM=600`、`MEMORY_GATEWAY_BILLING_ENABLED=false`、`MEMORY_GATEWAY_BILLING_CURRENCY=USD`、`MEMORY_GATEWAY_BILLING_PRICE_TABLE_PATH=`、`MEMORY_GATEWAY_TENANT_ENFORCEMENT_ENABLED=true`、`MEMORY_GATEWAY_KMS_BACKEND=local`、`KMS_VAULT_URL=`、`KMS_VAULT_TOKEN=`。
- 新增请求 Header 可选约定：`X-Tenant-Id`、`X-User-Id`、`X-Project-Id`、`X-Canvas-Id`、`X-Role`、`X-Scopes`、`X-API-Key` / `Authorization: Bearer`；与 body/query 显式声明冲突返回 403（不静默覆盖）；API Key 绑定 tenant/user 优先于未声明默认。未配置时默认 local 身份 tenant_demo/user_demo 行为保持。
- 新增表 `api_key`（仅 hash+prefix，无明文）、`model_usage` 追加可空/默认列 canvas_id/harness_version/task_id/currency(default USD)；迁移 `007_v4_1_tenant_security_billing.sql` 可重复执行。新增 `/health.backends` 可选 auth/rbac/api_key_auth/rate_limit/kms/billing；`/metrics` 追加可选 `billing_usage`、`api_keys`。
- 跨租户读取/修改返回 403/404，未授权 RBAC 403，API Key 失败 401，限流 429+Retry-After；审计新增 auth.failed/rbac.denied/rate_limit.exceeded/api_key.*，detail 不含明文密钥/hash。ProviderRequest、QualityGate.evaluate 必需输出字段、write_evaluate 既有字段、dedup_relation 必需字段均未修改。


## 14. V4-2 事件总线 / Webhook / DLQ / 画布同步可选增量

- 新增可选端点：`GET /api/v1/events`、`GET /api/v1/events/dlq`、`POST /api/v1/events/dlq/{id}/replay`、`POST /api/v1/events/flush`、`POST/GET /api/v1/webhooks/subscriptions`、`DELETE /api/v1/webhooks/subscriptions/{id}`、`GET /api/v1/webhooks/deliveries`、`POST /api/v1/webhooks/deliveries/{id}/retry`、`GET /api/v1/canvas/{canvas_id}/task-status`；既有 `/api/v1/*` 路径/必需响应字段不变。
- 新增可选配置默认值：`MEMORY_GATEWAY_EVENT_BUS_BACKEND=local`、`MEMORY_GATEWAY_EVENT_BUS_ENABLED=true`、`MEMORY_GATEWAY_WEBHOOK_ENABLED=false`、`MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET=`、`MEMORY_GATEWAY_WEBHOOK_TIMEOUT_MS=5000`、`MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES=3`、`MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS=500`、`MEMORY_GATEWAY_DLQ_ENABLED=true`、`MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false`、`KAFKA_BOOTSTRAP_SERVERS=`、`RABBITMQ_URL=`、`NATS_URL=`。
- 事件信封字段（EventEnvelope）：event_id/event_type/event_version/tenant_id/user_id/project_id/canvas_id/task_id/trace_id/timestamp/payload/idempotency_key/source；所有事件强制带 tenant_id 并租户隔离。Webhook 投递头可选 `X-Memory-Gateway-Signature`（sha256 HMAC）、`X-Memory-Gateway-Timestamp`、`X-Memory-Gateway-Event-Id`；secret 仅在环境变量 `MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET`，订阅只存 secret_ref。
- 新增表 event_store/event_consumer_receipt/event_dlq/webhook_subscription/event_delivery/canvas_node_status；迁移 `008_v4_2_events_webhooks_canvas.sql`。`/health.backends` 追加可选 event_bus/webhook/canvas_sync；`/metrics` 追加可选 `events`/`webhooks` 计数。新增权限 events:read/manage、webhooks:read/manage；未改 ProviderRequest、QualityGate.evaluate 必需输出字段、write_evaluate 既有字段、dedup_relation 必需字段。


## 15. V4-3 安全合规可选增量

- 新增可选端点：`POST /api/v1/compliance/deletion-requests`、`GET /api/v1/compliance/deletion-requests/{id}`、`POST /api/v1/compliance/retention/run`、`GET /api/v1/compliance/provenance?task_id=&content_hash=&artifact_id=`、`POST /api/v1/compliance/virus-scan`、`POST /api/v1/compliance/stream/scan`；既有 `/api/v1/*` 路径与必需响应字段不变。
- 新增可选配置默认值：`MEMORY_GATEWAY_COMPLIANCE_ENABLED=true`、`MEMORY_GATEWAY_PROMPT_INJECTION_GUARD_ENABLED=true`、`MEMORY_GATEWAY_MEMORY_POISONING_GUARD_ENABLED=true`、`MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED=false`、`MEMORY_GATEWAY_AIGC_WATERMARK_MODE=metadata`、`MEMORY_GATEWAY_DATA_RETENTION_ENABLED=false`、`MEMORY_GATEWAY_DATA_RETENTION_DAYS=90`、`MEMORY_GATEWAY_DELETION_REQUEST_ENABLED=true`、`MEMORY_GATEWAY_STREAM_MODERATION_ENABLED=false`、`MEMORY_GATEWAY_STREAM_CHUNK_SIZE=512`、`MEMORY_GATEWAY_URL_FETCH_GUARD_ENABLED=true`、`MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=true`、`MEMORY_GATEWAY_URL_FETCH_ALLOWED_HOSTS=`、`MEMORY_GATEWAY_VIRUS_SCAN_ENABLED=false`、`MEMORY_GATEWAY_VIRUS_SCAN_BACKEND=mock`、`CLAMAV_HOST=`、`CLAMAV_PORT=`、`MEMORY_GATEWAY_KMS_STRICT_MODE=false`。
- 响应仅追加可选字段：生成/拆解响应 `aigc_watermark`（watermark 开启时）、中风险注入 `safety_review`；`MemoryWriteEvaluation` 追加可选 `poison_risk`/`poison_reasons`（write_evaluate 既有字段不变）。失败响应 details 追加 `failure_modes`（既有）、`safety_categories`/`risk_level` 可选。
- 新增表 `aigc_provenance`、`compliance_deletion_request`、`data_retention_run`（迁移 009）；新增 RBAC 权限 compliance:read/manage；审计追加 `safety.blocked`、`safety.injection.detected`、`safety.output.flagged`、`memory.poison.detected`、`compliance.url.blocked`、`virus.scan.*`、`compliance.stream.*`、`aigc.watermark.applied`、`compliance.deletion.completed`、`compliance.retention.run`，detail 不含原文/密钥。ProviderRequest、QualityGate.evaluate 必需输出字段、write_evaluate 既有字段、dedup_relation 必需字段未修改。


## 16. V4-4 策略引擎 / 冷热分层 / 跨模态与知识图谱可选增量

- 新增可选端点：`GET /api/v1/policies`、`GET /api/v1/policies/{name}`、`POST /api/v1/policies/{name}/validate`、`POST /api/v1/policies/{name}/activate`、`POST /api/v1/policies/{name}/rollback`、`POST /api/v1/storage/tiering/run`、`GET /api/v1/storage/tiering/status`、`POST /api/v1/knowledge-graph/entities`、`POST /api/v1/knowledge-graph/relations`、`GET /api/v1/knowledge-graph/search`；既有 `/api/v1/*` 路径与必需响应字段不变。
- 新增可选配置默认值：`MEMORY_GATEWAY_POLICY_ENGINE_ENABLED=true`、`MEMORY_GATEWAY_POLICY_DIR=configs/policies`、`MEMORY_GATEWAY_POLICY_DRY_RUN=false`、`MEMORY_GATEWAY_STORAGE_TIERING_ENABLED=false`、`MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS=30`、`MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX=`、`MEMORY_GATEWAY_MULTIMODAL_ENABLED=false`、`MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED=false`、`MEMORY_GATEWAY_KNOWLEDGE_GRAPH_BACKEND=local`、`GRAPHITI_ENDPOINT=`、`GRAPHITI_API_KEY=`、`NEO4J_URL=`、`NEO4J_USER=`、`NEO4J_PASSWORD=`。
- 可选请求/响应字段：MemoryWriteRequest 追加可选 modality/asset_type/asset_uri/artifact_id/entity_names/relations；MemorySearchRequest 追加可选 entity_name/entity_type/relation_type；新增 policy_version/policy_activation/storage_archive/storage_tiering_run/kg_entity/kg_relation 表及 task_run/audit_log/event_store/artifact/generation_task 的 `storage_tier` 默认 hot 列（迁移 010）。新增 RBAC 权限 policies:read/manage、storage:read/manage、knowledge_graph:read/manage；`/health.backends` 追加可选 policy_engine/storage_tiering/knowledge_graph/multimodal；`/metrics` 追加可选 policies/storage_tiering/knowledge_graph 计数。
- 未修改 ProviderRequest（无 raw_prompt、extra=forbid）、QualityGate.evaluate 必需输出字段、write_evaluate 既有字段、dedup_relation 必需字段；策略默认文件缺失/损坏回退内置配置并显式 degraded；真实 KG/策略/存储归档外部依赖均懒加载/可选。


## 17. V5-1 生成任务幂等提交与可取消任务生命周期可选增量

- 新增可选端点（仅追加）：`POST /api/v1/tasks/{task_id}/cancel`，无新增请求体；成功/已取消重放返回 200（`task_id`、`task_type`、`status`、`previous_status`、`canceled`、`idempotent_replay`、`finished_at`、`execution_mode`）。不存在或跨租户 404；终态 409 `task_not_cancelable`；非终态同步引擎 409 `task_cancel_unsupported`；RBAC 开启时无 `task:cancel` 权限 403。
- `POST /api/v1/generation/tasks` 新增可选请求头 `Idempotency-Key`（1–128 位 `[A-Za-z0-9_.:-]`，空白视为缺省）。同一租户 + key + 相同规范化请求体在 TTL 内返回首次成功响应且响应头 `Idempotency-Replayed: true`，不重新编排/调用 Provider/写记忆；同 key 不同指纹 409 `idempotency_conflict`；首个请求未完成时 409 `idempotency_in_progress`；非法 key 422 `validation_error`（`details.field=Idempotency-Key`）。不带 key 的请求体/响应/行为与 V1–V4 一致；重放时仅新增可选响应头，不新增或修改既有响应必需 body 字段。
- 新增配置默认值：`MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=true`、`MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS=24`（clamp 1..168）；关闭时忽略 `Idempotency-Key` 并显式回退既有无幂等路径。无新增密钥项。
- 新增表 `idempotency_record`（`tenant_id`/`operation`/`idempotency_key`/`request_fingerprint`/`status` 默认 `in_progress`/`response_json` 可空/`task_id` 可空/`created_at`/`completed_at` 可空/`expires_at`，主键 `(tenant_id, operation, idempotency_key)`）与 `expires_at` 索引；迁移 `011_v5_1_task_idempotency.sql`，只新增表，可重复执行；回滚 `DROP TABLE IF EXISTS idempotency_record;`。不新增 raw_prompt 列：`request_fingerprint` 为规范化请求（含 raw_prompt）的 SHA-256，`response_json` 为与返回给客户端一致的首次响应快照（其中可能包含既有的 enhanced_prompt 派生文本）。
- 新增 RBAC 权限 `task:cancel`（owner/admin/editor 拥有，viewer/auditor 无）；新端点沿用租户中间件/API Key scope/RBAC 校验。新增事件 `task.canceled`（真正取消时发布一次，best-effort）；`CanvasSyncService` 将其映射为画布节点状态 `canceled` 并发布 `canvas.node.status`（仅在 `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=true` 时）。
- 新增审计 `idempotency.replay` / `idempotency.conflict` / `task.canceled` / `task.canceled_result_discarded` / `task.cancel.rejected`；`/metrics` 增加 `idempotency.*` 与 `task.canceled` 计数。审计/指标不含 raw_prompt、密钥。
- 默认 local/mock 与既有 demo 步骤保持可运行：SQLite 自动建表；取消在 `MEMORY_GATEWAY_TASK_ENGINE=queue` 或 `durable` 时可用（默认 synchronous 的已终态任务返回 409），不依赖外部 broker；未改 `ProviderRequest`（无 raw_prompt、extra=forbid）、`QualityGate.evaluate` 必需输出字段、`write_evaluate` 既有字段、`dedup_relation` 必需字段；未改既有生成/视频/记忆的请求体字段与响应必需字段；既有 `DecomposeTaskRequest.idempotency_key` 语义不变。



## 18. V5-3 持久化任务队列与独立 Worker 可选增量

- 新增可选配置值 `MEMORY_GATEWAY_TASK_ENGINE=durable`，与既有 `synchronous`（默认）/`queue` 并存；仅在显式 durable 时启用数据库租约队列。`POST /api/v1/decompose-tasks` 在 durable 下仍返回既有顶层字段与 `status=queued`，`result.execution_mode` 为 `durable`（新增可选枚举值）；`GET /api/v1/tasks/{task_id}`、取消端点及 `task.canceled` 事件字段不变，`execution_mode` 反映当前引擎。
- 新增 `task_queue_job` 表（`task_id` 主键、`job_type`、`payload_json`、`state`、`attempts`、`max_attempts`、`available_at`、`lease_owner`、`lease_expires_at`、`last_error`、`created_at`、`updated_at`）与 claim 索引；迁移 `012_v5_3_durable_task_queue.sql`，可重复执行；SQLite `SCHEMA_SQL` 同步；回滚 `DROP INDEX IF EXISTS idx_task_queue_job_claim; DROP TABLE IF EXISTS task_queue_job;`。不修改既有表/必需字段。
- 新增配置：`MEMORY_GATEWAY_TASK_LEASE_SECONDS=120`（>=1）、`MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS=200`（>=10）；复用 `MEMORY_GATEWAY_QUEUE_WORKERS`、`MEMORY_GATEWAY_TASK_RETRY_MAX`、`MEMORY_GATEWAY_TASK_RETRY_BACKOFF_MS`、`MEMORY_GATEWAY_TASK_TIMEOUT_MS`。无新增密钥项。
- durable 语义：数据库租约互斥领取、运行中续租、租约过期 reclaim、最多 `task_retry_max + 1` 次尝试、重试退避、timeout 终态、cancel 不覆盖已完成结果且运行中取消结果丢弃并审计 `task.canceled_result_discarded`。至少一次投递；任务内业务副作用仍依赖既有幂等/去重。
- 审计可观察：`task.queued`、`task.running`、`task.retry`、`task.finished`、`task.failed`、`task.timeout`、`task.lease_expired`、`task.canceled`、`task.canceled_result_discarded`（detail 含 `execution_mode`，不含密钥）。独立 Worker 入口 `python -m app.core.worker`；本地 SQLite 和 PostgreSQL 均支持。
- 默认 local/mock、旧 `queue` 与既有 demo 不变；无新增 `/api/v1/*` 路径，未改 ProviderRequest、QualityGate.evaluate 必需字段、write_evaluate 既有字段、dedup_relation 既有字段。


## 19. V5-4 可观测性与告警诊断增量（非 /api/v1）

- **`GET /metrics`** 默认 JSON 响应保持既有必需字段不变；追加可选顶层字段 `durable_queue`（state_counts/queued/leased/oldest_queued_age_seconds/available）、`quota`（enabled/window_seconds/limits/usage/ratios/max_usage_ratio/available）、`alerts`（enabled/status/active_count/critical_count/warning_count/alerts/thresholds/generated_at）。这些查询失败时降级为空快照，不使 `/metrics` 失败。
- **`GET /metrics?format=prometheus`**（别名 `prom`）返回 `Content-Type: text/plain; version=0.0.4; charset=utf-8` 的 Prometheus 文本（HELP/TYPE + 转义 label）。默认无 `format` 或 `format=json` 仍返回 JSON；未知 format 也返回 JSON。
- **`GET /alerts`** 返回与 `/metrics.alerts` 同结构的无状态告警快照。当前 code：`degraded_backend`（critical），`event_dlq_open`、`task_failure_rate_high`、`quality_fail_rate_high`、`provider_failure_rate_high`、`task_latency_high`、`durable_queue_backlog_high`、`durable_queue_oldest_age_high`、`quota_usage_high`、`model_cost_high`（warning）。`alerting_enabled=false` 时 status=disabled；条件恢复后告警自动消失。
- **配置**：`MEMORY_GATEWAY_ALERTING_ENABLED=true`、`MEMORY_GATEWAY_ALERT_MIN_SAMPLES=5`、`MEMORY_GATEWAY_ALERT_TASK_FAILURE_RATE_THRESHOLD=0.20`、`MEMORY_GATEWAY_ALERT_QUALITY_FAIL_RATE_THRESHOLD=0.20`、`MEMORY_GATEWAY_ALERT_PROVIDER_FAILURE_RATE_THRESHOLD=0.20`、`MEMORY_GATEWAY_ALERT_TASK_LATENCY_MS=60000`、`MEMORY_GATEWAY_ALERT_QUEUE_BACKLOG_THRESHOLD=20`、`MEMORY_GATEWAY_ALERT_QUEUE_AGE_SECONDS=300`、`MEMORY_GATEWAY_ALERT_DLQ_OPEN_THRESHOLD=1`、`MEMORY_GATEWAY_ALERT_QUOTA_USAGE_RATIO_THRESHOLD=0.90`、`MEMORY_GATEWAY_ALERT_COST_PLACEHOLDER_THRESHOLD=0`（0 禁用成本告警）。
- 诊断响应不得包含 raw_prompt、密钥、tenant_id/user_id 明细；`/health` 与既有 `/api/v1/*` 路由/字段不变；无新增数据库迁移，完全只读。Prometheus 文本中既有 snapshot `counters` 导出为 `memory_gateway_<name>`，`timings` 导出 `_count/_avg_ms/_max_ms/_sum_ms`；核心固定 gauge 包括 `memory_gateway_backend_degraded`、`memory_gateway_alert_active`、`memory_gateway_durable_queue_jobs`、`memory_gateway_dlq_open`、`memory_gateway_model_usage_tokens_total`、`memory_gateway_quota_usage_ratio_max`。

## 20. V6-1 数据治理与规模化基线增量

- 策略阈值接线（不新增 `/api/v1/*` 路径）：QualityGate 读取租户 `quality` 策略的 `quality_suspect_threshold`；MemoryService 读取 `memory` 策略的 `confidence_quarantine_threshold`、`pollution_quarantine_threshold` 与 `ttl_days`。未配置活策略覆盖时维持旧默认行为。
- 存储分层恢复/清理：`POST /api/v1/storage/tiering/restore`、`POST /api/v1/storage/tiering/archive/purge`。请求体均为 `{tenant_id?: string, source_table: string, source_id: string}`；`source_table` 限定 `task_run/audit_log/event_store/artifact/generation_task`，租户只能操作自身数据。恢复将源行 `storage_tier` 置回 `hot` 且归档状态置为 `restored`；仅 restored 归档可 purge，purge 仅删除已恢复归档副本，源行保留；动作写审计 `storage.tiering.restore` / `storage.archive.purged`。缺失返回 404、未恢复先 purge 返回 409、非法表名返回 400、跨租户 403。
- 容量探针：`scripts/capacity_probe.py --iterations N --warmup N [--output path]` 输出单进程 SQLite + mock/local 的吞吐与 p50/p95/p99；默认 `docs/v6-capacity-baseline.json` 记录 10 次混合请求基线。该基线不是多进程或外部依赖压测结论。
- 既有 `/api/v1/*` 路径/字段、默认 lifecycle、`/metrics` JSON 与 V5-4 告警契约不变；无数据库迁移。
- V6-2 增补：`GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors?depth=1&limit=100` 返回租户内 1–3 跳邻域（root_entity_id/depth/entities/relations/count；跨租户 404）。`POST /api/v1/memory/search` 新增可选 `modality`，按 metadata.modality 精确过滤；MemoryRef 新增 metadata。
- V6-2 QualityGate：仅当 quality 策略 source 为 `tenant_db`/`global_db` 时才按 `quality_pass_threshold` 收紧 pass 边界（分数低于 pass 且无硬失败 → suspect）；file/builtin 默认保持旧边界。
- V6-2 视频指纹：`video_fingerprinter=provena_audit` 配合可选 extra `media`（av/numpy/pdqhash/pillow）在 queue/durable 下产出真实 64 hex PDQ 与汉明相似度；缺依赖/文件显式 degraded 回退 mock。
- V6-2 容量探针：`scripts/capacity_probe.py` 增加 `--concurrency` 与 `--db-url`；PG 基线见 `docs/v6-capacity-pg-baseline.json`（单进程 TestClient，不代表多 Worker/网络/真实模型容量）。
- V7-1 无新增 API 路径/字段：`MEMORY_GATEWAY_CAPTION_BACKEND=doubao_vision`、`MEMORY_GATEWAY_SUMMARY_BACKEND=llm`、`MEMORY_GATEWAY_EMBEDDING_BACKEND=doubao` 时分别读取 `DOUBAO_VISION_MODEL`/`DOUBAO_SUMMARY_MODEL`/`DOUBAO_EMBEDDING_MODEL` 和 `DOUBAO_API_KEY`，调用 OpenAI-compatible `/chat/completions`、`/embeddings`；缺凭据/模型/HTTP 失败保持 `_FallbackAdapter` 显式 degraded 回退 mock。key 不落库、不出现在响应/metadata/audit。真实调用需 `task_engine=queue|durable`。

