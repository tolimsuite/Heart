# memory-gateway 使用与导航（V1 基线 → V7-1）

> 文档状态：**现行使用入口**（与根级 OpenSpec 规范体系对齐）。行为以 `openspec/specs` 为准，契约以 `docs/v1-contracts.md` 为准，总体架构以 `docs/architecture-overview.md` 为基线；本文件保留启动、demo、测试、aid-studio 本地接入命令及功能使用说明，不复制架构全文。

## 文档地图与 OpenSpec 工作流

| 想知道什么 | 先看 |
|---|---|
| 各能力域的必达行为（正常/降级/拒绝） | [openspec/specs/memory-gateway/](../openspec/specs/memory-gateway/)（10 域）与 [openspec/specs/aid-studio/](../openspec/specs/aid-studio/)（4 域） |
| API 路径/请求/必需响应字段与组件冻结 | [docs/v1-contracts.md](docs/v1-contracts.md) |
| 三层架构、模块职责、边界与选型 | [docs/architecture-overview.md](docs/architecture-overview.md) |
| 目录/依赖/契约/测试/安全/命名规范与文档分层 | [docs/engineering-standards.md](../docs/engineering-standards.md) |
| 历史版本为什么这么设计（V2/V3/V4） | [docs/v2-design.md](docs/v2-design.md)、[docs/v3-design.md](docs/v3-design.md)、[docs/v4-design.md](docs/v4-design.md)（历史演进记录） |
| 交付审计、上线检查表、已知限制 | [docs/final-delivery-audit.md](docs/final-delivery-audit.md) |
| 生产就绪验收（V5-2） | [docs/v5-2-production-readiness.md](docs/v5-2-production-readiness.md) |
| 持久化任务队列与独立 Worker（V5-3） | [docs/v5-3-durable-task-queue.md](docs/v5-3-durable-task-queue.md) |
| 可观测性与阈值告警（V5-4） | [docs/v5-4-observability-alerting.md](docs/v5-4-observability-alerting.md) |
| 数据治理与规模化基线（V6-1） | [docs/v6-data-governance-capacity.md](docs/v6-data-governance-capacity.md) |
| 高级能力补强与容量探针（V6-2） | [docs/v6-2-advanced-capabilities.md](docs/v6-2-advanced-capabilities.md) |
| 真实 AI 节点适配器与 mock 契约（V7-1） | [docs/v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md) |
| OpenSpec 配置与规则 | [openspec/config.yaml](../openspec/config.yaml) |
| 变更记录（proposal / design / tasks / specs 增量） | [openspec/changes/](../openspec/changes/)（V5-1、V5-2、V5-3、V5-4、V6-1、V6-2、V7-1 已完成） |
| 配置默认值/迁移清单 | [.env.example](.env.example)、[migrations/README.md](migrations/README.md) |
| aid-studio 接入说明（仅规划占位，当前未接线） | [memory-gateway 接入说明](../../aid-studio/doc/memory-gateway-integration.md) |

**OpenSpec 工作流（详见 engineering-standards 第 7 节）**：`explore → propose → review → apply → verify → archive`。新需求先在 `openspec/changes/<change-id>/` 写 proposal（能力域/契约/local/demo 影响/风险与回滚）、design（目录落位/依赖方向/迁移/降级）、specs（Requirement + Scenario，覆盖正常/降级/拒绝）与 2–5 分钟粒度的 tasks；评审通过后才实现；验收运行 `pytest -q` 与 `scripts/demo_flows.py`，接受后将 specs 增量合并回 `openspec/specs/` 并归档变更。本文档其余章节中的 V1–V4 演进叙述属于历史使用/功能说明，与 openspec/specs、v1-contracts 或 architecture-overview 冲突时，以三者为准。

> **当前状态（2026-12-18）**：V1 基线已演进到 V7-1。默认 `MEMORY_GATEWAY_TASK_ENGINE=synchronous`，可选旧 `queue`（进程内）与 `durable`（数据库租约队列 + 独立 Worker）；V5-2 增加 PG 迁移执行器与生产 preflight，V5-4 增加 Prometheus 文本导出与 `/alerts` 阈值告警；V6-1 接通质量/记忆策略阈值，新增归档恢复/清理接口与单进程容量探针（docs/v6-data-governance-capacity.md）；V6-2 补上 quality pass 阈值的显式激活路径、多模态检索过滤、KG 邻域查询、真实 PDQ 视频指纹与 PG/并发探针；V7-1 做好 Doubao caption/LLM summary/embedding 真实节点适配器，当前 mock 契约验证，后续手动配置 DOUBAO_API_KEY 与模型即可启用。**aid-studio 最小接入仅是规划占位，当前没有具体实现/接线代码，已按用户要求暂缓（不是剔除）**。

V1 最小可运行版本：实现三层架构中的“中间框架层”，向上承接 aid-studio 本地画布工作台请求，向下通过 Mock Provider 模拟豆包、Seedance 等上游能力。

> V2-3 可选后端：PostgreSQL/pgvector、Mem0、Redis、MinIO/S3；V2-4 分层门禁/指标层/安全与可观测；默认仍为 local/sqlite + rule/mock。

## 一、V1 架构简图

```mermaid
flowchart LR
  subgraph CLIENT["C 端工作台层"]
    WB["AI 生成画布工作台<br/>Web / App / 画布节点"]
  end

  subgraph GATEWAY["中间框架层：记忆增强 AI 编排网关"]
    GW["接入网关<br/>租户 / 会话 / trace"]
    ORCH["请求编排器"]
    PE["Prompt 解析 / 增强<br/>记忆注入 / Product Harness / 校验"]
    MEM["记忆服务<br/>召回 / 写入评估 / 更新 / 遗忘"]
    VP["视频反复拆解<br/>preprocess → … → recursive"]
    GOV["治理与去重<br/>过滤 / 清洗 / 脱敏 / 评分"]
    PR["Provider Adapter<br/>Mock Provider"]
    QG["多模态质量与安全门禁<br/>文本/图像/音频/视频/字幕/跨模态/拆解产物"]
    RP["响应后处理<br/>标准化 / 引用 / 审计"]
    STORE[("SQLite（含 vector_index）+ 本地对象存储")]
  end

  subgraph PROVIDER["上游 AI 供应商层"]
    LLM["豆包等 LLM"]
    VIDEO["Seedance 等视频生成"]
    OTHER["其他模型 / API"]
  end

  WB --> GW --> ORCH
  ORCH --> MEM
  ORCH --> PE
  PE --> PR --> QG --> RP --> WB
  ORCH --> VP
  VP --> GOV --> MEM
  MEM <--> STORE
  PR <--> LLM
  PR <--> VIDEO
  PR <--> OTHER
```

三层定位：

| 层 | 职责 |
|---|---|
| C 端工作台层 | 用户交互、画布节点、发起生成或拆解请求、展示结果 |
| 中间框架层 | 本次实现：鉴权占位、编排、记忆、Prompt 增强、Harness、拆解、治理去重、模型路由、多模态质量与安全门禁、审计 |
| 上游 AI 供应商层 | V1 用 Mock Adapter 模拟；保留真实 Provider 接口 |

## 二、核心设计

### 1. 原始 Prompt 不直通上游

`GenerationOrchestrator` 固定执行：

```text
raw_prompt
→ PromptParser（结构化字段）
→ PromptEnhancer（通用增强）
→ MemoryService.inject（记忆注入）
→ HarnessEngine.render（产品模板 + 参数映射 + 负向约束 + 音画同步规则）
→ PromptValidator（非空 / 能力范围 / 音画同步 / 已增强）
→ ProviderRequestMapper
→ ProviderAdapter.invoke
```

`ProviderRequest` 数据模型本身没有 `raw_prompt` 字段，且默认 `extra="forbid"`，从代码层阻断原始 Prompt 直通。

### 2. 记忆不是被动存储

`MemoryService` 提供：

- `recall(query, tenant_id, user_id, project_id, canvas_id, scope)`：关键词 + 向量模拟融合排序。
- `inject(memory_refs, prompt_schema)`：把记忆引用和摘要注入 Prompt 结构。
- `write_evaluate(content)`：判断是否值得记、记忆类型、重要性、TTL。
- `update_merge(memory_id, new_content)`：版本化更新 / 合并。
- `forget(memory_id)`：标记失效。
- `feedback(task_id, adopted/corrected/rejected)`：把反馈写回记忆重要性。

记忆类型：`working_memory`、`session_memory`、`user_profile`、`project_memory`、`knowledge_memory`、`artifact_memory`、`negative_memory`。

### 2.1 记忆防污染与写入准入（Memory Admission & Pollution Control）

记忆库不是“所有输入都写”。`MemoryService.write_evaluate` 必须先完成输入分类路由，再决定是否进入记忆写入链路。

#### 2.1.1 输入分类路由

- `chitchat` / `test` / `invalid`：闲聊、测试、无意义输入，直接丢弃，不写记忆。
- `ephemeral_instruction`：一次性临时指令，只写 `working_memory` / `session_memory`，短 TTL，不进长期记忆。
- `candidate_memory`：候选长期记忆，进入 `write_evaluate`。
- `system` / `harness` / `enhanced_prompt`：系统提示、Harness 模板、增强后 Prompt，禁止作为用户记忆写入。
- `failed` / `rejected` / `low_quality`：失败、被拒绝、低质量生成，默认不写长期记忆，可进入负面候选并标记待审核。
- `sensitive` / `violation`：敏感违规内容，拦截并审计。

#### 2.1.2 write_evaluate 必须输出

- `worth_remembering`
- `memory_type`
- `scope`：`session` / `canvas` / `project` / `user`
- `importance`
- `confidence`
- `ttl_at`
- `source_type`
- `pollution_risk`
- `decision`：`accept` / `quarantine` / `reject`

#### 2.1.3 暂存 / 隔离区

- 灰区或低置信度写入 `memory_candidate` / quarantine，不参与主召回。
- 用户再次确认、复用或人工审核后才晋升主记忆。
- 超时 / 低质自动丢弃。
- 支持按 `task_id` / `batch_id` 撤销写入。

#### 2.1.4 禁止回灌污染

- `enhanced_prompt` / `harness_template` / `system_prompt` 不得写入用户记忆。
- 上游响应必须过质量门禁且带 `source` / `confidence` 才可写。
- 模型摘要 / 标签低置信度只能进入暂存区。

#### 2.1.5 负面记忆防噪

- 单次拒绝不直接永久生效。
- 需次数 / 置信度门槛，可撤销、可过期。
- 区分“本次拒绝”与“长期禁忌”；`negative_memory` 默认进入隔离候选，确认后才晋升。

#### 2.1.6 指标与审计

记录写入拒绝率、暂存晋升率、冲突率、用户删除率、召回噪声率；同时保留 `audit_log` / `trace_id`，支持按 `task_id` / `batch` 撤销写入。

对应接口：`GET /api/v1/memory/candidates`、`POST /api/v1/memory/candidates/{id}/promote`、`POST /api/v1/memory/revoke`、`GET /api/v1/memory/metrics/summary`。

### 3. 视频反复拆解

拆解任务固定支持：

- `task_run`：统一任务记录，含 `parent_task_id`、`depth`、`pipeline_version`、`scope_json`、`trigger_type`、`idempotency_key`。
- `video_decomposition`、`segment`、`artifact`：拆解结果、画面片段、关键帧等产物。
- 管线节点：`preprocess → scene_detect → keyframe → asr → ocr → summarize/entity → embedding → recursive`，每个节点都有输入/输出 Pydantic Schema 和可替换的 `PipelineNode` 接口。
- `rerun`/`recursive`：新任务不覆盖旧任务，写入任务血缘和版本信息。

### 4. 治理与去重

入库前固定执行：

```text
过滤空/低质 → 清洗时间戳/空白 → 脱敏手机号/邮箱/URL
→ 质量评分
→ 文件 SHA256
→ proven-audit 片段级检测（V1 Mock）
→ 文本归一化 + SHA256 精确去重
→ 轻量 SimHash/Jaccard 近重复
→ 向量余弦语义相似
→ 灰区审核
→ 写 dedup_relation（不物理删除）
```

分层顺序固定为：**文件 SHA256 → proven-audit 片段级检测 → 文本/语义去重**。去重作用域必须带 `tenant_id` / `project_id` / `canvas_id` / `memory_type`，不能跨租户；不物理删除，保留 `duplicate_of` 与 `dedup_relation`。

`dedup_relation` 至少保留 `dedup_level`、`similarity`、`time_offset_ms`、`source_segment_range`、`target_segment_range`、`decision`；灰区进入 `suspected_duplicate` 审核队列。

`POST /api/v1/dedup/review` 可人工把关系标记为 `keep` 或 `duplicate`。

### 5. 多模态质量与安全门禁

`QualityGate.evaluate` 输出：

