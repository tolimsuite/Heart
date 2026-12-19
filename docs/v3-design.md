# V3 记忆智能化与多产品 Harness / 模型路由设计（V3-1 + V3-2）

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> **文档状态：历史演进设计记录（V3）**。本文保留 V3 各子版本的设计与验收记录；当前实现行为以 openspec/specs/heart/ 与现行契约 [v1-contracts.md](v1-contracts.md) 为准，本文与现行规格/契约冲突时以现行规格/契约优先。工程门禁见 [engineering-standards.md](../../docs/engineering-standards.md)。

> 基线：V1 契约冻结（docs/v1-contracts.md）+ V2 分阶段改造（docs/v2-design.md）+ 总体架构（docs/architecture-overview.md）
>
> 阶段：V3-1
>
> 原则：V1/V2 的 /api/v1/* 路径、请求字段、响应必需字段、ProviderRequest 边界、QualityGate.evaluate 输出、write_evaluate 输出与 dedup_relation 既有字段全部保持不变；新增能力只通过可选字段、可选配置或新适配器提供。

## 1. 配置开关与默认值

所有新增开关默认保持本地/mock，不配置任何真实后端也可启动并完成既有闭环。

| 环境变量 | 取值 | 默认值 | 说明 |
|---|---|---|---|
| `MEMORY_GATEWAY_MEMORY_TIMELINE_BACKEND` | `mock` / `graphiti` | `mock` | `mock`/`local` 使用本地时序字段实现；`graphiti` 懒加载 Graphiti 风格适配器 |
| `MEMORY_GATEWAY_VECTOR_BACKEND` | `sqlite` / `json` / `pgvector` / `qdrant` | `sqlite` | V3 正式接入 `qdrant` 可选适配器；不改变默认值 |
| `MEMORY_GATEWAY_HYBRID_RECALL_ENABLED` | `true` / `false` | `true` | V3 混合召回开关；`false` 回退 V1/V2 召回路径 |
| `MEMORY_GATEWAY_RERANKER_BACKEND` | `mock` / `local` / `api` | `mock` | `mock`/`local` 使用本地规则 Reranker；`api` 懒加载远程 Reranker 占位 |
| `MEMORY_GATEWAY_MEMORY_DECAY_ENABLED` | `true` / `false` | `false` | 默认关闭自动衰减 |
| `MEMORY_GATEWAY_MEMORY_DECAY_TTL_DAYS` | 正整数 | `90` | 衰减 TTL 天数（低重要性/长期未访问的判定窗口） |
| `GRAPHITI_ENDPOINT` | URL | 空 | 可选 Graphiti 风格时序端点 |
| `GRAPHITI_API_KEY` | secret | 空 | 仅环境变量读取，不入库、不写日志、不进 audit_log.detail |
| `QDRANT_URL` | URL | 空 | 配置后且依赖可用时才启用 Qdrant |
| `QDRANT_API_KEY` | secret | 空 | 仅环境变量读取；Qdrant 无鉴权部署可留空 |
| `RERANKER_API_KEY` | secret | 空 | 仅环境变量读取 |
| `RERANKER_BASE_URL` | URL | 空 | 配置后且密钥存在时才启用 ApiReranker |
| `QDRANT_COLLECTION` | string | `memory_gateway` | 可选，Qdrant collection 名 |
| `QDRANT_TIMEOUT_SECONDS` | float | `2.0` | 可选，启动探测/调用超时 |

默认容器（build_container）会注册以下 /health.backends 诊断项（不影响 /api/v1/* 契约）：

- `memory_timeline`：默认 requested=mock, effective=local, degraded=false。
- `reranker`：默认 requested=mock, effective=local, degraded=false。
- `vector_store`：默认 requested=sqlite, effective=sqlite；qdrant 不可用时回退并给出脱敏 reason。

## 2. 时序记忆（Graphiti 风格）

### 2.1 正式启用 memory_item 既有预留字段

- `valid_time`：事实在现实世界开始有效的时间（可用写入 metadata 的 valid_time / valid_from 指定，默认写入时刻）。
- `transaction_time`：系统记录/最近一次事务变更时间；被 supersede 时更新为替代发生的时刻。
- `superseded_by`：替代它的新记忆 id；旧记忆 status=superseded，**不物理删除**。
- 事实有效期结束时间通过 metadata.valid_until（兼容 valid_to / invalid_at）记录；写入 metadata 的 valid_to 会归一化为 valid_until。

### 2.2 写入冲突检测与 supersede

MemoryService.write 在去重前对 durable 事实类型（user_profile / project_memory / knowledge_memory）做保守冲突检测：

- 同一 tenant/user；除 user_profile 外要求 project_id / canvas_id 完全一致。
- 仅对 active、未 superseded、TTL 未过期、有效性未过期、未被负面反馈抑制的记忆比较。
- 内容完全相同（精确重复）跳过，保持既有 dedup 行为。
- 相似度用 max(Jaccard, containment*0.9)；支持 preference 槽位（喜欢/偏好/习惯等）、key：value 槽位、X是Y 槽位与一般高文本相似度。
- 满足槽位冲突或一般相似度阈值时：
  - 默认（单个冲突且新写入 confidence >= 0.65）：新记忆生效，旧记忆 status=superseded、superseded_by=新 id、transaction_time=now、metadata.valid_until=新 valid_time、metadata.timeline 记录原因；写入双向 lineage（supersedes / superseded_by），并移除旧向量索引；**不删除旧记录**。
  - 多个冲突或新写入 confidence 不足（< 0.65）：新写入进入 memory_candidate 隔离候选，reason=temporal_conflict，候选 metadata 带 temporal_conflicts，旧记忆保持 active；不伪造既成事实。
- 显式替代：写入 metadata 的 supersedes（id 或 id 列表，兼容 supersede / supersede_ids）直接标记对应旧记忆 superseded。
- 同写入的 dedup.decision 会置为 unique + reason temporal_supersede（确属替代而非重复）。
- MemoryWriteResult 仅追加可选字段 timeline、conflict；write_evaluate 的既有输出字段与 decision 语义未改变。

### 2.3 时序适配器与降级

新增端口 app/domain/ports/timeline.py::TimelinePort（supersede / invalidate / status）及实现：

- `LocalTimelineAdapter`：本地字段实现（默认，无外部依赖）。
- `GraphitiTimelineAdapter`：默认不启用；MEMORY_GATEWAY_MEMORY_TIMELINE_BACKEND=graphiti 时才会检查配置。
  - 需要 GRAPHITI_ENDPOINT + GRAPHITI_API_KEY，并通过 importlib.util.find_spec 懒检查可选 graphiti_core / graphiti 包（不 import）。
  - 缺配置：degraded，reason missing_credentials:graphiti；缺依赖：degraded，reason missing_dependency:graphiti_core。
  - 本地字段始终是权威事实来源（先写本地，再尽力把 memory.supersede / memory.invalidate 事件镜像到配置的 HTTP 端点；支持注入客户端便于测试）。
  - 远端非 2xx、连接失败、超时等任何异常：标记 degraded 并回退 Local 字段实现，不抛出到主流程；降级 reason 只含脱敏类型/状态，不含 URL 凭据或密钥。
  - /health.backends.memory_timeline 与 MemoryWriteResult.timeline、MemoryRef.timeline 中显式暴露 degraded 状态。

## 3. 混合召回与 Rerank

### 3.1 统一召回入口

MemoryService.recall 在 MEMORY_GATEWAY_HYBRID_RECALL_ENABLED=true（默认）时统一走 _recall_hybrid：

1. 关键词粗筛：MemoryStore.search_keyword（coverage/Jaccard），并叠加候选语料上的 BM25 归一化得分（app/capabilities/memory/memory/hybrid.py::bm25_scores）。
2. 向量相似度：VectorStore.search（sqlite/json/pgvector/qdrant 均可替换），向量分 clamp 到 0-1。
3. 融合：沿用 V1 权重（0.45*keyword + 0.55*vector + 0.05*min + 0.02*importance），通过 fuse_hybrid_score 实现。
4. 过滤：tenant / user / project / canvas / scope / memory_type 与时间过滤。
5. 默认排除：status != active、superseded_by 非空、TTL 过期、metadata.valid_until 过期、处于有效负面禁忌状态的记忆；quarantine 候选只存在 memory_candidate 中，从不参与主召回。
6. Rerank（见 3.2）后取 top_k，并 _touch_access。
7. 当 hybrid_recall_enabled=false 时完整保留原有 backend/store 召回分支（V1/V2 行为不变）。

时间过滤（API /api/v1/memory/search 新增可选请求字段 valid_time / transaction_time / time_range / include_history，可选值支持 {start,end} / [start,end] / 单时刻字符串）：

- `valid_time`：区间按事实有效期重叠过滤（无 valid_until 时按 valid_time 字段落窗）；单时刻按 as-of 有效时间过滤；默认排除 valid_until 已过期的记忆。
- `transaction_time`：区间/单时刻（单时刻即 as-of：transaction_time <= t）过滤。
- `time_range`：dict 支持 field = created_at / updated_at / valid_time / transaction_time，默认 updated_at。
- 带时间过滤或 include_history=true 时不使用 working-memory 召回缓存，避免陈旧结果。
- include_history=true 时允许查看 superseded/decayed 等历史记录（forgotten 仍排除）。

/api/v1/memory/search 既有必需响应字段 query/count/memory_refs/items 与 MemoryRef 必需字段不变；仅追加可选字段：rerank_score、recall_score、keyword_score、vector_score、status、valid_time、transaction_time、superseded_by、timeline。

### 3.2 Reranker 端口

app/domain/ports/reranker.py::Reranker：

    def rerank(self, query: str, candidates: Sequence[MemorySearchHit], top_k: int = 5) -> list[MemorySearchHit]: ...

- `LocalReranker`（app/infrastructure/memory/reranker.py）：规则/关键词/向量融合，0.50*base + 0.42*lexical + 0.05*importance + 0.03*recency；确定性、无外部调用、默认零依赖。
- `ApiReranker`（懒加载占位）：仅在 RERANKER_BASE_URL + RERANKER_API_KEY 同时配置时尝试 POST {base_url}/rerank（httpx 在调用时懒导入）；解析 results[].index/relevance_score（兼容 data）。未配置/缺密钥/HTTP 失败/响应异常时标记 degraded，回退 LocalReranker，绝不阻塞召回。
- 工厂 build_reranker(settings, tracker)：mock/local 用 LocalReranker（未降级）；api 未配置时注册 degraded（effective=local）；api 配置后失败时通过 tracker 回调更新 degraded。
- 召回中 Reranker 抛异常时保留原融合排序（fallback 到原顺序）。

## 4. 反馈学习与衰减

### 4.1 反馈对 importance/confidence 的影响

app/capabilities/memory/memory/feedback.py 定义效果表（MemoryService.feedback 调用）：

| feedback | importance delta | confidence delta |
|---|---|---|
| adopted | +0.08 | +0.10 |
| corrected | +0.02 | +0.03 |
| rejected | -0.15 | -0.12 |

- memory_item 新增可空列 confidence，写入时取 evaluation.confidence；旧行为字段不变。
- 反馈响应既有必需字段不变，仅追加 confidence_adjustment / confidence_delta / effects / negative_feedback_threshold，以及 adjustments[] 内的 confidence_before/after/delta、feedback_count、negative_feedback、negative_active。

### 4.2 负面记忆防噪（单次拒绝不成为永久禁忌）

- 每次 rejected 在 metadata.negative_feedback 累计：reject_count、confidence_total、negative_confidence（平均）、last_rejected_at、expires_at。
- 只有 reject_count >= 3 **且** 平均反馈置信度 >= 0.7 时才置 active=true（成为 recall 排除的负面状态）。单次 rejected 仅降低 importance/confidence，记忆仍为 active 且可召回。
- 反馈请求的 detail.confidence 作为单次信号置信度（缺省 0.75）；低置信度信号累计不会跨过门槛。
- 过期：expires_at 到期后 negative_feedback_active 返回 False（默认 30 天，重新 rejected 会重置窗口）。
- 可撤销：adopted/corrected 反馈会撤销 active 负面状态并清零计数；亦提供 MemoryService.revoke_negative_feedback(memory_id, tenant_id, reason) 显式撤销。
- 原有 negative_memory 准入防噪规则保留：没有 negative_confirmed 的单次负面记忆写入仍进入 quarantine 候选。

### 4.3 衰减 / 遗忘

- 默认 MEMORY_GATEWAY_MEMORY_DECAY_ENABLED=false：不运行任何自动衰减；apply_decay 返回 enabled=false, skipped_reason=decay_disabled。
- 显式控制：MemoryService.apply_decay(tenant_id=None, force=False, now=None, ttl_days=None, inactive_days=None, low_importance=None, dry_run=False)（别名 run_decay / decay_memories）；force=true 可在关闭开关时手动执行；dry_run 只盘不写。纯函数在 app/capabilities/memory/memory/decay.py::run_memory_decay / decay_reason。
- 判定规则（active 记忆）：
  1. ttl_at 已过期 -> ttl_expired；
  2. 距 max(last_accessed_at, updated_at, created_at) >= ttl_days 且 importance < 0.25 -> low_importance_stale；
  3. 距最近访问/更新 >= ttl_days 且 access_count == 0 -> unaccessed_stale。
- 开启开关时，recall 会以当前 tenant 作为内部机会式任务先运行一次衰减扫描（不阻塞启动、无后台线程强依赖），随后自然排除被衰减项。
- 软失效：status=decayed、metadata.decay={reason, decayed_at, previous_status, soft_delete: true, ...}；记录行、内容、原有 lineage 全部保留，只移除向量索引条目；同时写 memory.decay audit。不物理删除任何 memory_item/lineage 行。

## 5. Qdrant 可选适配器

app/infrastructure/vector/qdrant.py::QdrantVectorStore 实现 VectorStore 四方法（upsert / search / filter_search / delete，以及辅助 embed / probe）：

- 懒加载：qdrant_client 只在真正调用时导入；app/infrastructure/vector/factory.py 用 importlib.util.find_spec 检查依赖，不在模块导入期导入 qdrant。
- QDRANT_URL 为空 -> vector_store.degraded=true, reason=missing_config:QDRANT_URL，回退 SqliteVectorStore（有 PostgreSQL 时优先 PgVectorStore，失败回退 sqlite）。
- 依赖缺失 -> reason missing_dependency:qdrant_client 并回退；配置 URL 后会做一次轻量 probe()（get_collections，带 2s 级超时），连接失败同样回退并 degraded，不阻塞启动。
- 写入时同步镜像到回退 store，确保后续 qdrant 故障时 sqlite/pgvector 有可用数据。
- 每个操作失败时标记 degraded、通过回调更新 /health.backends.vector_store（requested=qdrant, effective=sqlite/pgvector）、调用 fallback，后续操作直接走 fallback，不抛出到召回/写入主流程。
- 点 id 用 uuid5 由 memory id 派生；payload 保存 item_id、text、metadata 以及可过滤的平铺字段（tenant_id/user_id/project_id/canvas_id/memory_type/status/created_at/updated_at/valid_time/transaction_time 与对应 *_ts epoch）。
- filter_search 支持 tenant_id / user_id / project_id / canvas_id / memory_type / memory_types / status 与 time_range（field 支持 created_at/updated_at/valid_time/transaction_time，也支持直接传 valid_time / transaction_time 过滤）；未知平铺 key 作为 payload 等值过滤。build_qdrant_filter() 可单独做单测。
- Qdrant 绝不是默认依赖；默认 local 路径仍为 SqliteVectorStore。

## 6. 数据与迁移

- memory_item 新增可空列 confidence REAL（V1/V2 既有列与语义不变）；SQLite Database.init_schema() 通过 _ensure_columns 对已有库增量添加，新建库 DDL 也包含。
- migrations/004_v3_memory_intelligence.sql（PostgreSQL）：ALTER TABLE memory_item ADD COLUMN IF NOT EXISTS confidence DOUBLE PRECISION，并补 temporal 索引与 schema_migration 记录；可重复执行。
- 未新增必填字段/表；memory_item 的 valid_time / transaction_time / superseded_by 正式启用；新增状态 decayed 通过既有 status 列表达。
- 密钥只从环境变量读取，持久化/日志/audit_log.detail 中不出现任何 API key、URL 凭据或连接串。

## 7. 降级与可观测矩阵

| 组件 | 触发 | 行为 | degraded 去处 |
|---|---|---|---|
| memory_timeline (graphiti) | 缺 endpoint/key、缺 graphiti_core、HTTP 错误 | 本地字段 supersede/invalidate 继续生效 | backend_status -> /health.backends.memory_timeline、结果 timeline、audit memory.timeline.supersede 仍在 |
| reranker (api) | 缺 base_url/key、请求失败、响应异常 | LocalReranker 排序 | /health.backends.reranker、audit memory.recall degraded 明细 |
| vector_store (qdrant) | 缺 QDRANT_URL、缺 qdrant_client、probe/操作失败 | SqliteVectorStore / PgVectorStore | /health.backends.vector_store + 启动/运行时 backend.degraded audit |
| memory_decay (switch) | 默认 false | 不运行 | 显式函数返回 enabled=false/skipped_reason |

## 8. 测试与验收

- `tests/unit/test_v3_memory_intelligence.py`：配置默认值与 env 解析；slot/冲突/精确重复跳过；Local/Graphiti 时序适配器（含缺配置/缺依赖/失败/成功镜像）；Local/ApiReranker（未配置、失败、成功）；Qdrant filter builder 与 fake client 四方法/失败回退/缺配置；反馈门槛/撤销/过期；衰减判定；时间匹配 helper。
- `tests/integration/test_v3_memory_intelligence.py`：时序 supersede 保留历史并默认排除、冲突->quarantine 与显式 supersedes；混合召回 + valid_time/transaction_time 过滤 + rerank 附加字段；reranker api 未配置降级；hybrid 关闭回退；反馈 importance/confidence、单次 rejected 非禁忌、门槛、撤销、负面记忆防噪；衰减默认关闭、开启后软失效且血缘保留；Graphiti 容器降级后本地 supersede；Qdrant 容器未配置/缺依赖回退仍可写入召回。
- 既有 tests/contract/、V2-3/V2-4 测试与 scripts/demo_flows.py 保持全部通过；ProviderRequest（无 raw_prompt、extra=forbid）、QualityGate.evaluate 9 必需字段、write_evaluate 必需字段与 dedup_relation 既有字段未修改。

## 9. 已知边界

- 冲突检测为本地规则启发式（槽位 + 文本相似度），不调用 LLM；对不确定的冲突进入 quarantine 候选而非直接替代。
- GraphitiTimelineAdapter 使用可选的 Graphiti 风格 HTTP 端点镜像事件；真实 Graphiti 图谱集成仍可通过注入客户端替换，缺失依赖/配置一律显式降级。
- ApiReranker 为懒加载占位实现（OpenAI 兼容 rerank JSON 响应）；不可用时完全回退 LocalReranker。
- 衰减是机会式显式/召回时任务，不引入新后台进程；生产可外部定时调用 apply_decay。

## 10. V3-2 多产品 Harness 版本化 + 模型注册/路由/熔断/降级/配额

### 10.1 配置开关与默认值

以下新增开关默认全部关闭/本地 mock，不配置任何真实后端时原有 local/mock 生成链路完全不变：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `MEMORY_GATEWAY_MODEL_ROUTING_ENABLED` | `false` | 开启后生成前按策略选路；关闭时仍走既有 provider 选择并只做用量统计 |
| `MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY` | `quality` | `quality` / `cost` / `availability` / `balanced` |
| `MEMORY_GATEWAY_MODEL_REGISTRY_PATH` | 空 | 可选注册表路径（单文件或目录）；默认合并 `<base_dir>/configs/models/registry*.json` 的按厂商文件 |
| `MEMORY_GATEWAY_MODEL_FALLBACK_CHAIN` | 空 | 可选逗号分隔 fallback 顺序 `provider:model,provider`；空时按策略排序的其余候选依次尝试 |
| `MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED` | `false` | 按 provider/model 熔断开关 |
| `MEMORY_GATEWAY_CIRCUIT_BREAKER_FAILURE_THRESHOLD` | `3` | 连续失败达到阈值进入 open |
| `MEMORY_GATEWAY_CIRCUIT_BREAKER_COOLDOWN_SECONDS` | `60` | open 冷却时间；到期后 half-open 允许探测 |
| `MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED` | `false` | 强制配额；关闭时仍记录 model_usage 用量（shadow） |
| `MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS` | `86400` | 用量统计窗口 |
| `MEMORY_GATEWAY_QUOTA_MAX_TOKENS` | `1000000` | 窗口内 token 上限（占位） |
| `MEMORY_GATEWAY_QUOTA_MAX_DURATION_MS` | `3600000` | 窗口内时长占位上限 |
| `MEMORY_GATEWAY_QUOTA_MAX_CALLS` | `10000` | 窗口内调用次数上限 |
| `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK` | `false` | 超额时是否允许降级 Mock；false 返回明确 quota_exceeded |
| `MEMORY_GATEWAY_HARNESS_GRAYSCALE_ENABLED` | `false` | 是否启用 canary 灰度选择 |

### 10.2 模型注册表

- 领域模型：`app/domain/models/model_registry.py` 的 `ModelCapabilities`、`ModelEntry`、`ModelRegistry`（字段：provider、model_name、capabilities、price、rate_limit、region、version、status、priority）。
- capabilities 至少覆盖：`max_duration_ms`、`resolutions`、`aspect_ratios`、`supports_audio`、`supports_reference_image`、`supports_first_last_frame`（另有 `min_duration_ms`）。
- 默认注册表：`configs/models/registry.<vendor>.json` 按厂商拆分并由加载器合并（qwen/minimax/kling/seedream/tencent/deepseek/zhipu 及 mock/doubao/seedance）；代码内置 `builtin_model_registry()` 保留兼容回退。
- 加载器：`app/infrastructure/providers/model_registry.py::load_model_registry`。配置缺失/JSON 损坏/空注册表时回退 builtin 并在 `/health.backends.model_registry` 记录 degraded + 脱敏 reason；启动不因注册表问题失败。
- 与现有 `ProviderRegistry` 兼容：`ProviderAdapter.invoke`、`ProviderRequest` 完全未改；注册表只提供元数据。

### 10.3 ModelRouter 端口与策略（能力边界校验）

- 端口：`app/domain/ports/model_router.py::ModelRouter.select(context) -> RoutingDecision`；实现 `app/capabilities/generation/routing/router.py::DefaultModelRouter`。
- 输入 `RoutingContext`：tenant/user/project、product、`preferred_provider` / `preferred_model`、`strategy`、`fallback_chain`，以及 `RoutingRequirements`（duration_ms、resolution、aspect_ratio、requires_audio、requires_reference_image、requires_first_last_frame）。
- 能力边界不满足时跳过候选并在 `RoutingDecision.attempts` / 响应 `routing.selection_attempts` 记录原因（如 `duration_ms_exceeds:...`、`resolution_unsupported:...`、`aspect_ratio_unsupported:...`、`audio_not_supported`、`reference_image_not_supported`、`first_last_frame_not_supported`）。
- 也跳过 status 非 active、未配置 provider（provider_unconfigured）、熔断 open（circuit_open）、配额超限候选。
- 策略评分：
  - `quality`：priority + 能力支持广度优先（高优先级/高能力匹配）；
  - `cost`：按 `price.per_second * duration + price.per_1k_tokens` 占位估算成本升序；
  - `availability`：健康/半开/closed 状态优先于熔断/不健康，同档按 priority；
  - `balanced`：0.5*priority_norm + 0.3*cost_inverse_norm + 0.2*availability_rank。
- 偏好：`preferred_model` / `preferred_provider`（来自 request.model、options.provider/model、MEMORY_GATEWAY_PROVIDER 非 mock 配置或 Harness profile provider）匹配的候选优先；不匹配但仍合格者作为 fallback 保留。非法 strategy 回退 quality 并 degraded。
- 默认所有候选都不满足时无 selected（degraded + reason）；开启 `provider_fallback_to_mock` 时可回退 mock 候选。

### 10.4 熔断器（每 provider/model）

`app/capabilities/generation/routing/circuit_breaker.py::CircuitBreaker`：closed → 连续失败达到阈值 → open；冷却时间到后 half-open，允许探测；探测成功回 closed 并清零，探测失败回 open。open 状态的模型在路由阶段被跳过（reason `circuit_open:open`），不会调用其 provider。

- 熔断状态写入 `/health.circuit_breaker` 快照与 `/health.backends.circuit_breaker`（open 时 degraded=true，reason `circuit_open:<key>`），并写审计 `provider.circuit.open` / `provider.circuit.closed`（任务内也会记录一次 task trace 的 `provider.circuit.open`）；detail 不含密钥。
- 默认 `MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED=false`，不改变任何现有行为。

### 10.5 Fallback 链与显式降级

- 路由器产出按策略排序的候选列表（`RoutingDecision.candidates` / `fallbacks`）；编排器按顺序尝试，失败记录 attempt 后继续下一个候选（最多 6 次）。
- 配置的 `MEMORY_GATEWAY_MODEL_FALLBACK_CHAIN` 在不改变策略首选的前提下，对其余候选按链顺序优先排列。
- 候选全部失败：若 `provider_fallback_to_mock=true` 且尚未试 mock，尝试 MockProvider 并显式标注 degraded（reason `fallback_to_mock:all_providers_unavailable`）；否则返回 `GatewayError(code=provider_unavailable, status_code=503)`，details 带 attempts/routing/last_error。
- 主候选失败后成功：`routing.reason=fallback_after_failure:<failed_key>`，`routing.degraded=true`，`provider_response.metadata.degraded=true`，最终状态按既有语义为 `succeeded_with_suspect`，不伪造纯成功。
- 缺配置/缺依赖/缺密钥时：模型路由默认关闭；开启路由但真实 provider 未配置时只选出 mock 并 degraded（reason `fallback_to_mock:no_available_provider`），或显式返回 provider_unavailable。
- 关闭路由且熔断/配额都关闭时，既有 provider 选择/错误透传（如 503 `provider_config_error`）逐字保留。

### 10.6 配额

- `app/capabilities/generation/routing/quota.py::QuotaService` 以 SQLite/PostgreSQL 表 `model_usage` 记录每次调用（tenant/user/project、provider、model、token_count、duration_ms、cost_placeholder、status）。
- 用量按 `tenant_id`、`project_id`、`user_id` 维度聚合最近 `MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS` 秒；`/api/v1/quota/usage` 返回 `usage`、`limits`、`remaining`、`dimensions`、`exceeded`、`enforced`、`reason` 等。
- 默认 `MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED=false`：只记录，不阻止，不改变 demo。
- 开启后调用前检查任一维度是否 `calls >= max_calls` / `tokens >= max_tokens` / `duration_ms >= max_duration_ms`：
  - `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK=false`（默认）：阻止调用并返回 429 `quota_exceeded`，details 带 `quota_state`，审计 `model.route.quota_exceeded`；
  - `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK=true`：仅降级 Mock，显式 `degraded=true`、`routing.reason=quota_fallback_mock`，状态 `succeeded_with_suspect`。
- token 取 provider metadata.usage（total_tokens / prompt+completion），否则用确定性占位估算（len(prompt)//4）；duration_ms 取请求 params.duration_ms；cost_placeholder 取自选中候选 price 估算。

### 10.7 多产品 Harness 版本化、灰度与回滚

- `HarnessProfile` 新增字段：`harness_version`（=version 兼容）、`model_name`、`status`（active/canary/deprecated/disabled）、`scope_type`（global/tenant/user/ratio）、`user_id`、`rollout_ratio`（0-1）；已有 product/model_version/provider/capabilities/prompt_template/param_mapping/negative_constraints/sync_rules/retry_policy/is_active/tenant_id 保留。
- DB 表 `product_harness_profile` 增量列：model_name、status、scope_type、user_id、rollout_ratio（均有默认值，兼容旧行）。
- 选择器 `HarnessEngine.select(product, tenant_id, user_id, override_version, override_profile_id, grayscale_enabled)`：
  1. 显式 override（options.harness_version / options.harness.profile_id / harness_profile_id）→ 非 disabled 匹配版本，reason=override；override 不存在/disabled → degraded 并继续正常选择。
  2. 作用域匹配（global/tenant/user/ratio）；默认只考虑 active 版本，按 user > tenant > global 的具体度与 created_at 取最新。
  3. `grayscale_enabled=true` 时，canary 版本按 `stable_bucket(tenant_id,user_id,product,version)=int(sha256(...)[:8],16)/0xFFFFFFFF < rollout_ratio` 确定性选中（reason=canary）；scope_type=ratio 的 active 行同规则。
  4. 无可用 active/canary → 回退默认 Harness（配置文件或代码内置 seedance_mock profile），reason=fallback_default、degraded=true、degradation_reason=`no_available_harness_profile`，并审计 `harness.selection.degraded`。
- 选择结果写入：response.harness_selection、`prompt_enhancement_run.selection_json` + harness_profile_id/harness_status、`generation_task.harness_selection_json`（同时 result_json 也包含）、audit `prompt.enhanced.harnessed.validated` 的 harness_selection。
- 管理服务 `HarnessAdminService`：list_profiles（tenant 隔离：无 tenant 只返回 global；有 tenant 返回 global+该 tenant）、register_profile、set_status（支持 active/canary/disabled/deprecated）、activate、rollback（恢复旧版本 active，并把同 product/scope 的 active+canary 旧版本置 deprecated）、compare（按字段比较关键差异）。
- 约束校验仍使用选中 profile 的 capabilities（新增：选中 profile 显式 `supports_audio=false` 而请求音频、显式 `supports_reference_image=false` 而有 references、显式 `supports_first_last_frame=false` 且请求首尾帧 → 校验失败 422）；校验、Harness 渲染与映射仍全部在 ProviderRequest 构造之前。
- `ProviderRequest` 字段仍只有 task_id/trace_id/provider/model/prompt/params/metadata，extra=forbid；映射器仍剔除 raw_prompt；路由只改 provider/model 与 metadata 路由原因，不加入 raw_prompt。

### 10.8 可选新增 API（/api/v1 下，向后兼容）

- `GET /api/v1/models/registry`（可选 provider/status 过滤）→ 注册表 models/items、source、degraded、strategy。
- `GET /api/v1/harness/profiles`（product/tenant_id/status）→ items/count；tenant_id 缺失时仅返回 global，保证租户隔离。
- `GET /api/v1/harness/profiles/compare?product=&from_version=&to_version=&tenant_id=`（兼容 from/to、base_version/target_version 别名）→ changed_fields/differences/equal。
- `GET /api/v1/harness/profiles/{profile_id}`；`POST /api/v1/harness/profiles`（注册/更新版本）；`POST /api/v1/harness/profiles/{profile_id}/activate?status=active|canary|disabled`（支持 JSON body status/tenant_id）；`POST /api/v1/harness/profiles/{profile_id}/rollback`。
- `GET /api/v1/quota/usage?tenant_id=&project_id=&user_id=` → 配额用量/限制/维度/是否超限。
- 生成响应兼容性：既有必需字段不变；追加可选 `routing`（selected_provider/selected_model/reason/fallbacks/attempts/selection_attempts/strategy/degraded/degradation_reason）、`harness_version`、`harness_selection`、`quota_state`、`degraded`；`provider_telemetry` 追加 routing_reason/route_target_*/routing_cost_placeholder/routing_degraded。`/health` 增加 `circuit_breaker` 与 `model_routing` 可选字段（含配额/灰度开关状态）。