- `quality_score` / `overall_score`（0–1）
- `modality_scores`：text / image / audio / video / subtitle / decomposition
- `cross_modal_scores`：跨模态语义与时间轴指标
- `failure_modes`：违和感、错位、音画不同步、穿模、闪烁、多余肢体、字幕乱码、文本幻觉/格式错误、图像畸变/OCR乱码、音频噪声/静音/时长不匹配、跨模态不一致、拆解产物低质、内容安全风险
- `decision`：`pass` / `suspect` / `fail`
- `retry_action` 和 `retry_policy`
- `human_review_required`

失败任务返回 `status=failed_quality_gate`，不会伪装成成功；`options.simulation_mode="quality_fail"` 可用于演示失败路径。

门禁作用点有三处：

1. 生成前预检：Prompt 结构化字段与非空/格式检查。
2. 生成后多模态门禁：文本、图像、音频、视频、字幕、跨模态统一评估。
3. 视频拆解产物入记忆前：`DecompositionEvaluator` + `TextEvaluator`，`fail` 时跳过记忆写入。

### 6. 开源组件复用与接口对齐

V1 不重新造轮子，只做**接口适配 + 本地轻量回退**：

| 能力 | 对齐接口 | V1 回退 |
|---|---|---|
| 记忆管理 | Mem0 风格 `add/search/get/update/delete` | `LocalMemoryBackend`（SQLite + `vector_index`） |
| 时序记忆 | Graphiti 风格字段 `valid_time` / `transaction_time` / `superseded_by` | 仅字段预留，不做图谱 |
| 文本去重 | `TextDeduper`（精确 / 近重复接口） | 文本归一化 + SHA256 + SimHash/Jaccard + 向量余弦 + 阈值；不手写高性能 LSH/布隆过滤器内核 |
| 视频指纹去重 | `VideoFingerprinter`（proven-audit 风格：PyAV 解码 + PDQ 帧哈希 + 片段级时间偏移匹配） | `ProvenaAuditFingerprinter` Mock/占位；V1 不手写 PyAV/PDQ 内核 |
| 向量检索 | `VectorStore`：`upsert/search/filter_search/delete` | 默认 `SqliteVectorStore`，可选 `json`；`pgvector`（可选，需 PostgreSQL）；`Qdrant`（可选） |
| 质量指标 | Ayase 风格多模态评估器 | `TextEvaluator` / `ImageEvaluator` / `AudioEvaluator` / `VideoEvaluator` / `SubtitleEvaluator` / `CrossModalEvaluator` / `DecompositionEvaluator` 规则或 Mock |
| 语义 Judge | `SemanticJudge`（evalytic / strands-agents-evals） | 接口预留 |
| 离线回归 | `OfflineRegressionEvaluator`（VLMEvalKit） | 接口预留 |

配置切换：`MEMORY_GATEWAY_MEMORY_BACKEND=local`（默认）或 `mem0`（V1 适配器为占位，配置 Mem0 客户端后可接入）。
向量检索配置：`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite | json | pgvector | qdrant`。默认 `sqlite`（本地回退）；`pgvector` 仅显式配置且需 `MEMORY_GATEWAY_DB_URL` 指向 PostgreSQL；`Qdrant` 可选，非默认依赖。

视频指纹接口对齐 `proven-audit`；默认 `MEMORY_GATEWAY_VIDEO_FINGERPRINTER=mock`，真实 proven-audit 为可选适配；`viddup` 仅作为可选轻量备选，不作为默认路径。

演进原则：V1 只做**接口对齐 + 本地轻量回退**，不引入真实开源组件的运行时强依赖；V2 起按“实现替换、接口不变”的方式逐层接入真实开源组件，`GenerationOrchestrator` 主链路不返工。组件与版本的对应关系见文末「历史版本演进记录（V2 / V3 / V4）」，历史规划不代表当前未完成状态。

### 7. 向量检索选型澄清

当前不是默认 Qdrant：

- V1：本地 SQLite / JSON 回退，接口对齐 `VectorStore`。
- 默认：`SqliteVectorStore`（`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`）；可选 `json` 同属 local 回退。
- 可选生产后端：`pgvector`（需 PostgreSQL + `MEMORY_GATEWAY_DB_URL`）；`Qdrant`（显式启用，可选，绝非默认）。
- 配置枚举：`sqlite | json | pgvector | qdrant`；外部依赖缺失/失败必须回退本地并显式 degraded。
- 不把 `pgvector` 或 `Qdrant` 写成默认依赖；默认 local 回退落地值为 `sqlite`，可选 `json`。

### 8. 文本与跨模态一致性：自研边界与分级门禁

#### 8.1 自研边界

自研的是：

- `TextEvaluator` / `CrossModalEvaluator` 统一接口与输出 schema。
- Judge Prompt / Rubric 模板。
- 确定性规则：关键词覆盖、时间轴对齐、字幕 / ASR 对齐、时长 / 分辨率 / 镜头数校验。
- 抽帧 / 分段策略。
- 聚合评分、阈值、`pass` / `suspect` / `fail` 决策。
- `failure_modes` → `retry_action` 映射。
- 评测集、校准、人工复核回流。
- 成本 / 延迟控制：FastGate vs DeepJudge。

不自己训练多模态基座模型，不手写光流 / 口型 / IQA 底层算法，不自己实现 CLIP / Embedding 模型。

#### 8.2 分级门禁

**FastGate（每次必跑，低成本）**：

- 文本格式 / 长度 / 关键词覆盖 / 负面约束。
- ASR-字幕-音画时长时间轴对齐。
- CLIP / Embedding 相似度。
- Ayase 基础指标。

**DeepJudge（可疑 / 失败 / 重点任务，异步或抽样）**：

- Text LLM Judge：指令遵循 / 幻觉 / 跑题。
- VLM Judge：文→图 / 文→视频 / 角色 / 风格 / 首尾帧。
- 跨模态一致性综合评分。

统一输出：`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`。

#### 8.3 阶段工期与验收

- V1：2～3 人日，接口 + 规则 / Mock + 失败场景 demo。
- V2：1～2 周，规则 + LLM/VLM Judge 基础可用 + 时间轴 / 关键词 / 向量相似。
- V3：3～6 周，细粒度跨模态 + 失败模式库 + 自动重试 + 评测集 / 阈值校准。
- V4：平台化策略引擎、流式审核、离线回归 / AB。

### 9. 接口与数据演进约束

- 不破坏 V1 已有接口：`MemoryBackend` / `VectorStore` / `TextDeduper` / `VideoFingerprinter` / `QualityGate` / `Evaluator` / `SemanticJudge` / `OfflineRegressionEvaluator` / `TaskEngine`。
- 新增能力通过新增字段、可选配置或新适配器实现。
- `memory_item` 保留 `valid_time` / `transaction_time` / `superseded_by` 等时序字段，V3 启用。
- 新增 `memory_candidate` / quarantine 状态或表；`dedup_relation` 增加 `time_offset_ms`、`source_segment_range`、`target_segment_range`。

## 三、目录结构

> 以下为当前 V5-4 代码的落地目录（与 [architecture-overview.md](docs/architecture-overview.md) 第 14 节一致）。上面的 V1 图只是最小基线；当前实现以本节与 `app/` 为准。仓库根还有共享行为规范 `../openspec/` 与工程标准 `../docs/engineering-standards.md`。

```text
memory-gateway/
├─ app/
│  ├─ main.py                       # FastAPI app、中间件、路由注册、/health、/metrics
│  ├─ worker.py                     # QueueTaskEngine 的可选 Worker 入口
│  ├─ container.py                  # 组合根：按配置选择并装配 service/adapter
│  ├─ media_factory.py              # 媒体节点适配器工厂
│  ├─ quality_factory.py            # FastGate/DeepJudge 质量运行时工厂
│  ├─ api/
│  │  ├─ security_middleware.py     # 租户上下文、RBAC、API Key、限流
│  │  └─ v1/                        # 15 个路由模块，只做 HTTP 协议转换（清单见下）
│  ├─ application/                  # 用例编排与业务规则，按能力域拆分
│  │  ├─ contracts.py               # API/application 请求 DTO
│  │  ├─ orchestration/             # 生成编排、视频用例、任务查询/生命周期、幂等、回调
│  │  ├─ prompt/                    # 解析、增强、Harness、校验、映射
│  │  ├─ memory/                    # 召回、写入准入、反馈、衰减、血缘
│  │  ├─ video/                     # 拆解管线、节点、递归拆解、版本
│  │  ├─ dedup/                     # 分层去重、语义去重
│  │  ├─ quality/                   # FastGate、DeepJudge、失败模式、复核
│  │  ├─ routing/                   # 模型路由、熔断、配额
│  │  ├─ eval/                      # 离线评估、阈值校准、影子评估
│  │  ├─ events/                    # 事件总线、Webhook、DLQ、画布同步
│  │  ├─ security/                  # RBAC、API Key、限流、KMS、身份上下文
│  │  ├─ billing/                   # 用量、账单、成本归因
│  │  ├─ compliance/                # 注入/投毒守卫、水印、删除/保留、SSRF、病毒/流式审核
│  │  ├─ policy/                    # 版本化策略引擎
│  │  ├─ storage/                   # 冷热分层
│  │  ├─ knowledge_graph/           # 本地知识图谱及可选图数据库适配
│  │  └─ response/                  # 响应后处理
│  ├─ domain/                       # 纯领域层：无框架/基础设施依赖
│  │  ├─ models/                    # 领域模型（模型注册/路由、质量、事件、向量等）
│  │  ├─ enums/                     # 任务状态等枚举
│  │  ├─ errors/                    # 领域/网关错误
│  │  ├─ policies/                  # 准入、清洗、过滤、安全、质量、时序策略
│  │  └─ ports/                     # MemoryBackend、VectorStore、Provider、TaskEngine 等端口
│  ├─ infrastructure/               # 适配器实现（不依赖 application/api）
│  │  ├─ persistence/               # SQLite/PostgreSQL、MemoryStore、TaskRepository
│  │  ├─ vector/                    # SQLite/JSON、pgvector、Qdrant 向量存储
│  │  ├─ memory/                    # Local/Mem0、reranker、timeline adapter
│  │  ├─ cache/                     # Redis / 内存缓存及回退
│  │  ├─ providers/                 # Mock、豆包、Seedance、Provider/模型注册
│  │  ├─ tasks/                     # 同步 / 队列任务引擎
│  │  ├─ media/                     # 预处理、场景、关键帧、OCR、ASR、caption 等适配
│  │  ├─ dedup/                     # 文本、视频指纹、片段搬运检测适配
│  │  ├─ quality/                   # Ayase、Judge、SemanticJudge 适配
│  │  ├─ storage/                   # LocalObjectStore、MinIO、S3
│  │  └─ status.py                  # 后端降级状态与健康信息
│  ├─ config/settings.py            # Settings 与 MEMORY_GATEWAY_* 环境变量默认值
│  └─ observability/                # 审计、指标、结构化日志
├─ configs/
│  ├─ harness/                      # 厂商 Harness（harness.<vendor>.json）
│  ├─ models/                       # 厂商模型注册表（registry.<vendor>.json）
│  ├─ policies/                     # quality/dedup/memory/safety/quota 版本化策略
│  └─ quality/failure_modes.json    # failure_modes → retry_action
├─ migrations/                      # PostgreSQL 增量迁移 001–012 与 README
├─ scripts/demo_flows.py            # local/mock 一键演示
├─ tests/{unit,contract,integration,e2e}/
├─ docs/                            # 架构、契约、历史设计、交付审计
├─ data/                            # 本地运行数据（gitignore）：SQLite、向量、对象
├─ .env.example、.gitignore、pyproject.toml、requirements.txt
├─ Dockerfile、docker-compose.yml
└─ README.md
```

`app/api/v1/` 路由模块：`admin.py`、`compliance.py`、`eval.py`、`events.py`、`generation.py`、`knowledge_graph.py`、`memory.py`、`models.py`、`policies.py`、`provider_callbacks.py`、`quality.py`、`storage.py`、`tasks.py`、`versions.py`、`video.py`；另有 `deps.py`、`event_hooks.py` 两个辅助模块。

目录补充说明：

- `app/api/v1` 只做 HTTP 协议转换与依赖注入；`app/api/security_middleware.py` 在进入路由前统一处理租户上下文、API Key、RBAC 与限流。
- `app/application` 不 import `app.infrastructure`/`app.api`；`app/domain` 不依赖框架与基础设施；`app/infrastructure` 实现 domain 端口且不 import `app.application`/`app.api`。依赖方向由 `tests/unit/test_architecture.py` 校验。
- `app/container.py` 是唯一组合根，按 `Settings` 选择适配器并注入。默认 local/mock 路径使用 Mock Provider、SQLite、本地向量与本地对象存储；外部依赖缺失或失败时显式 `degraded` 回退，并反映在 `/health`、`/metrics`。
- 各能力域行为规范见 [openspec/specs/memory-gateway/](../openspec/specs/memory-gateway/)，完整工程规范见 [docs/engineering-standards.md](../docs/engineering-standards.md)。