### 10.9 数据与迁移

- `migrations/005_v3_2_routing_harness.sql`（PostgreSQL，可重复执行）：generation_task 增 routing_json/quota_state_json/harness_selection_json；prompt_enhancement_run 增 harness_profile_id/harness_status/selection_json；product_harness_profile 增 model_name/status/scope_type/user_id/rollout_ratio；新建 model_usage 与索引。SQLite `SCHEMA_SQL` 与 `_ensure_columns` 同步增量。
- 所有密钥仍只从环境变量读取，不写入 DB/日志/audit_log.detail；路由/熔断/配额事件 detail 仅记录 provider/model/key/计数/原因。

### 10.10 V3-2 测试与验收

- `tests/unit/test_v3_2_routing_harness.py`：配置默认/env、注册表默认条目与字段、注册表缺失/损坏回退 builtin+degraded、能力边界六项、四策略选择、偏好与能力不匹配跳过、熔断 closed/open/half-open/closed 与路由跳过、按维度配额、Harness 版本/灰度 bucket/override/compare/rollback/tenant 隔离、成本估算。
- `tests/integration/test_v3_2_routing_harness.py`：默认链路追加字段与管理端点、开启路由本地 mock 回退 degraded、假 provider 主失败→次成功 fallback、熔断 open 跳过、无 raw_prompt 进 ProviderRequest、配额超额 429 与 fallback_to_mock 降级、Harness canary/override/compare/rollback/disabled 回退/租户隔离、注册表缺失启动回退、选中 Harness 能力边界 422。
- 既有 contract、V2-3/V2-4、V3-1 测试与 `scripts/demo_flows.py` 保持全部通过；`ProviderRequest` 无 raw_prompt 且 extra=forbid 不变。