## 四、模块职责

| 模块 | 职责 |
|---|---|
| `app/api/v1/*` | 15 个路由模块，只做 HTTP 协议转换、参数校验与依赖注入 |
| `app/api/security_middleware.py` | 统一解析 tenant/user/project/canvas 身份，处理 RBAC、API Key、限流 |
| `app/application/orchestration/*` | 生成主流程、视频服务、任务查询/取消、幂等、Provider 回调 |
| `app/application/prompt/*` | Prompt 解析、增强、Harness 选择与渲染、校验、ProviderRequest 映射 |
| `app/application/memory/*` | 记忆召回/注入、写入评估与准入、候选晋升、更新/遗忘、反馈、衰减、血缘 |
| `app/application/video/*` | 视频拆解管线、可插拔节点、递归规划、版本树与 diff |
| `app/application/dedup/*` | 文件/文本/片段/语义分层去重、阈值与审核关系 |
| `app/application/quality/*` | 质量门禁、FastGate/DeepJudge、失败模式库、人工复核回流 |
| `app/application/routing/*` | 模型路由、能力过滤、熔断、配额 |
| `app/application/eval/*` | 离线回归评估、阈值校准、影子评估 |
| `app/application/events/*` | 本地事件总线、可选 broker、Webhook、DLQ、画布节点同步 |
| `app/application/security/*`、`billing/*` | RBAC、API Key、限流、KMS；用量/账单/成本归因 |
| `app/application/compliance/*` | Prompt 注入/记忆投毒防护、水印与溯源、删除/保留、URL 防护、病毒/流式审核 |
| `app/application/policy/*`、`storage/*`、`knowledge_graph/*`、`response/*` | 策略版本化、冷热分层、知识图谱、响应后处理 |
| `app/application/contracts.py` | API/application 共用请求 DTO |
| `app/domain/*` | 领域模型、枚举、错误、策略与端口抽象，无框架/基础设施依赖 |
| `app/infrastructure/*` | 持久化、向量、记忆后端、Provider、任务、媒体、去重、质量、对象存储、缓存等适配器 |
| `app/config/settings.py` | Settings 与 `MEMORY_GATEWAY_*` 环境变量默认值 |
| `app/observability/*` | 审计 audit、结构化日志、指标 |
| `app/container.py` | 组合根：按配置选择并装配 service/adapter |
| `app/main.py`、`app/worker.py` | FastAPI 应用装配、路由注册、health/metrics；可选队列 Worker |
| `app/media_factory.py`、`app/quality_factory.py` | 媒体节点与质量运行时工厂 |
| `configs/*` | Harness、模型注册表、版本化策略、失败模式等声明式配置 |
| `tests/{unit,contract,integration,e2e}/*` | 单元、契约、集成测试；e2e 目录预留，完整本地链路由 `scripts/demo_flows.py` 覆盖 |

## 五、本地启动

要求 Python 3.11+。

```powershell
cd memory-gateway
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

启动后：

- Swagger：`http://127.0.0.1:8000/docs`
- 健康检查：`GET http://127.0.0.1:8000/health`
- 默认数据目录：`memory-gateway/data/`（SQLite、对象文件；向量默认存 `vector_index` 表）
- 默认 `MEMORY_GATEWAY_PROFILE=local`：Mock Provider + SQLite + 本地对象存储，无需外部依赖或密钥
- 视频节点 backend 默认全部 `mock`（preprocess / scene / keyframe / OCR / ASR / caption / summary / embedding），配置见 `.env.example`

### V5-2 生产就绪：配置 preflight 与 PostgreSQL 迁移

`MEMORY_GATEWAY_PROFILE=production`（或 `prod`）时，`create_app()` 会在 `build_container()` 之前执行生产配置 preflight；存在阻塞项会直接抛出 `RuntimeError`，不会创建数据库文件或注册路由。独立自检：

```powershell
# 在当前环境输出 JSON 报告；存在阻塞项退出码 1，否则 0
.\.venv\Scripts\python.exe scripts\production_preflight.py
```

阻塞项覆盖：非 production profile、非 PostgreSQL `MEMORY_GATEWAY_DB_URL`、向量后端不是 `pgvector|qdrant`、AUTH/RBAC/API Key/租户隔离/限流未开启、KMS strict 未开启或后端仍为 local、env 后端缺 API Key pepper、Vault 缺配置/依赖、URL guard 关闭或允许 localhost、合规/注入/投毒守卫关闭、启用 webhook 但缺签名密钥。仍使用 mock provider/media、rule 质量、同步任务引擎、本地对象存储、未开计费或 Redis 等只产生 warning，不阻止启动。可用 `GET /health` 继续确认运行时降级状态。

PostgreSQL 迁移与真实依赖验收（需要可用 PG + pgvector 库并安装 `psycopg`：`pip install -e "[v2_3]"`）：

```powershell
$env:MEMORY_GATEWAY_DB_URL='postgresql://...'
# 按序应用/补齐 001–012；可重复执行，只执行 schema_migration 未记录的版本
.\.venv\Scripts\python.exe scripts\migrate_postgres.py

$env:MEMORY_GATEWAY_TEST_POSTGRES_URL='postgresql://...'
.\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py
```

`migrations/README.md` 列出每个迁移的可空/默认策略与回滚说明；本地真实 pgvector 验收记录见 [docs/v5-2-production-readiness.md](docs/v5-2-production-readiness.md)。

### V5-3 持久化任务队列（durable 模式）

默认仍为 `synchronous`；旧 `queue` 是本地进程内队列（保留兼容）。需要长任务跨重启恢复和多 Worker 消费时，显式启用 durable：

```powershell
# local 默认 SQLite 自动建 task_queue_job；PostgreSQL 先执行 scripts/migrate_postgres.py 应用迁移 012
$env:MEMORY_GATEWAY_TASK_ENGINE='durable'
$env:MEMORY_GATEWAY_QUEUE_WORKERS='1'           # 每个进程的本地 Worker 线程数
$env:MEMORY_GATEWAY_TASK_LEASE_SECONDS='120'   # 租约到期后允许其他 Worker reclaim
$env:MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS='200'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000

# 独立 Worker 进程（与 API 共用数据库；数据库租约互斥，可多副本）
.\.venv\Scripts\python.exe -m app.worker
```

- durable 的 `video_decompose`（含递归子任务）写入 `task_queue_job`，由 `task_queue_job` 中的 job_type + payload 加 task_run 重建执行上下文；重启后的 queued 任务和过期租约由新 Worker 继续，成功结果写回 task_run。
- 复用 `task_retry_max`、`task_retry_backoff_ms`、`task_timeout_ms`。取消语义与旧 queue 模式一致：未执行任务不再执行，运行中取消返回的结果被丢弃并审计 `task.canceled_result_discarded`。
- 至少一次投递语义：失败/租约到期可重试，任务内业务副作用仍依赖既有幂等/去重；`task_engine=durable` 不再触发生产 preflight 的非持久队列 warning，`synchronous` 与旧 `queue` 仍有提示。
- 验收记录见 [docs/v5-3-durable-task-queue.md](docs/v5-3-durable-task-queue.md)。


### V5-4 可观测性与阈值告警

- `GET /metrics` 默认 JSON 响应保持原字段不变，追加只读 `durable_queue`、`quota`、`alerts` 三个顶层快照：durable 队列各状态数量/最老等待时长，配额窗口使用率，以及告警评估结果。
- `GET /metrics?format=prometheus`（或 `format=prom`）返回 `text/plain; version=0.0.4` Prometheus 文本：含 `memory_gateway_*` 指标、HELP/TYPE、degraded backend、告警 active、DLQ、任务失败率/延迟、质量失败率、provider 失败率、durable 队列、配额使用率与模型成本 placeholder；不引入 Prometheus/OpenTelemetry SDK 依赖。
- `GET /alerts` 返回与 `/metrics.alerts` 相同的告警快照：`status`（ok/alerting/disabled）、`active_count`、`critical_count`、`warning_count`、`thresholds` 与 `alerts[]`（code/severity/value/threshold/details）。告警无状态，每次请求按当前指标重算，条件恢复即自动消失。
- 默认告警覆盖：`degraded_backend`（critical）、`event_dlq_open`、`task_failure_rate_high`、`quality_fail_rate_high`、`provider_failure_rate_high`、`task_latency_high`、`durable_queue_backlog_high`、`durable_queue_oldest_age_high`、`quota_usage_high`、`model_cost_high`（成本阈值默认 0 禁用）。阈值见 `.env.example` 的 `MEMORY_GATEWAY_ALERT_*`（如 `MEMORY_GATEWAY_ALERTING_ENABLED`、`MEMORY_GATEWAY_ALERT_MIN_SAMPLES`、`MEMORY_GATEWAY_ALERT_QUEUE_BACKLOG_THRESHOLD`）。
- 两者为与 `/health`、`/metrics` 同级的只读诊断面，不属于 `/api/v1/*` 业务 API；不输出 tenant/user/raw_prompt/密钥。默认 local 路径无外部依赖，验收记录见 [docs/v5-4-observability-alerting.md](docs/v5-4-observability-alerting.md)。

### V6-1 数据治理与规模化基线（第七/第八项首阶段）

- 策略阈值接线：`QualityGate` 按租户 `quality` 策略读取 `quality_suspect_threshold`；`MemoryService` 按租户 `memory` 策略读取 `confidence_quarantine_threshold`、`pollution_quarantine_threshold`、`ttl_days`。未激活政策时保持旧默认行为。
- 归档恢复/清理：新增 `POST /api/v1/storage/tiering/restore` 与 `POST /api/v1/storage/tiering/archive/purge`；前者恢复已归档行到 hot 并置 archive=restored，后者只清理已恢复的归档副本（源行保留），均写 audit；未恢复先 purge 返回 409。
- 容量探针：`..venvScriptspython.exe scriptscapacity_probe.py --iterations 10 --warmup 2 --output docs6-capacity-baseline.json`。单进程 SQLite + mock/local 的 44 请求、0 错误、p95≈160.9ms、吞吐≈17.85 rps；仅作为本地基线，不是多进程/真实模型压测。
- 第 7 项仍需真实模型/外部依赖的多模态记忆、真实视频指纹和外部图谱适配；第 6 项仍需真实模型 Key。本次范围详见 [docs/v6-data-governance-capacity.md](docs/v6-data-governance-capacity.md)。

### V6-2 高级能力补强与容量探针扩展

- QualityGate：显式激活的 tenant/global DB quality 策略同时应用 `quality_pass_threshold`；file/builtin 默认不收紧 pass 边界，避免升级回归。
- 多模态记忆检索：`POST /api/v1/memory/search` 支持可选 `modality`，按 `metadata.modality` 过滤，`MemoryRef` 返回 metadata。
- 知识图谱：`GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors?depth=1..3&limit=...` 提供租户隔离的邻域遍历。
- 真实本地视频指纹：`pip install -e ".[media]"` 后启用 `video_fingerprinter=provena_audit`，PyAV + Pillow + PDQ 生成真实 64 hex 帧指纹；缺依赖显式降级 mock。
- 容量探针新增 `--concurrency`、`--db-url`；PG 基线见 [docs/v6-capacity-pg-baseline.json](docs/v6-capacity-pg-baseline.json)（22 请求全成功、p95≈390ms、6.62 rps；单进程 TestClient 基线）。完整记录见 [docs/v6-2-advanced-capabilities.md](docs/v6-2-advanced-capabilities.md)。

### V7-1 真实 AI 节点适配器（mock 契约，后续手动配置 Key）

已有 Doubao/Seedance Provider 与 LLM/VLM/Semantic Judge 的真实适配器继续保留；本轮补齐视频拆解中仍是 placeholder 的三个节点：

- `MEMORY_GATEWAY_CAPTION_BACKEND=doubao_vision`：调用 OpenAI-compatible `/chat/completions`，本地图片或 `local://` 对象转 data URL；需 `DOUBAO_VISION_MODEL`。
- `MEMORY_GATEWAY_SUMMARY_BACKEND=llm`：结构化 LLM 摘要（summary/entities/keywords/quality_score/title）；需 `DOUBAO_SUMMARY_MODEL`。
- `MEMORY_GATEWAY_EMBEDDING_BACKEND=doubao`：调用 `/embeddings` 并将真实向量 upsert 到 vector store；需 `DOUBAO_EMBEDDING_MODEL`。

三者复用 `DOUBAO_API_KEY` / `DOUBAO_BASE_URL`，需要 `MEMORY_GATEWAY_TASK_ENGINE=queue` 或 `durable`。缺 Key/模型、HTTP 错误或响应不合规时显式 degraded 回退 mock，不记录 Key。**当前默认仍全部 mock，未用真实 Key 做联网验收**；后续设置环境变量（不要写进仓库/数据库）即可启用。真实适配器使用 httpx MockTransport 契约测试，验收见 [docs/v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md)。

### V2-3 可选后端（PostgreSQL/pgvector + Mem0 + Redis + MinIO/S3）

默认值不变：`MEMORY_GATEWAY_MEMORY_BACKEND=local`、`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`、`MEMORY_GATEWAY_OBJECT_STORE=local`。只有显式设置以下变量才启用真实后端：

```text
MEMORY_GATEWAY_DB_URL=postgresql://...
MEMORY_GATEWAY_VECTOR_BACKEND=pgvector
MEMORY_GATEWAY_MEMORY_BACKEND=mem0
MEMORY_GATEWAY_OBJECT_STORE=minio   # 或 s3

REDIS_URL=redis://...
MEM0_BASE_URL=
MEM0_API_KEY=
MINIO_ENDPOINT= MINIO_ACCESS_KEY= MINIO_SECRET_KEY= MINIO_BUCKET=
S3_ENDPOINT= S3_ACCESS_KEY= S3_SECRET_KEY= S3_BUCKET= S3_REGION=us-east-1
```

可选依赖安装：

```powershell
pip install -e ".[v2_3]"
```

边界与降级：

- `PostgreSQL/pgvector`：`PostgresDatabase` 在持久层转换既有 V1 SQL；`migrations/001_v2_3_postgres.sql` 为兼容迁移，`migrations/002_v2_3_pgvector.sql` 为 pgvector 扩展/向量列。连接失败或缺 `psycopg` 时回退 SQLite。
- `Mem0`：`Mem0Backend` 只把 Mem0 作为记忆管理接口；权威元数据在 `MemoryStore`，召回固定走共享 `VectorStore`/pgvector，不查询 Mem0 内置向量索引。未配置/不可用时回退 `LocalMemoryBackend`。
- `Redis`：用于工作记忆/会话缓存、幂等键辅助和轻量队列辅助；不可用时回退内存缓存。
- `MinIO/S3`：`MinioObjectStore` / `S3ObjectStore` 使用可选 `boto3`；调用失败回退 `LocalObjectStore`。
- 所有降级都会在 `GET /health` 的 `backends` 中标记 `degraded=true`，并写入 `audit_log` 的 `backend.degraded` 事件；原因不含连接串或密钥。

### V2-4 Ayase 指标层、FastGate/DeepJudge、安全与可观测

V2-4 默认仍为 `local` + `rule`/`mock`（DeepJudge 默认 `off`），不安装可选依赖、不配置密钥也能启动和跑通。

```text
MEMORY_GATEWAY_QUALITY_BACKEND=rule      # rule | ayase；可选 Ayase 包懒加载，缺失时回退 rule 并记录 degraded
MEMORY_GATEWAY_QUALITY_JUDGE=mock       # mock | llm
MEMORY_GATEWAY_VLM_JUDGE=mock           # mock | vlm
MEMORY_GATEWAY_FAST_GATE_ENABLED=true
MEMORY_GATEWAY_DEEP_JUDGE_MODE=off      # off | suspect_or_fail | sampled | always
MEMORY_GATEWAY_DEEP_JUDGE_SAMPLE_RATE=0.1
LLM_JUDGE_API_KEY=  LLM_JUDGE_BASE_URL=
VLM_JUDGE_API_KEY=  VLM_JUDGE_BASE_URL=
```

- **FastGate（默认每次必跑）**：文本格式/长度/关键词覆盖/负面约束、ASR-字幕-音画时间轴对齐、向量/Embedding 相似度、Ayase 基础指标或规则指标；结果在 `quality_result.details.fast_gate`，`details.safety`/`details.degraded` 同步暴露。
- **DeepJudge（按配置触发）**：`off` / `suspect_or_fail` / `sampled` / `always`；`options.deep_judge=true`、`options.priority=high|critical` 或 provider metadata `deep_judge_requested=true` 为重点任务。预留 Text LLM Judge（指令遵循/幻觉/跑题）、VLM Judge（文→图/文→视频/角色/风格/首尾帧一致性）、跨模态一致性综合评分，V2-4 使用 Mock；失败或不可用自动回退 FastGate（`details.deep_judge.degraded=true`、`fallback=fast_gate`），不改变响应外层结构与 `QualityGate.evaluate` 必需字段。
- **Ayase 指标层**：`app/infrastructure/quality/ayase_adapter.py` 懒加载可选 `ayase`/`ayase_metrics` 包（`analyze(payload)` 或 `compute_metrics(payload)`）；缺依赖/执行失败时回退 `rule_metric_groups`，在 quality `details`、`/health.backends.quality_backend` 与 audit 中显式标记 degraded。
- **安全占位**：敏感词/违规、越狱注入、PII（email/phone/id_card/bank_card/secret）规则；输入预检、生成后、拆解入记忆前与记忆写入均检查；命中写 `safety.blocked` / `safety.flagged` / `memory.safety.blocked` 审计事件（仅分类/计数，不含原文/密钥）。`system`/`harness`/`enhanced_prompt` 禁止回灌与灰区 quarantine 不变。
- **人工审核**：`fail`/`suspect` 使 `quality_result.human_review_required=true`；疑似重复标记 `DedupDecision.human_review_required` 与 `dedup_relation.human_review_required`；通过 `GET /api/v1/quality/reviews?tenant_id=tenant_demo&kind=quality_evaluation|dedup_relation|memory_candidate` 只读查询。
- **可观测与成本**：JSON 结构化日志带 `trace_id`；`GET /metrics` 与 `GET /health.metrics` 暴露任务耗时/成功率、质量门禁 pass/suspect/fail 计数、去重率、降级次数、Provider 调用与成本占位；生成响应新增可选 `cost_placeholder`（provider/worker 占位），随 task/generation 记录 JSON 写入（`provider_telemetry` 同步增加可选占位字段）；`/health.backends` 增加 `quality_backend`/`quality_judge`/`vlm_judge`/`deep_judge` 状态。
- 可选安装：`pip install -e ".[v2_4]"`（真实 Judge 可选使用 `openai` 客户端；未安装/缺密钥回退 Mock）；真实 Ayase 包按部署环境提供，未安装时为规则回退。

### V3-1 记忆智能化（时序记忆 / 混合召回 / Rerank / 反馈衰减 / Qdrant 可选）

V3-1 默认全部保持 local/mock/sqlite：不配置真实后端时不启动任何外部连接，既有 V1/V2 接口与响应必需字段不变。详见 `docs/v3-design.md`。

```text
MEMORY_GATEWAY_MEMORY_TIMELINE_BACKEND=mock   # mock | graphiti（懒加载）
MEMORY_GATEWAY_HYBRID_RECALL_ENABLED=true     # 关键词/BM25 + 向量融合召回
MEMORY_GATEWAY_RERANKER_BACKEND=mock          # mock | local | api（懒加载）
MEMORY_GATEWAY_MEMORY_DECAY_ENABLED=false     # 默认关闭自动衰减
MEMORY_GATEWAY_MEMORY_DECAY_TTL_DAYS=90
GRAPHITI_ENDPOINT=   GRAPHITI_API_KEY=
QDRANT_URL=          QDRANT_API_KEY=
RERANKER_BASE_URL=   RERANKER_API_KEY=
```

- **时序记忆**：`memory_item.valid_time` / `transaction_time` / `superseded_by` 正式启用；新偏好/新事实冲突时旧事实标记 superseded（不物理删除），不确定时进入 quarantine 候选并写 `temporal_conflict`；`GraphitiTimelineAdapter` 缺配置/缺依赖/失败时显式 degraded 并回退本地字段。
- **混合召回**：`MemoryService.recall` 统一入口（关键词/BM25 粗筛 + 向量相似度 + 作用域/时间过滤）；默认排除 superseded/失效/未晋升候选；`/api/v1/memory/search` 追加可选 `rerank_score`、`recall_score`、`timeline` 等字段，并支持可选 `valid_time`/`transaction_time`/`time_range` 请求过滤。
- **Rerank**：`Reranker.rerank(query, candidates, top_k)` 端口；`LocalReranker` 规则融合，`ApiReranker` 缺配置/失败回退本地，不阻塞召回。
- **反馈/衰减**：feedback 同时调整 importance 与 confidence；rejected 需次数（>=3）与平均置信度（>=0.7）门槛才形成可撤销、可过期的负面状态；衰减默认关闭，开启后 TTL/低重要/长期未访问记忆软失效为 `status=decayed` 且保留血缘与数据。
- **Qdrant 可选适配**：`app/infrastructure/vector/qdrant.py::QdrantVectorStore` 懒加载实现四方法，`filter_search` 支持作用域与时间过滤；未配置/缺依赖/连接失败回退 sqlite/pgvector 并显式 degraded；默认依赖仍为 SqliteVectorStore。

### V3-2 多产品 Harness 版本化 + 模型注册/路由/熔断/降级/配额

V3-2 默认全部保持本地 mock；未配置真实 Provider 时不会发起任何外网调用，既有 `/api/v1/*` 路径与必需响应字段不变。详见 `docs/v3-design.md` 第 10 节。

```text
MEMORY_GATEWAY_MODEL_ROUTING_ENABLED=false          # 默认关闭真实路由
MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY=quality       # quality | cost | availability | balanced
MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED=false        # 每 provider/model 熔断
MEMORY_GATEWAY_CIRCUIT_BREAKER_FAILURE_THRESHOLD=3
MEMORY_GATEWAY_CIRCUIT_BREAKER_COOLDOWN_SECONDS=60
MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED=false      # 默认仅 shadow 统计用量
MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS=86400
MEMORY_GATEWAY_HARNESS_GRAYSCALE_ENABLED=false      # canary 灰度默认关闭
MEMORY_GATEWAY_MODEL_REGISTRY_PATH=                 # 默认合并 configs/models/registry*.json；也可指定单文件或目录
MEMORY_GATEWAY_MODEL_FALLBACK_CHAIN=                # 可选 provider:model,provider
MEMORY_GATEWAY_QUOTA_MAX_TOKENS=1000000
MEMORY_GATEWAY_QUOTA_MAX_DURATION_MS=3600000
MEMORY_GATEWAY_QUOTA_MAX_CALLS=10000
MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK=false
```

- **多厂商模型注册表**：`configs/models/registry.<vendor>.json` 按厂商拆分并由加载器合并（`registry.qwen.json`、`registry.minimax.json`、`registry.kling.json`、`registry.seedream.json`、`registry.tencent.json`、`registry.deepseek.json`、`registry.zhipu.json` 及既有 mock/doubao/seedance）。条目包含 provider、model_name、route_key、modality（text/image/video/audio/multimodal/embedding/rerank）、task、availability（`always_on`/`on_demand`）、capabilities、price、rate_limit、region、version、status、priority 与 upstream。首批已适配 Qwen/Wan/HappyWan、MiniMax、Kling、Seedream、Tencent Hy/WAND、DeepSeek、Zhipu GLM；配置缺失/损坏回退 builtin 并显式 degraded。
- **厂商 Harness**：`configs/harness/harness.<vendor>.json` 可包含 `profiles` 列表，加载器按 `product` 查找；当前提供 `qwen.video`、`minimax.video`、`minimax.image`、`kling.video`、`seedream.image`、`tencent.image`、`deepseek.text`、`zhipu.text`，以及兼容的 `seedance_mock`。`raw_prompt` 可作为模板变量使用。
- **ModelRouter**：`Reranker` 之后、ProviderRequest 调用之前按 quality/cost/availability/balanced 策略选 provider/model，能力不满足的候选跳过并记录原因；支持 `request.model`/`options.provider` 偏好与 fallback 链。
- **熔断/降级**：连续失败达到阈值进入 open，冷却后 half-open 试探；open 候选跳过并走后续 fallback；全部不可用按配置回退 Mock 或返回 `provider_unavailable`；状态暴露在 `/health.circuit_breaker`、`/health.backends.circuit_breaker` 与审计。
- **配额**：`model_usage` 表按 tenant/project/user 统计 token/时长/调用占位；开启强制配额后超限返回 429 `quota_exceeded` 或按 `MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK` 降级 Mock（显式 degraded）；`GET /api/v1/quota/usage` 可查询。
- **Harness 版本化**：`product_harness_profile` 支持 status(active/canary/deprecated/disabled)、scope_type(global/tenant/user/ratio)、rollout_ratio；`HarnessEngine.select` 按租户/用户 sha256 哈希确定性灰度，支持 options.harness_version override、根据选中 Harness 做约束校验，并回退内置默认 Harness。
- **管理与版本对比**：`GET /api/v1/models/registry`、`GET /api/v1/harness/profiles`、`GET /api/v1/harness/profiles/compare`、`POST /api/v1/harness/profiles`、`POST .../{id}/activate|rollback`、`GET /api/v1/quota/usage`；生成响应追加可选 `routing`、`harness_version`、`harness_selection`、`quota_state`、`degraded`。
- **安全边界**：`ProviderRequest` 字段仍为 task_id/trace_id/provider/model/prompt/params/metadata（extra=forbid，无 raw_prompt）；原始 Prompt 不直通上游。审计/日志/DB 不写任何密钥。