## 11. V3-3 反复拆解增强 / 跨视频语义去重 / SemanticJudge / 失败模式与自动重试

### 11.1 配置开关与默认值

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `MEMORY_GATEWAY_RECURSIVE_DECOMPOSE_ENABLED` | `true` | 递归拆解开关 |
| `MEMORY_GATEWAY_INCREMENTAL_DECOMPOSE_ENABLED` | `true` | 增量拆解开关；关闭时显式 incremental 请求返回 422 |
| `MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED` | `true` | 片段级向量语义去重开关 |
| `MEMORY_GATEWAY_SEMANTIC_DEDUP_DUPLICATE_THRESHOLD` | `0.92` | 语义重复阈值 |
| `MEMORY_GATEWAY_SEMANTIC_DEDUP_SUSPECT_THRESHOLD` | `0.78` | 语义灰区阈值 |
| `MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND` | `mock` | `mock` / `evalytic` / `api` |
| `MEMORY_GATEWAY_AUTO_RETRY_ENABLED` | `false` | 自动重试开关 |
| `MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS` | `2` | 最大自动重试次数（不含首次） |
| `MEMORY_GATEWAY_FAILURE_MODE_LIBRARY_PATH` | 空 | 可选 failure mode JSON 路径；默认 `configs/quality/failure_modes.json` |
| `SEMANTIC_JUDGE_API_KEY` | 空 | 仅环境变量读取，不入库/日志/audit detail |
| `SEMANTIC_JUDGE_BASE_URL` | 空 | SemanticJudge API 端点 |
| `SEMANTIC_JUDGE_MODEL` | 空 | SemanticJudge 模型名（默认 semantic-judge） |