### V3-3 反复拆解增强 / 跨视频语义去重 / SemanticJudge / 失败模式与自动重试

V3-3 默认保持本地 mock/规则：递归/增量/语义去重默认开启但零外部依赖；自动重试默认关闭；SemanticJudge 默认 mock。既有 V1/V2/V3-1/V3-2 路径与必需响应字段不变。详见 `docs/v3-design.md` 第 11 节。

```text
MEMORY_GATEWAY_RECURSIVE_DECOMPOSE_ENABLED=true
MEMORY_GATEWAY_INCREMENTAL_DECOMPOSE_ENABLED=true
MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED=true
MEMORY_GATEWAY_SEMANTIC_DEDUP_DUPLICATE_THRESHOLD=0.92
MEMORY_GATEWAY_SEMANTIC_DEDUP_SUSPECT_THRESHOLD=0.78
MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND=mock          # mock | evalytic | api（懒加载）
MEMORY_GATEWAY_AUTO_RETRY_ENABLED=false
MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS=2
MEMORY_GATEWAY_FAILURE_MODE_LIBRARY_PATH=
SEMANTIC_JUDGE_API_KEY=   SEMANTIC_JUDGE_BASE_URL=   SEMANTIC_JUDGE_MODEL=
```

- **反复拆解**：递归计划支持场景/镜头/片段粒度（options.recursive_granularity=scene|shot|segment）；scope_json/options 支持 scene_index/scene_indices、shot_index/shot_indices/shot_pairs、segment_id/segment_ids、start_ms/end_ms/time_range；增量/人工局部重拆只处理选定范围，结果追加 `reused_segment_count`、`recomputed_segment_count`、`reused_segment_ids`、`diff_summary`。
- **版本树**：新增可选端点 `GET /api/v1/videos/{video_id}/version-tree`、`GET /api/v1/tasks/{task_id}/version-tree`、`GET /api/v1/tasks/{task_id}/diff?against_task_id=`，返回父子任务、scope、片段/摘要/质量差异；队列模式递归子任务经 QueueTaskEngine/Worker 提交。
- **跨视频/片段语义去重**：片段摘要向量复用 VectorStore TopK 召回，按 tenant/project/canvas/memory_type 隔离；阈值可配，输出 duplicate / suspected_duplicate / unique；灰区写 `dedup_level=semantic_segment` 的 dedup_relation 并进入审核队列，不物理删除。分层顺序仍为文件 SHA256 → provena 片段指纹 → 文本精确/近重复 → 向量语义。
- **SemanticJudge**：`MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND=evalytic|api` 时懒加载 API/evalytic 风格 Text/VLM/CrossModal Judge；缺配置/缺依赖/运行失败回退 Mock/FastGate，`details.deep_judge` 与 `/health.backends.semantic_judge` 显式 degraded；`QualityGate.evaluate` 必需字段不变。
- **失败模式库/自动重试**：`configs/quality/failure_modes.json` 将 failure_modes 映射为 rewrite_prompt/reduce_motion/change_seed/split_scene/regenerate_audio/re_align_subtitle/re_inject_memory/local_rerun/human_review；auto retry 默认关闭，开启后仅对 `failed_quality_gate` 且可重试模式按 `MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS` 递归创建重试任务——每次仍完整经过解析/增强/Harness/校验/路由，并记录 `parent_task_id`、`retry_count`、`retry_reason`、`auto_retry`、lineage 与审计；安全合规/配额/配置错误不重试。

## 六、API 示例

### 1. 生成任务

```powershell
$body = @{
  raw_prompt = "雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，电影感，5秒，16:9"
  project_id = "project_demo"
  canvas_id = "canvas_demo"
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/generation/tasks `
  -ContentType "application/json" -Body $body
```

响应关键字段：

```json
{
  "task_id": "task_xxx",
  "status": "succeeded",
  "enhanced_prompt": {
    "subject": "...",
    "scene": "...",
    "camera": "...",
    "negative_constraints": ["违和感", "错位", "音画不同步", "穿模", "闪烁", "多余肢体", "字幕乱码"],
    "enhanced": true
  },
  "memory_refs": [],
  "quality_result": {
    "quality_score": 0.97,
    "failure_modes": [],
    "decision": "pass",
    "retry_action": "none"
  },
  "result": {
    "content": "...",
    "artifact_uri": "local://generations/task_xxx.json"
  },
  "provider_input": {
    "raw_prompt_passthrough": false
  }
}
```

质量失败演示：

```json
{
  "raw_prompt": "生成雨夜街头追逐视频，5秒",
  "options": {"simulation_mode": "quality_fail"}
}
```

### 2. 视频创建与拆解

```powershell
$video = @{
  uri = "mock://videos/demo.mp4"
  filename = "demo.mp4"
  metadata = @{ duration_ms = 12000; width = 1280; height = 720 }
} | ConvertTo-Json

$created = Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/videos `
  -ContentType "application/json" -Body $video

$decompose = @{
  video_id = $created.video_id
  pipeline_version = "video-pipeline-v1"
  idempotency_key = "demo-001"
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/decompose-tasks `
  -ContentType "application/json" -Body $decompose
```

重跑示例：提交新的 `idempotency_key`，并带 `parent_task_id`、`depth`、`pipeline_version`、`trigger_type="rerun"`。

递归示例：`"options": {"recursive": true, "max_depth": 2}`。

### 3. 记忆检索 / 写入 / 血缘

```powershell
$search = @{
  query = "红色风衣 雨夜上海"
  project_id = "project_demo"
  top_k = 5
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/memory/search `
  -ContentType "application/json" -Body $search
```

```powershell
$memory = @{
  content = "项目设定：主角穿红色风衣，故事发生在雨夜上海。"
  project_id = "project_demo"
  source_type = "document"
  source_id = "doc_001"
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/memory/write `
  -ContentType "application/json" -Body $memory

Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/memory/<memory_id>/lineage"

# 版本更新（保留父子版本与血缘）
Invoke-RestMethod -Method Patch `
  -Uri "http://127.0.0.1:8000/api/v1/memory/<memory_id>" `
  -ContentType "application/json" -Body (@{ content = "补充设定：..." } | ConvertTo-Json)

# 遗忘（软删除）
Invoke-RestMethod -Method Delete `
  -Uri "http://127.0.0.1:8000/api/v1/memory/<memory_id>"

# 隔离候选与晋升
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/memory/candidates?tenant_id=tenant_demo"
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/memory/candidates/<candidate_id>/promote"

# 按 task_id / batch_id 撤销写入
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/memory/revoke" `
  -ContentType "application/json" -Body (@{ tenant_id = "tenant_demo"; task_id = "<task_id>" } | ConvertTo-Json)

# 写入指标
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/memory/metrics/summary?tenant_id=tenant_demo"
```

### 4. 查询任务

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/tasks/<task_id>"
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/tasks/<task_id>/audit"
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/videos/<video_id>/segments"
```

### 5. 去重复核

```powershell
$review = @{
  relation_id = "dedup_xxx"
  decision = "keep"
  note = "人工确认保留"
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/v1/dedup/review `
  -ContentType "application/json" -Body $review
```

### 6. 上游接口转接（RightHand）

RightHand 的业务与 ProviderClient 请求构造不变；Heart 只负责按 route_key 把已经构造好的上游 HTTP 请求转发出去，不经过生成编排、Harness 或质量门。设置 `MEMORY_GATEWAY_SERVICE_TOKEN` 后，使用 `Authorization: Bearer <token>` 或 `X-API-Key` 调用：

- `GET|POST|PUT|PATCH|DELETE /api/v1/upstream/{route_key}`
- `GET|POST|PUT|PATCH|DELETE /api/v1/upstream/{route_key}/{upstream_path}`

模型注册表条目的 `upstream` 可配置 `base_url` 或 `base_url_env`，并可配置 `api_key_env`（只保存环境变量名）、`auth_header`、`auth_prefix`、`auth_query_param`、`extra_headers` 与 `timeout_seconds`。Heart 保留方法、路径、查询串、请求体和普通请求头，覆盖认证头，丢弃服务身份头和 middleware 添加的 tenant/user 查询参数，并原样返回状态码、响应头与流式响应体。route_key 取优先级最高的 active 且配置了 upstream 的条目；未知 route_key 返回 404，未配置 upstream 或缺少凭据返回 503。

`GET /api/v1/models/registry` 的模型条目同时返回 `modality`、`task`、`availability` 与 `capabilities`（如 `max_duration_ms`、`resolutions`、`aspect_ratios`、`dimensions`、`context_length`）。RightHand 的 `heart-routes` 会把 `max_duration_ms` 转成 `maxDurationSeconds` 等摘要，作为路由选择参考；执行时的参数约束仍以 RightHand 模型能力定义为准。

新适配的 23 个模型已在对应 `registry.<vendor>.json` 写入推荐 `upstream.base_url`；`upstream.api_key_env` 仍指向部署时填写的密钥环境变量（见 `.env.example`）。如果某个协议使用另一种 API 模式（例如 OpenAI 兼容路径），只改对应条目的 `base_url` 即可；`upstream.base_url_env` 仍可用环境变量覆盖。

| vendor | 推荐 upstream.base_url |
| --- | --- |
| qwen | `https://dashscope.aliyuncs.com/api/v1` |
| minimax | `https://api.minimaxi.com/v1` |
| kling | `https://api-beijing.klingai.com` |
| seedream | `https://ark.cn-beijing.volces.com/api/v3` |
| tencent | `https://tokenhub.tencentmaas.com/v1` |
| deepseek | `https://api.deepseek.com` |
| zhipu | `https://open.bigmodel.cn/api/paas/v4` |

## 七、Demo 与测试

一键演示（使用临时数据目录，不污染默认 `data/`）：

```powershell
.\.venv\Scripts\python.exe scripts\demo_flows.py
```

运行测试：

```powershell
.\.venv\Scripts\python.exe -m pytest
```

测试覆盖：

- Prompt 增强强制 / `raw_prompt` 不直通 Provider
- 记忆召回、注入、检索、血缘
- 记忆写入去重与人工复核
- 记忆准入：chitchat / 系统 Prompt 拒绝、低置信度隔离、候选晋升
- 视频拆解、幂等、rerun 父子版本血缘
- 递归拆解子任务
- 质量门禁失败路径（`failed_quality_gate` + `retry_policy`）
- V2-3 后端适配：PG/pgvector 过滤契约、Mem0 五方法与回退、Redis/S3 降级
- V2-4：Ayase 缺失降级、FastGate 必跑、DeepJudge 模式/失败回退、安全/PII、审核队列、指标与成本占位、trace_id 结构化日志
- V5-2 生产就绪：配置 preflight fail-closed、PG 迁移执行器与 001–012 版本记录、真实 PG/pgvector 迁移及核心 API 验收
- V5-3 持久化任务队列：durable 模式、`task_queue_job` 租约/重试/回收、多 Worker 互斥、取消竞态、递归任务与 API 集成
- V5-4 可观测性与阈值告警：`/metrics?format=prometheus`、`/alerts`、durable 队列/配额/成本快照、degraded/DLQ/失败率/延迟阈值告警

## 八、V1 历史边界与后续扩展（历史快照）

> 以下 V1 已实现/未实现是 V1 时点的边界快照；V2–V5-3 已扩展到当前能力，以更新后的主文档、openspec/specs 与 v1-contracts 为准。

### 已实现

- FastAPI + Pydantic v2 API。
- SQLite 全量表结构：`tenant`、`user`、`video_source`、`task_run`、`segment`、`artifact`、`memory_item`、`memory_candidate`、`memory_write_event`、`lineage`、`dedup_relation`、`prompt_enhancement_run`、`generation_task`、`quality_evaluation`、`product_harness_profile`、`audit_log`、`vector_index`。
- 原始 Prompt 强制增强 + Harness + 校验。
- 记忆召回、注入、写入评估、版本、遗忘、反馈。
- MemoryBackend（Mem0 形状）与 `LocalMemoryBackend`；`valid_time` / `transaction_time` / `superseded_by` 预留。
- 记忆准入与防污染：输入分类、`accept/quarantine/reject`、候选隔离、晋升、按 task/batch 撤销与指标。
- 视频可插拔拆解管线 + 重跑/递归 + 任务/记忆血缘。
- 过滤、清洗、脱敏、质量评分、三层去重；TextDeduper / VideoFingerprinter / proven-audit 接口。
- 多模态质量门禁 `pass/suspect/fail`、`modality_scores`、`cross_modal_scores`、失败重试策略。
- 全链路 `trace_id` 与 `audit_log`。
- Demo 脚本与 pytest 测试。

### 未实现（V1 边界）

- 真实豆包/Seedance Provider、真实 ASR/OCR/视觉模型。
- 完整多租户计费、复杂 RBAC、KMS/Vault。
- Temporal/Kafka 等重任务基础设施。
- 生产级流式审核、Reranker、AB 实验（V2-3 已提供可选 pgvector）。
- 复杂知识图谱与生产级对象存储（V2-3 已提供可选 MinIO/S3 适配器）。

### 后续扩展点

- 将 `ProviderAdapter` 替换为真实豆包/Seedance 适配器。
- V2-3 可将 `SqliteVectorStore` / `JsonVectorStore` 切换为 `PgVectorStore`，将 `LocalObjectStore` 切换为 MinIO/S3。
- 将 `SynchronousTaskEngine` 替换为 Celery/RQ/Temporal。
- 增加 Harness 版本灰度、Prompt 回归评测、质量门禁可配置阈值。
- 增加记忆冲突检测、可信度/来源评分、TTL 清理任务、删除传播。

## 九、名词解释

| 名词 | 含义 |
|---|---|
| 记忆服务 | 对记忆做召回、注入、写入评估、更新合并、遗忘和反馈的业务服务，不是普通 CRUD |
| 记忆存储 | 元数据、向量、对象文件的持久化底座；V1 为 SQLite（含 `vector_index` 表）+ 本地对象目录 |
| Prompt 增强 | 把原始自然语言 Prompt 结构化为 subject/scene/action/camera/style 等可执行字段，并补充镜头、光影、动作细节 |
| Product Harness | 面向具体产品/模型的能力约束层：模板渲染、参数映射、负向约束、音画同步规则、重试策略 |
| 反复拆解 | 对同一视频支持 initial / rerun / incremental / manual / recursive 多次拆解，并保留版本、父子任务与血缘 |
| 分层去重 | 文件级 SHA256、文本 hash/相似度、向量语义相似度三层判定；只写 `dedup_relation`，不物理删除 |
| 质量门禁 | 多模态质量与安全门禁（文本/图像/音频/视频/字幕/跨模态/拆解产物），输出多模态指标、failure_modes 及 pass/suspect/fail |
| 血缘 | 记录任务、片段、产物、记忆之间的来源与派生关系，支持向上追溯和版本审计 |

## 历史版本演进记录（V2 / V3 / V4）

> 本节保留 V2/V3/V4 的演进规划与历史状态；相关能力已按后续版本落地（V5-2/V5-3 见前文与专门验收记录）。当前行为以 `openspec/specs`、`v1-contracts.md` 与 `architecture-overview.md` 为准；原规划措辞不代表当前仍待实现。

### 一、版本演进总览

| 版本 | 阶段定位 | 核心目标 | 上游/执行 | 记忆与存储 | 去重与质量门禁 |
|---|---|---|---|---|---|
| V1 | 最小闭环骨架 | 跑通生成与拆解闭环，接口对齐开源组件 | Mock Provider + 本地同步/后台任务 | LocalMemoryBackend + SQLite + 本地对象存储 | 规则/Mock 评估 + 轻量去重 |
| V2 | 真实接入与可靠执行 | 接真实模型、真实视频管线、真实基础门禁 | 豆包/Seedance 适配器 + 队列/Worker/轮询/回调 | Mem0 + PostgreSQL + pgvector + MinIO + Redis；基础防污染 + quarantine | 轻量自研文本去重（可保持或按需轻量库）+ proven-audit 异步接入 + Ayase 指标层 |
| V3 | 智能多模态与记忆闭环 | 跨模态语义评估、时序记忆、多产品 Harness、反复拆解增强 | 多模型注册/路由/熔断/降级/配额 | Graphiti（时序）+ Qdrant（可选）+ 混合召回/Rerank | 语义去重复用向量库/Mem0 + evalytic/strands-agents-evals + 失败模式库/自动重试 + 人工复核 |
| V4 | 平台化、合规与规模化 | 多租户计费、评估实验、事件总线、流式审核、跨模态扩展 | 多区域/高可用 | 冷热分层 + 跨模态/知识图谱记忆 | VLMEvalKit 离线回归 + AB/影子流量 + 策略引擎 |

### 二、配置与后端切换演进

在现有 `MEMORY_GATEWAY_MEMORY_BACKEND=local / mem0` 基础上，补充以下切换路径：

```text
# 记忆后端
V1: MEMORY_GATEWAY_MEMORY_BACKEND=local
V2: MEMORY_GATEWAY_MEMORY_BACKEND=mem0
V3: MEMORY_GATEWAY_MEMORY_BACKEND=mem0 + graphiti（时序记忆增强）

# 向量后端
V1: MEMORY_GATEWAY_VECTOR_BACKEND=sqlite（默认）/ json（可选，逻辑分组 local）
V2（可选）: MEMORY_GATEWAY_VECTOR_BACKEND=pgvector（需 PostgreSQL）
V3（可选）: MEMORY_GATEWAY_VECTOR_BACKEND=qdrant（大规模/重过滤场景，非默认）

# 文本/视频去重
V1: 轻量自研文本去重（归一化 + SHA256 + SimHash/Jaccard + 向量余弦 + 阈值）+ 视频指纹占位
V2: 轻量自研保持，或按需替换 lomboksimhash / DedupKit / SemHash；proven-audit 在异步 Worker 中接入（PyAV + PDQ + 片段级时间偏移）
V3: 语义去重复用 VectorStore / Mem0；proven-audit 持续使用

# 质量指标与语义评估
V1: 规则/Mock
V2: Ayase 指标计算层 + 自研策略层
V3: Ayase + SemanticJudge(evalytic/strands-agents-evals)
V4: 上述组件 + OfflineRegressionEvaluator(VLMEvalKit) + 策略引擎/流式审核
```

说明：

- 上述切换路径是演进目标，不代表 V1 已支持全部取值。V1 实际实现为 `MEMORY_GATEWAY_MEMORY_BACKEND=local`（默认）/ `mem0`（占位），`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`（默认）/ `json` 为本地落地值，逻辑配置名 `local` 对应本地回退。
- 新增后端必须实现既有边界接口，不改变 API 请求/响应模型与 V1 主链路。

### 三、开源组件复用与接口对齐（版本落位）

| 能力域 | 既有接口 / 边界 | V1 状态 | 引入版本 | 接入方式 |
|---|---|---|---|---|
| 上游模型与视频生成 | `ProviderAdapter.invoke`、`ProviderRequest`（无 `raw_prompt` 字段） | `MockProvider` | V2 | 豆包/Seedance 适配器实现同一接口 |
| 任务执行 | `TaskEngine.submit`、`task_run` 状态机 | `SynchronousTaskEngine` | V2 | 队列/Worker/轮询/回调实现 |
| 记忆管理 | `MemoryBackend.add/search/get/update/delete` | `LocalMemoryBackend`；`Mem0Backend` 占位 | V2 | Mem0 真实客户端接入 |
| 时序记忆 | `valid_time` / `transaction_time` / `superseded_by` | 字段预留 | V3 | Graphiti 增强层接入 |
| 向量检索 | `VectorStore.upsert/search/filter_search/delete` | `SqliteVectorStore`（默认）/ `JsonVectorStore` | V2 / V3 | pgvector；Qdrant 可选 |
| 文本去重 | `TextDeduper.compare` + `Deduplicator` | 文本归一化 + SHA256 + SimHash/Jaccard + 向量余弦 + 阈值；写 `dedup_relation` | V2: 可保持轻量自研，或按需替换 lomboksimhash / DedupKit / SemHash；V3: 语义去重复用 VectorStore/Mem0 |
| 视频指纹去重 | `VideoFingerprinter.fingerprint/compare/detect_segment_matches` | `ProvenaAuditFingerprinter`（Mock） | V2/V3 | proven-audit + PyAV/PDQ 在异步 Worker 中实现 |
| 片段搬运/裁剪检测 | `SegmentTransferDetector.detect`（proven-audit 内子能力） | `HeuristicSegmentTransferDetector` 占位 | 随 proven-audit 片段匹配能力接入 | 不单独排期；作为 `VideoFingerprinter` 的兼容子接口 |
| 多模态质量指标 | `AyaseQualityEvaluator` / `EvaluationBundle` | 规则或 Mock 评估器 | V2 | Ayase 指标计算层 + 自研策略层 |
| 语义 Judge | `SemanticJudge.judge` | 接口预留 | V3 | evalytic / strands-agents-evals |
| 离线回归评估 | `OfflineRegressionEvaluator.run` | 接口预留 | V4 | VLMEvalKit |
| 对象存储 | `ObjectStore.put_bytes/read_bytes/exists` | `LocalObjectStore`（`local://`） | V2 | MinIO / S3 兼容存储 |

### 四、分版本演进要点

#### V1 · 最小闭环骨架（历史基线）

- 阶段定位：最小闭环骨架，跑通生成与拆解闭环，接口对齐开源组件。
- 上游/执行：`MockProvider` + `SynchronousTaskEngine`，本地同步/后台任务。
- 记忆与存储：`LocalMemoryBackend` + SQLite（含 `vector_index`）+ `LocalObjectStore`。
- 去重与质量门禁：`FallbackTextDeduper` / `ProvenaAuditFingerprinter`（Mock）/ `HeuristicSegmentTransferDetector`（proven-audit 子接口）+ `AyaseQualityEvaluator` 规则或 Mock。
- 交付边界：只做接口对齐 + 本地轻量回退；真实 Provider、真实向量库、真实对象存储、队列 Worker 均不在 V1 范围。

#### V2 · 真实接入与可靠执行

- 核心目标：接真实模型、真实视频管线、真实基础门禁。
- 上游/执行：新增豆包/Seedance 适配器，统一实现 `ProviderAdapter.invoke`；将 `SynchronousTaskEngine` 替换为队列/Worker/轮询/回调实现。
- 记忆与存储：启用 `MEMORY_GATEWAY_MEMORY_BACKEND=mem0`，接入 Mem0 + PostgreSQL + pgvector + MinIO + Redis。
- 去重与质量门禁：文本去重保持轻量自研，或按需替换 lomboksimhash / DedupKit / SemHash；以 proven-audit（PyAV + PDQ + 片段级时间偏移）实现 `VideoFingerprinter`；接入 Ayase 指标计算层 + 自研策略层，保持 `QualityGate.evaluate` 输出结构不变。
- 兼容要求：`ProviderRequest` 仍不接受 `raw_prompt`；`/api/v1/*` 请求/响应契约不变。

#### V3 · 智能多模态与记忆闭环

- 核心目标：跨模态语义评估、时序记忆、多产品 Harness、反复拆解增强。
- 上游/执行：多模型注册/路由/熔断/降级/配额。
- 记忆与存储：Graphiti 时序记忆增强 + Qdrant（可选）+ 混合召回/Rerank。
- 去重与质量门禁：语义去重复用 VectorStore/Mem0；evalytic / strands-agents-evals 实现 `SemanticJudge`；proven-audit 片段匹配能力纳入 `VideoFingerprinter`，`SegmentTransferDetector` 保留为兼容子接口；增加失败模式库与自动重试。
- 配置：`MEMORY_GATEWAY_MEMORY_BACKEND=mem0 + graphiti` 组合启用；大规模/重过滤场景切换 `MEMORY_GATEWAY_VECTOR_BACKEND=qdrant`。

#### V4 · 平台化、合规与规模化

- 核心目标：多租户计费、评估实验、事件总线、流式审核、跨模态扩展。
- 上游/执行：多区域/高可用部署。
- 记忆与存储：冷热分层 + 跨模态/知识图谱记忆。
- 去重与质量门禁：VLMEvalKit 实现 `OfflineRegressionEvaluator` 离线回归；AB/影子流量 + 策略引擎 + 流式审核。
- 平台能力：在既有 `tenant_id` / `audit_log` / `trace_id` 基础上扩展计费与审计，不改 V1 API 语义。

### 五、不返工边界与评审口径

| 稳定边界 | 约束 |
|---|---|
| `ProviderAdapter.invoke` / `ProviderRequest` | 主链路只依赖该接口；真实 Provider 作为实现替换，`raw_prompt` 不进入 `ProviderRequest` |
| `MemoryBackend` 五方法 | V2 Mem0 / V3 Graphiti 均通过实现替换接入，调用方不改 |
| `VectorStore` 四方法 | `SqliteVectorStore` / `JsonVectorStore` / pgvector / Qdrant 可互换 |
| `TextDeduper` / `VideoFingerprinter` / `SegmentTransferDetector` | V1 回退实现与 V2/V3 真实组件同接口 |
| `QualityGate.evaluate` 输出 | `quality_score` / `overall_score` / `modality_scores` / `cross_modal_scores` / `failure_modes` / `decision` / `retry_action` / `human_review_required` 保持稳定；`retry_policy` 仍在 `details` 中输出 |
| `/api/v1/*` 契约 | 新增版本只做后端替换与能力增强，不破坏既有请求/响应模型 |


## V4-3 安全合规完整化

- **Prompt 注入/越狱**：默认开启 `prompt_injection_guard_enabled=true` 本地规则（系统提示窃取、角色覆盖、工具调用诱导、编码绕过、上下文污染、隐蔽指令等）；高风险在 Prompt 解析/增强前直接拦截（422 + 质量审核记录 + `safety.blocked` 审计），中风险标记 suspect 并写 `quality_evaluation` 人工审核队列（响应可选 `safety_review`）；检测不落完整原文；输出侧对 Provider 返回内容再次检查残留注入并追加 `内容安全风险` failure_mode。
- **记忆投毒防护**：默认开启 `memory_poisoning_guard_enabled=true`；检测超长、重复/高熵垃圾、指令型文本、低置信模型摘要、失败生成默认拒绝、同一 task/batch 批量异常；命中转 `quarantine` 候选并写 `poison_risk`/`poison_reasons`（`write_evaluate` 仅追加可选字段），写 `memory.poison.detected` 审计与指标；投毒候选禁止晋升/召回（不物理删除候选）。
- **AIGC 标识与溯源**：默认关闭。开启 `MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED=true` 后生成/拆解响应仅追加可选 `aigc_watermark` sidecar（task_id、tenant_id、provider/model/harness_version、时间、内容哈希、AIGC 标签、记忆引用；mode=visible/both 追加可见水印占位元数据，不改上游媒体）；记录 `aigc_provenance`，可通过 `GET /api/v1/compliance/provenance?task_id=&content_hash=&artifact_id=` 按租户查询来源链。
- **删除权与保留策略**：新增 `POST /api/v1/compliance/deletion-requests`（tenant/user/project/memory_id/video_id/task_id；soft/hard 模式）、`GET /api/v1/compliance/deletion-requests/{id}`、`POST /api/v1/compliance/retention/run`（默认关闭；支持 dry_run 与显式执行）。软删除标记 forgotten/rejected/deleted 并清理向量索引；硬删除清理记忆/候选/向量/对象引用（artifact/segment/task/video/generation）并保留最小血缘与审计占位；保留策略按天数对过期记忆/任务/审计/事件软失效或清理并写 `data_retention_run`/审计；全部租户隔离 + `compliance:manage/read` RBAC。
- **KMS/Vault、SSRF、病毒扫描、流式审核**：`app/application/security/kms.py` 统一密钥读取（local/env/vault；vault 懒加载 hvac，缺凭据/依赖显式 degraded；`MEMORY_GATEWAY_KMS_STRICT_MODE=true` 时 API Key 哈希操作 fail-closed 不静默弱化）。`app/api/v1/compliance.py` 另提供 `POST /compliance/virus-scan`、`POST /compliance/stream/scan`。UrlGuard 对视频/Webhook URL 拦截私网/元数据/链路本地（默认 localhost 白名单可配）；VirusScanService 默认 mock 放行但显式 `unscanned/degraded`，ClamAV 懒加载缺配置/依赖显式 degraded，EICAR 本地规则命中拦截并审计；StreamModerationService 默认关闭，开启后按 chunk_size 分块（带跨块重叠）检测敏感/注入残留，命中可中断并标记 suspect/block，写审计。
- 新增迁移 `migrations/009_v4_3_compliance_security.sql`（aigc_provenance/compliance_deletion_request/data_retention_run，字段可空/有默认值）。详细设计见 `docs/v4-design.md` 第 10 节。


## V4-2 事件总线 / Webhook 投递 / 死信幂等 / 画布节点状态同步

- **事件模型与发布**：统一事件信封包含 event_id、event_type、event_version、tenant_id、user_id、project_id、canvas_id、task_id、trace_id、timestamp、payload、idempotency_key、source；覆盖 task.* 生命周期、generation.completed/quality_failed、video.decompose.completed/version_diff.completed、memory.*、dedup.*、quality.review.*、provider.callback.received、eval.offline.completed、shadow.eval.recorded、canvas.node.status。主链路 best-effort 发布，payload 自动剔除 raw_prompt/密钥/敏感字段等敏感键；事件先落本地 `event_store`，外部 broker（redis/kafka/rabbitmq/nats）懒加载适配，缺配置/缺依赖/发布失败回退 local 并显式 degraded/audit/metrics，不影响主响应。
- **消费与死信**：支持按 event_type 订阅与 consumer_name+event_id 幂等回执（`event_consumer_receipt`），失败按 `MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES`/`RETRY_BACKOFF_MS` 重试，超过进入 `event_dlq`（MEMORY_GATEWAY_DLQ_ENABLED 可关）；`GET /api/v1/events`、`GET /api/v1/events/dlq`、`POST /api/v1/events/dlq/{id}/replay`、`POST /api/v1/events/flush` 可按租户查询/重放/派发。本地同步派发可验证，失败不抛出主链路。
- **Webhook 订阅投递**：`POST/GET /api/v1/webhooks/subscriptions`、`DELETE /api/v1/webhooks/subscriptions/{id}`、`GET /api/v1/webhooks/deliveries`、`POST /api/v1/webhooks/deliveries/{id}/retry`。订阅存 tenant_id/url/event_types/secret_ref/status（secret_ref 仅为引用，不存明文 secret）；投递头含 `X-Memory-Gateway-Signature: sha256=<HMAC-SHA256(timestamp.body)>`、timestamp、event-id；超时/重试退避/失败记录 `event_delivery`，超限进 DLQ；secret 仅从 `MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET` 读取，不入 payload/日志/audit detail；拒绝元数据/链路本地 URL，默认允许 localhost 测试。
- **画布同步**：默认 `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=false`。开启后 task/generation/video 生命周期事件按 tenant/canvas/project 映射为 pending/running/succeeded/failed/partial 节点状态，upsert `canvas_node_status` 并发布 `canvas.node.status` 事件；`GET /api/v1/canvas/{canvas_id}/task-status` 按租户查询。关闭时无记录无节点事件，不修改既有响应字段。
- 新增迁移 `migrations/008_v4_2_events_webhooks_canvas.sql`（event_store/receipt/DLQ/webhook_subscription/event_delivery/canvas_node_status，字段均有默认值/可空，SQLite/PG 兼容）。新增 `/health.backends` 可选 event_bus/webhook/canvas_sync 状态；`/metrics` 追加 `events`、`webhooks` 计数。详细设计见 `docs/v4-design.md` 第 9 节。


## V4-1 多租户隔离 / RBAC / API Key / 限流 / 账单与成本归因

- **租户上下文**：所有 `/api/v1/*` 请求经安全中间件统一解析 tenant_id/user_id 与可选 project/canvas 可见性；请求体、Query、`X-Tenant-Id` / `X-User-Id` Header 或 API Key 绑定均可提供，冲突（如 Header A + Body B）返回 403，不再静默覆盖。默认 local 模式未提供身份时沿用 tenant_demo/user_demo；已有数据按资源 tenant 校验，任务/审计、记忆/候选/撤销/去重、质量复核、eval/校准/shadow、harness、quota/usage、billing 跨租户访问返回 404/403。
- **RBAC**：默认 `MEMORY_GATEWAY_RBAC_ENABLED=false` 兼容本地行为。开启后角色 owner/admin/editor/viewer/auditor 按权限矩阵校验（生成/拆解提交、记忆读写、去重复核、质量审核、eval/校准、harness 管理、quota/billing 查询、API Key 管理）；角色来自 API Key、`X-Role` Header（缺省为 viewer）；未授权返回 403 并写审计 `rbac.denied`。
- **API Key**：默认关闭认证 `MEMORY_GATEWAY_API_KEY_AUTH_ENABLED=false`。开启后 `X-API-Key` 或 `Authorization: Bearer` 必需，首次无 Key 时可 bootstrap 创建管理 Key；Key 绑定 tenant_id/user_id/role/scopes/status/expires_at，DB 只存 SHA-256 hash 与前缀，创建响应仅一次返回明文；支持创建/列表/吊销/轮换（`/api/v1/api-keys`）。MEMORY_GATEWAY_KMS_BACKEND=local|env|vault，缺 pepper/凭据/依赖显式 degraded 回退本地哈希，不落明文、不进日志/audit detail。
- **限流**：`MEMORY_GATEWAY_RATE_LIMIT_ENABLED=false` 默认关闭；开启后按 tenant_id+user_id 做 60 秒滑动窗口（`MEMORY_GATEWAY_RATE_LIMIT_RPM` 默认 600），Redis 可用优先使用（懒加载 redis），否则内存回退；超限返回 429 + `Retry-After`，写审计 `rate_limit.exceeded` 与指标。
- **配额/用量/账单**：扩展 model_usage 的 task_id/harness_version/canvas_id/currency 成本归因字段。新增可选端点 `GET /api/v1/tenants/{tenant_id}/usage`（token/时长/调用/存储对象占位、day/month/all 窗口与 remaining）、`GET /api/v1/tenants/{tenant_id}/billing/summary`、`GET /api/v1/billing/costs?group_by=tenant|project|model|day`。`MEMORY_GATEWAY_BILLING_ENABLED=false` 默认关闭计费；`MEMORY_GATEWAY_BILLING_CURRENCY` 默认 USD，`MEMORY_GATEWAY_BILLING_PRICE_TABLE_PATH` 可选本地 JSON 价格表（缺失/损坏回退默认价并显式 degraded）。无数据返回空结构与零值。
- 新增迁移 `migrations/007_v4_1_tenant_security_billing.sql`（api_key 表 + model_usage 附加列，全部可空/有默认值）。未改 `ProviderRequest`、`QualityGate.evaluate` 必需字段、`write_evaluate` 既有字段、`dedup_relation` 必需字段及既有 API 路径/必需响应字段。详细设计见 `docs/v4-design.md`。


## V3-4 离线回归评估 / 阈值校准 / 人工复核反馈回流 / 影子评估

- **离线回归评估**：`OfflineRegressionEvaluator` 端口 + `LocalOfflineRegressionEvaluator` 本地规则/Mock 回退（默认 `MEMORY_GATEWAY_OFFLINE_EVAL_BACKEND=mock`）。输出 pass/suspect/fail 比例、failure_modes 分布、跨模态一致性均分、去重命中率/误判率占位、成本/耗时占位与逐用例明细。可选 `vlmeval`/`api` 懒加载，缺依赖/缺密钥/失败回退本地并显式 degraded。新增 `POST /api/v1/eval/offline-runs`、`GET /api/v1/eval/offline-runs/{run_id}`、`GET /api/v1/eval/compare?baseline_run_id=&candidate_run_id=`；默认无数据集时使用内置 4 条本地样例。
- **阈值校准**：`MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED=false` 默认关闭（不生成/不自动生效）。开启后可基于离线样本与人工复核生成 semantic_dedup duplicate/suspect、质量门禁 pass/suspect 阈值及 failure_modes 权重占位建议，记录样本量/基线/建议/预期影响/审计；`GET /api/v1/calibration/suggestions`、`POST /api/v1/calibration/apply` 显式激活并写 `threshold_config`，不会自动修改运行中 settings。
- **人工复核回流**：保留 `GET /api/v1/quality/reviews`；新增 `POST /api/v1/quality/reviews`（或 `POST /api/v1/quality/reviews/{item_id}/decision`）支持 quality/dedup/candidate 的 pass/fail/override/keep/duplicate 等决策。每次决策写 `human_review_action`（reviewer/时间/原结论/新结论/原因）、审计与离线样本标签，回写 quality_evaluation.reviewed_*（原记录/原 decision 不删除、不改写），复用 `MemoryService.feedback` 的次数/置信度门槛，并累计 `failure_mode_stat`。
- **影子/AB 指标准备**：`MEMORY_GATEWAY_SHADOW_EVAL_ENABLED=false`、`MEMORY_GATEWAY_SHADOW_EVAL_SAMPLE_RATE=0.0` 默认完全关闭；开启后按确定性采样率或任务 `options.shadow_eval=true` 显式标记，记录影子质量评估/候选 Harness/model 字段到 `shadow_eval_record` 并写 audit `shadow.eval.recorded`，不覆盖主响应。`GET /api/v1/eval/shadow` 查询；`/metrics` 追加 `offline_eval`/`calibration`/`review_feedback`/`reviews`/`shadow_eval` 基础计数。
- 新增 DB 表/列均为可选/有默认值；迁移 `migrations/006_v3_4_eval_feedback_shadow.sql` 与 SQLite `_ensure_columns` 同步。详细设计见 `docs/v3-design.md` 第 12 节。


## V4-4 策略引擎 / 冷热分层 / 跨模态与知识图谱占位 / 多区域高可用最终收尾

- **策略引擎（规则即代码）**：`configs/policies/*.json` 版本化策略（quality/dedup/memory/safety/quota）；默认内置一致回退，目录缺失或文件损坏显式 degraded。支持校验、dry-run（只评估 `changed_fields`/`would_change`，不改行为）、显式 activate/rollback、租户级/全局覆盖（全局需 admin）。新增 `GET/POST /api/v1/policies...` 端点（validate/activate/rollback，RBAC policies:read/manage）；VideoPipeline 语义去重阈值优先读取当前 tenant dedup 策略（未配置保持既有默认）。
- **冷热存储分层**：默认关闭。开启后按 `MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS` 对旧 task_run/audit_log/event_store/artifact/generation_task 做 dry-run 或显式分层：先写 `storage_archive`（含完整快照/archive_uri），成功后再标 `storage_tier=cold`；失败显式 degraded 且不丢原行，cold 数据仍可经既有 API 查询、删除/保留逻辑兼容。端点 `POST /api/v1/storage/tiering/run`、`GET /api/v1/storage/tiering/status`（RBAC storage:read/manage，租户隔离）。
- **跨模态与知识图谱占位**：`MEMORY_GATEWAY_MULTIMODAL_ENABLED=false` 默认保持原类型与召回行为；开启后允许 image/audio/video/document/entity/relation_memory 类型及 asset/modality metadata，可按实体/关系补充过滤召回。KG 默认关闭；local 表存储实体/关系并支持搜索；graphiti/neo4j 懒加载，缺配置/依赖回退 local 并显式 degraded；端点 `POST /api/v1/knowledge-graph/entities`、`POST /relations`、`GET /search`（RBAC knowledge_graph:read/manage，租户隔离）。
- **多区域/高可用与生产基线**：生产必须启用 AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS，关闭 localhost URL 白名单；使用 PostgreSQL+pgvector 多可用区主备/只读副本/PITR 备份、版本化跨区域对象存储、Redis Sentinel/Cluster、多副本 Kafka/RabbitMQ/NATS 与独立水平扩展 Worker；按租户划分区域与数据驻留，灾备按 RPO/RTO 演练；事件 DLQ/replay 支持补偿。详见 `docs/v4-design.md` 第 11 节与 `docs/architecture-overview.md`。
- **运维排障**：`GET /health`（各 backend degraded/reason）、`GET /metrics`（V1→V5 计数/耗时/降级）、`GET /api/v1/tasks/{id}/audit`、`/api/v1/events`、`/api/v1/events/dlq`、`/api/v1/webhooks/deliveries` 以及策略/存储/KG 状态端点。可选 PG 集成测试：设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后运行 `pytest -o addopts='' -q tests/integration/test_v2_3_optional_backends.py tests/integration/test_v5_2_postgres_readiness.py`；本地未设置时按 skipif 跳过。V5-2 已在本机临时 PG17 + pgvector 容器补跑，见 [docs/v5-2-production-readiness.md](docs/v5-2-production-readiness.md)；生产上线仍需在目标 PG 环境复跑。

### V1→V4 完成矩阵（最终）

| 版本 | 交付能力 |
|---|---|
| V1 | 生成主链路（解析/增强/Harness/校验/ProviderRequest 边界/QualityGate）、视频递归拆解、记忆与基础契约 |
| V2 | 记忆智能与生命周期、质量门禁/复核、安全与可观测、回放/影子基础 |
| V3-1 | 时序记忆、混合召回、重排、衰减、反馈回流、可选 Qdrant/Graphiti 等懒加载 |
| V3-2 | 模型注册/路由、配额/熔断、模型使用记录、版本化 Harness 灰度/对比/回滚 |
| V3-3 | 场景/镜头/片段递归拆解与版本 diff、语义去重、SemanticJudge、失败模式库、自动重试 |
| V3-4 | 离线回归评估/对比、阈值校准与显式 apply、人工复核反馈回流、影子/AB 评估 |
| V4-1 | 多租户隔离强化、RBAC/API Key、限流、配额/用量、账单与成本归因 |
| V4-2 | 事件总线、Webhook 订阅/HMAC 投递、幂等消费、DLQ/replay、画布节点同步 |
| V4-3 | Prompt 注入/越狱与记忆投毒防护、AIGC 标识溯源、删除权/保留策略、KMS/Vault、SSRF/病毒扫描、流式分块审核 |
| V4-4 | 策略引擎/规则即代码、冷热存储分层、跨模态/知识图谱占位、多区域/高可用运维与最终收尾 |

### 默认开关总表（关键，其余见 .env.example）

| 开关 | 默认 | 说明 |
|---|---|---|
| MEMORY_GATEWAY_PROFILE | local | 本地路径默认 |
| MEMORY_GATEWAY_AUTH_ENABLED / MEMORY_GATEWAY_RBAC_ENABLED / MEMORY_GATEWAY_API_KEY_AUTH_ENABLED | false | 本地开发可运行 |
| MEMORY_GATEWAY_RATE_LIMIT_ENABLED / MEMORY_GATEWAY_BILLING_ENABLED | false | 默认不启用 |
| MEMORY_GATEWAY_EVENT_BUS_ENABLED / MEMORY_GATEWAY_EVENT_BUS_BACKEND | true / local | 本地事件存储 |
| MEMORY_GATEWAY_WEBHOOK_ENABLED / MEMORY_GATEWAY_DLQ_ENABLED | false / true | 默认不外发 |
| MEMORY_GATEWAY_CANVAS_SYNC_ENABLED | false | 默认关闭 |
| MEMORY_GATEWAY_COMPLIANCE_ENABLED / MEMORY_GATEWAY_PROMPT_INJECTION_GUARD_ENABLED / MEMORY_GATEWAY_MEMORY_POISONING_GUARD_ENABLED | true | 本地规则防护 |
| MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED / MEMORY_GATEWAY_DATA_RETENTION_ENABLED / MEMORY_GATEWAY_STREAM_MODERATION_ENABLED / MEMORY_GATEWAY_VIRUS_SCAN_ENABLED | false | 默认关闭 |
| MEMORY_GATEWAY_POLICY_ENGINE_ENABLED | true | 读取 configs/policies |
| MEMORY_GATEWAY_STORAGE_TIERING_ENABLED / MEMORY_GATEWAY_MULTIMODAL_ENABLED / MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED | false | 默认关闭 |
| MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED / MEMORY_GATEWAY_SHADOW_EVAL_ENABLED / MEMORY_GATEWAY_AUTO_RETRY_ENABLED | false | 默认关闭 |

### 生产配置建议与已知限制

- 生产建议：PostgreSQL+pgvector（启用连接池/只读副本/PITR 备份）、Redis Sentinel/Cluster（缓存/限流）、S3 兼容版本化对象存储、Kafka/RabbitMQ/NATS 多副本事件总线、独立 Worker 与队列、Vault/Secret Manager 注入凭据；AUTH/RBAC/API_KEY/TENANT_ENFORCEMENT/KMS 全开并 `MEMORY_GATEWAY_KMS_STRICT_MODE=true`、`MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST=false`；按区域驻留租户数据并演练主备切换/备份恢复。
- 已知限制：SQLite 仅本地开发；冷热分层为归档表/标记占位（未实现真实跨区域对象迁移与热表物理清理）；KG 的 graphiti/neo4j 为懒加载适配器占位，未在缺依赖环境外网实测；多模态类型为存储/元数据占位，未引入视觉/音频向量模型；病毒扫描 ClamAV/外部 KMS Vault 需真实依赖与凭据；事件总线外部 broker 连接未在无外部环境验证，失败会显式 degraded 回退 local；本地已用临时 PostgreSQL 17 + pgvector 实例补跑迁移与最小主链路（[v5-2 验收](docs/v5-2-production-readiness.md)），但生产环境仍需按目标配置复跑；真实外部适配器与合规认证仍未完成。


## V1→V4 最终交付审计与收尾修复（补充）

- 已修复 Provider callback 被租户/API Key 中间件误拦：`POST /api/v1/provider-callbacks/*` 豁免租户鉴权并保持 HMAC 签名占位校验与幂等；callback receipt 入库前脱敏 raw_prompt/密钥字段。
- 已锁定 API Key 仅首次 bootstrap（存在任意 Key 后无 Key 创建返回 401）；明文仅创建/轮换返回一次。新增审计测试覆盖策略全局 admin 限制、租户 override 隔离、冷热归档失败不丢数据、降级健康与指标、PostgreSQL SQL 翻译，以及全部 `/api/v1` 路由（含 V5-1 新增取消端点）在文档中登记的契约反向依赖校验。
- 已移除冷热分层中的 SQLite 专用 `PRAGMA table_info`，改为可移植表清单判断；真实 PostgreSQL/pgvector 可选集成测试须设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL`；V5-2 已在本机临时 PG 容器补跑，生产部署前仍需复跑。
- 完整审计发现、生产上线前检查表、剩余风险见 `docs/final-delivery-audit.md`；架构图保留 Mermaid + ASCII 兜底。


## V5-1 生成任务幂等提交与可取消任务生命周期

- **生成幂等**：`POST /api/v1/generation/tasks` 支持可选请求头 `Idempotency-Key`（1–128 位 `[A-Za-z0-9_.:-]`）。同一租户相同 key + 相同请求体在 TTL（默认 24h，`MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS`）内重试时回放首次成功响应并带响应头 `Idempotency-Replayed: true`，不会重复执行提示词增强/Harness/模型调用/记忆写入；同 key 不同请求 409 `idempotency_conflict`，首个请求未完成 409 `idempotency_in_progress`，非法 key 422。不传 key 或 `MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=false` 时行为与 V1–V4 相同。记录在 `idempotency_record` 表（`request_fingerprint` 为规范化请求 JSON 的 SHA-256；`response_json` 为与返回客户端一致的首次响应快照；不新增 raw_prompt 列）。
- **任务取消**：`POST /api/v1/tasks/{task_id}/cancel` 在 `MEMORY_GATEWAY_TASK_ENGINE=queue` 或 `durable` 时可取消 queued/running/polling 的 `video_decompose` 任务（200，`status: canceled`；重复取消 `idempotent_replay: true`）。终态任务 409 `task_not_cancelable`；默认 synchronous 引擎的终态任务同样 409，非终态返回 409 `task_cancel_unsupported`；不存在/跨租户 404；RBAC 开启需 `task:cancel` 权限（owner/admin/editor）。取消是状态层面的 best-effort，不抢占已发起的上游调用、不回滚已写记忆。取消成功发布 `task.canceled` 事件，开启 `MEMORY_GATEWAY_CANVAS_SYNC_ENABLED=true` 时画布节点状态映射为 `canceled`。
- **调用示例**：

  ```bash
  curl -X POST http://127.0.0.1:8000/api/v1/generation/tasks \
    -H 'Content-Type: application/json' -H 'Idempotency-Key: order-20261217-001' \
    -d '{"raw_prompt":"雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"}'
  curl -X POST http://127.0.0.1:8000/api/v1/tasks/<task_id>/cancel
  ```

- 契约见 `docs/v1-contracts.md` 第 17 节，设计见 `../openspec/changes/v5-1-task-idempotency-cancel/design.md`；迁移 `migrations/011_v5_1_task_idempotency.sql`；`scripts/demo_flows.py` 已追加幂等回放与 queue 取消演示。未改 aid-studio，未改 `ProviderRequest`/`QualityGate.evaluate`/`write_evaluate`/`dedup_relation` 冻结字段。


## aid-studio 本地接入（仅规划占位，当前未接线）

aid-studio 是本地单机画布工作台（已剔除登录/租户/配额/充值），只通过 `/api/v1/*`、`/health`、`/metrics` 访问本网关，**不直接访问数据库**。**当前仅为规范/文档占位，没有具体实现**：aid-studio 代码尚未接线 memory-gateway，也没有 memory-panel 实现；以下仅是未来本地联调基线命令与文档入口，不代表已集成，真正接入需按 OpenSpec 另立 change。

```powershell
# 终端 1：memory-gateway（默认 local/mock，无需密钥）
cd memory-gateway
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/metrics
```

```sh
# 终端 2：aid-studio Web 开发端（aid-studio 自有 Java 后端默认 http://127.0.0.1:8080）
cd G:\Project\aid-studio\frontend\web
cp .env.example .env.local       # NEXT_PROXY_TARGET 默认 http://127.0.0.1:8080
npm ci && npm run dev             # Node 22.22.0 / npm 10.9.4
```

- 网关 API Base 默认 `http://127.0.0.1:8000`；aid-studio 前端开发通过 `/url` 同源代理到 `NEXT_PROXY_TARGET`（默认其自有后端 8080），生产为同源 `/aid`。CORS 不是安全边界，浏览器不得持有网关密钥。
- 展示点与接入契约见 [aid-studio 接入说明](../../aid-studio/doc/memory-gateway-integration.md) 与 [openspec/specs/aid-studio/](../openspec/specs/aid-studio/)：generation-node、video-node 现有展示组件保留，memory-panel 为规划项；不把完整 C 端画布重做进网关，不恢复已剔除的企业功能。