### 11.2 反复拆解增强与版本树

- scope 扩展：`scene_index` / `scene_indices` / `shot_index` / `shot_indices` / `shot_pairs` / `segment_id` / `segment_ids` / `start_ms` / `end_ms` / `time_range`（dict 或 [start,end]）。`segment_ids` 查 segment 表解析为 scene/shot 目标；只处理命中范围的场景/镜头，不重复处理未变化片段。
- 项目作用域从 task / options / scope_json / video / video.metadata 读取 project_id、canvas_id；片段向量 metadata 与语义去重过滤同时带 tenant_id/user_id/project_id/canvas_id/memory_type。
- 递归：`RecursiveNode` 支持 `recursive_granularity` / `granularity` = `scene`（默认）/`shot`/`segment`；`shot` 按 shot 生成 child scope（scope_type=shot, scene_index, shot_index），`segment` 额外带 `segment_id`；`plan_children` 生成对应 idempotency_key（`parent:shot:scene:shot` / `parent:segment:<id>`）。递归子任务保留 parent_task_id / depth / scope_json / pipeline_version / idempotency_key；队列模式下经 `QueueTaskEngine.submit` 提交 Worker 执行，同步模式保持直接执行。
- 结果追加可选字段：`reused_segment_count`、`recomputed_segment_count`、`reused_segment_ids`、`semantic_duplicates_detail`；带 parent 的重拆结果追加 `diff_summary`；`counts` 追加 semantic_duplicates / reused_segments / recomputed_segments（既有键不变）。
- 版本树/对比：新增 `app/capabilities/media/video/versioning.py::VideoVersionService` 与可选端点 `GET /api/v1/videos/{video_id}/version-tree`、`GET /api/v1/tasks/{task_id}/version-tree`、`GET /api/v1/tasks/{task_id}/diff?against_task_id=`；返回 task 节点（parent_task_id/depth/trigger_type/pipeline_version/scope_json/counts/quality_summary）、lineage edges、按场景/镜头逻辑键的片段新增/删除/变更、摘要差异、质量分差异（average_delta、changed_fields、diff_summary）。

### 11.3 跨视频 / 跨片段语义去重

- 新层位于现有分层顺序末尾：文件 SHA256 → proven-audit 片段指纹 → 文本精确/近重复（MemoryService.dedup check_memory）→ 向量语义（本层）。
- 实现：`app/capabilities/media/dedup/semantic.py::check_semantic_segment` + `Deduplicator.check_semantic_segment`；VideoPipeline 在每个 shot 摘要生成后、写入 embedding 前调用（避免自命中）。使用 VectorStore.search TopK（默认20），过滤 tenant_id / project_id / canvas_id / memory_type。
- 判定：similarity >= duplicate_threshold → duplicate；>= suspect_threshold → suspected_duplicate（human_review_required=1，进入 dedup_relation 审核队列）；否则 unique。写 dedup_relation：level=`semantic`（兼容既有一层值）、dedup_level=`semantic_segment`、source_type/candidate_type=`segment`、similarity、time_offset_ms、source_segment_range/target_segment_range（JSON 含 segment_id/video_id/start_ms）、decision；不物理删除任何 segment/memory。
- 跨视频/同视频不同片段均可命中；跨租户/跨项目/跨画布/跨 memory_type 不命中。片段 metadata 记录 semantic_dedup_decision / semantic_dedup_similarity / semantic_duplicate_of_segment_id / semantic_dedup_relation_id；结果 semantic_duplicates_detail 带明细。

### 11.4 SemanticJudge 可选适配

- V2-4 的 Text LLM Judge（instruction_following/hallucination_free/topic_relevance/format）、VLM Judge（text_to_image/text_to_video/character_consistency/style_consistency/first_last_frame_consistency）、CrossModal Judge（cross_modal_consistency）统一由可选后端构建。
- `app/infrastructure/quality/semantic_judge_adapters.py`：`ApiSemanticJudge`（懒加载 httpx，Base URL+API Key+Model，支持 OpenAI chat/completions 或直接 verdict JSON）、`EvalyticSemanticJudge`（懒加载 importlib 检查 evalytic/evalytic_sdk/strands_agents_evals 并调用 judge/evaluate/score）、`build_semantic_judge_runtime`。
- 语义开关为 mock 时完全沿用 V2-4 既有 quality_judge/vlm_judge Mock/LLM 路径；为 api/evalytic 时统一构建三 Judge。缺密钥/缺依赖/不支持后端 → runtime degraded=True，使用传入的 Mock fallback 并加入 DeepJudge degraded_judges；`/health.backends.semantic_judge` 记录 requested/effective/degraded/reason。运行时异常由 DeepJudge 既有逻辑捕获 → `details.deep_judge.degraded=true, fallback=fast_gate`，外层 QualityGate 必需字段不变，decision 仍由 FastGate+DeepJudge 策略决定。

### 11.5 失败模式库与自动重试

- `configs/quality/failure_modes.json` + `app/capabilities/media/quality/failure_modes.py::FailureModeLibrary`：覆盖违和感/错位/音画不同步/穿模/闪烁/多余肢体/字幕乱码/文本幻觉/图像畸变/音频噪声/跨模态不一致/拆解产物低质等；映射 rewrite_prompt、reduce_motion、change_seed、split_scene、regenerate_audio、re_align_subtitle、re_inject_memory、local_rerun、human_review；缺配置/损坏回退内置库并 degraded（backend status `failure_mode_library`）。
- QualityGate 通过 `failure_mode_library.resolve(failure_modes)` 决定 quality_result.retry_action，并在 `details.failure_mode_resolution` 写入 matched/retryable/source；decision/必需字段不变。
- 自动重试默认关闭（`MEMORY_GATEWAY_AUTO_RETRY_ENABLED=false`）。开启后仅在 `response.status == failed_quality_gate` 且 `quality_result.decision == fail` 且所有 failure_modes 在库中 retryable 且 action 非 human_review/none 时触发；重试次数受 `MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS` 限制（从 retry_count=0 起最多生成 N 个重试任务）。安全合规（内容安全风险 blocked 等）、配额耗尽、配置错误等 non-retryable 失败直接返回并审计 `generation.retry.declined`；次数耗尽审计 `generation.retry.exhausted`。
- 每次重试均以新 GenerationTaskRequest 递归调用完整 `run_generation`：重新 Prompt 解析→增强→记忆召回注入→Harness 选择/渲染→约束校验→质量预检→路由→ProviderRequest→质量评估，**不绕过任何增强/校验/路由**；任务记录 parent_task_id（task_run.depth 递增、trigger_type=auto_retry）、lineage relation `auto_retry_of`、response.retry_count/retry_reason/root_task_id/auto_retry，并审计 `generation.retry.scheduled`。
- 兼容说明：旧 `simulation_mode=quality_fail` 会把内容安全风险标签也加入失败列表，但若 safety.blocked=false（并非真实安全拦截），自动重试判断会忽略该合成标签；真实 safety.blocked=true 仍不可重试。

### 11.6 测试与兼容

- 新增 `tests/unit/test_v3_3_recursive_dedup_judge.py` 与 `tests/integration/test_v3_3_recursive_dedup_judge.py`：配置/env、failure library、semantic segment dedup（duplicate/灰区/unique/跨租户隔离/不物理删除）、SemanticJudge 适配与降级、递归 shot/segment plan、局部重拆复用与版本树 diff、跨视频语义去重、SemanticJudge 缺配置集成、自动重试开关/次数/完整增强链路/不可重试。
- 不新增 DB 必需列/表（复用 dedup_relation 既有字段与 segment/lineage/task_run）；`ProviderRequest`、`QualityGate.evaluate` 必需输出字段、`write_evaluate` 与 `dedup_relation` 既有必需字段未修改；既有 contract/V1/V2/V3-1/V3-2 测试与 demo 保持通过。


## 12. V3-4 离线回归评估 / 阈值校准 / 人工复核反馈回流 / 影子评估

### 12.1 配置

`MEMORY_GATEWAY_OFFLINE_EVAL_BACKEND=mock|vlmeval|api`（默认 mock）、`MEMORY_GATEWAY_OFFLINE_EVAL_DATASET_PATH=`、`MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED=false`、`MEMORY_GATEWAY_SHADOW_EVAL_ENABLED=false`、`MEMORY_GATEWAY_SHADOW_EVAL_SAMPLE_RATE=0.0`、`OFFLINE_EVAL_API_KEY=`、`OFFLINE_EVAL_BASE_URL=`、`OFFLINE_EVAL_MODEL=`。密钥只从环境变量读取，不写库/日志/audit detail。

### 12.2 离线回归评估

- 端口 `app/domain/ports/offline_eval.py::OfflineRegressionEvaluator`；本地回退 `app/capabilities/governance/eval/offline.py::LocalOfflineRegressionEvaluator` 复用现有 `QualityGate` 对内置 4 条样例（或指定数据集）规则评估，输出 `metrics`（pass/suspect/fail 比例、failure_modes 分布、cross_modal_consistency_avg、dedup_hit_rate、dedup_false_positive_rate、avg_latency_ms/cost_placeholder）与 `details` 逐用例明细；无配置/数据集缺失/无效时回退内置样例并在 run 中 `degraded=true` 及 reason，写 audit `eval.offline.run`（degraded 为 warning），不影响主链路。
- 版本输入：pipeline_version、harness_version、model_version、prompt_template_version、quality_gate_version、threshold_config；持久化 `offline_eval_run` 与 `offline_eval_sample`。可选 `vlmeval` 通过 `importlib.util.find_spec` 检测并懒加载，`api` 通过懒加载 httpx 调用；缺依赖/缺密钥/调用异常回退本地 Mock，并显式 degraded。
- 新增可选端点：`POST /api/v1/eval/offline-runs`、`GET /api/v1/eval/offline-runs/{run_id}`、`GET /api/v1/eval/compare?baseline_run_id=&candidate_run_id=`；compare 返回基线/候选版本与指标、metric_deltas、failure_mode_deltas、regressions/improvements/regressed 与 changed_versions。

### 12.3 阈值校准

- `app/capabilities/governance/eval/calibration.py::CalibrationService`：仅在 `threshold_calibration_enabled=true` 时生成 suggestion 记录（默认关闭时 GET 返回 enabled=false、无新记录）。基于已复核 dedup_relation 的 similarity/label 计算 semantic_dedup duplicate/suspect 阈值；基于 offline_eval_sample 的人工 label 与 quality_score 计算 quality_pass/suspect 阈值；基于 failure_mode_stat / 最近离线 run 分布生成 failure_mode_weights 占位。记录 sample_count、baseline、suggested、expected_impact（含 changes/evidence/confidence）、审计 `calibration.suggested`。
- 不自动改运行中阈值。`POST /api/v1/calibration/apply` 必须显式给出/选择已有 suggestion，写 `threshold_config` active（旧 active superseded）并标记 calibration applied，记录 applied_by/applied_at，审计 `calibration.applied`；active config 供后续 offline run 的 threshold_config 默认使用。

### 12.4 人工复核反馈回流

- 保留 GET `/api/v1/quality/reviews`；新增 POST `/api/v1/quality/reviews`、POST `/api/v1/quality/reviews/{item_id}/decision`（也兼容 POST `/api/v1/quality/reviews/{item_id}` 与 query 参数）和 GET `/api/v1/quality/reviews/actions`。支持 kind=quality_evaluation（pass/fail/suspect/override/keep）、dedup_relation（keep/duplicate/unique/pass/fail）、memory_candidate（promote/reject/keep/pass/fail）。
- 每次动作：`human_review_action` 记录 reviewer/时间/previous/new/reason/detail；审计 `quality.review.decided`；写 `offline_eval_sample`（label_source=human_review、source_type=review:<kind>）；quality_evaluation 只补 `reviewed_decision/review_note/reviewed_by/reviewed_at` 并清 human_review_required，原 decision/评分/记录不删除不改写（dedup_relation 复用 reviewed_decision/review_note）；调用 `MemoryService.feedback`（adopted/corrected/rejected，detail 带 confidence 默认 0.8，复用现有次数/置信度门槛，不单次永久生效）；累计 `failure_mode_stat` 命中与 retry_action。

### 12.5 影子 / AB 指标准备

- `app/capabilities/governance/eval/shadow.py::ShadowEvalService` 默认 disabled（`shadow_eval_enabled=false` 或 sample_rate=0 时不抽样）；开启后按 task/tenant/user 的确定性 hash bucket 对比 sample_rate，或 `options.shadow_eval=true` / shadow_eval_requested / ab_test 显式标记强制记录。`shadow_eval_record` 记录 reason/bucket/primary 与 shadow 的 decision/score、primary/candidate harness/model 字段及 result JSON；audit `shadow.eval.recorded`，metrics 计数 `shadow.eval.recorded`。
- Orchestrator 在主响应构建完成后调用 `_maybe_record_shadow_eval`，仅在配置允许时记录；不修改主 response/provider input（无 shadow_eval 字段）；若指定 `options.shadow_harness_version` 会尝试用候选 Harness profile 重新渲染/质量评估（异常回退主结果记录），candidate_model 仅记录字段。`GET /api/v1/eval/shadow` 查询记录；`/metrics` 追加 offline_eval/calibration/review_feedback/reviews/shadow_eval 计数。

### 12.6 兼容与验证

- 新增表均带默认值/可空：offline_eval_run/offline_eval_sample/threshold_calibration/threshold_config/human_review_action/failure_mode_stat/shadow_eval_record；quality_evaluation 新增可空 reviewed_decision/review_note/reviewed_by/reviewed_at；迁移 `006_v3_4_eval_feedback_shadow.sql` 与 SQLite `_ensure_columns` 同步。
- 未改 `ProviderRequest`、`QualityGate.evaluate` 必需输出字段、`write_evaluate` 既有字段、`dedup_relation` 既有必需字段、既有 /api/v1 路径与必需响应字段。新增测试 `tests/unit/test_v3_4_eval_feedback_shadow.py`、`tests/integration/test_v3_4_eval_feedback_shadow.py`。

