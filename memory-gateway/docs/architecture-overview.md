# 记忆增强 AI 编排网关 · 总体架构基线

> 状态：**总体架构基线（现行）**。本文件描述三层架构、模块职责、边界与选型；不承载逐版本配置长表或接口字段清单。
>
> 文档关系与依据：
> - 行为真相源：[openspec/specs/memory-gateway/](../../openspec/specs/memory-gateway/)（10 个能力域）与 [openspec/specs/aid-studio/](../../openspec/specs/aid-studio/)（4 个能力域）
> - 契约：[docs/v1-contracts.md](v1-contracts.md)（按行为/字段冻结，不按文件路径冻结）
> - 工程标准：[docs/engineering-standards.md](../../docs/engineering-standards.md)（目录/依赖/契约/测试/安全/OpenSpec 工作流）
> - 历史演进设计：[v2-design.md](v2-design.md)、[v3-design.md](v3-design.md)、[v4-design.md](v4-design.md)（当前行为以 openspec/specs 与 v1-contracts 为准）
> - 审计与上线清单：[final-delivery-audit.md](final-delivery-audit.md)

## 1. 架构定位

整体为三层架构：

> C 端工作台层（aid-studio 本地画布工作台）— 中间记忆增强 AI 编排网关层（memory-gateway）— 上游 AI 供应商层

- **C 端工作台层**：aid-studio，本地画布工作台（Next.js 创作端 + 单机 Java 服务端）；已剔除登录、租户、配额、充值，规划中只通过 `/api/v1/*`、`/health`、`/metrics` 访问网关，不直接读网关数据库；不把完整 C 端画布重做进网关。**当前 aid-studio 接入仅是在文档/规格中的规划占位，没有具体实现或接线代码，已暂缓（不是剔除）**。
- **中间层**：memory-gateway，不只是转发网关，而是记忆增强编排核心：统一承接请求、主动召回与写入记忆、强制 Prompt 增强与产品 Harness、视频反复拆解、治理去重、模型路由/熔断/配额、多模态质量与安全门禁、事件/Webhook/画布同步、合规与策略治理、响应后处理。
- **上游层**：豆包/Seedance 等模型与视频生成供应商；由 `ProviderAdapter` 适配，默认 Mock，真实适配器按配置懒加载。

## 2. 总体架构图

```mermaid
flowchart TB
  subgraph CLIENT["C 端工作台层"]
    WB["aid-studio 本地画布工作台<br/>canvas / generation-node / video-node / memory-panel（规划）"]
  end

  subgraph GATEWAY["中间框架层：记忆增强 AI 编排网关"]
    GW["接入与安全<br/>身份/租户/RBAC/API Key/限流/trace"]
    ORCH["生成编排器 + 任务引擎<br/>同步 / queue / 回调"]
    PE["Prompt 解析 → 增强 → 记忆注入 → Harness → 校验"]
    MEM["记忆服务<br/>召回/写入评估/隔离候选/更新/遗忘/反馈"]
    VD["视频反复拆解<br/>预处理/场景/关键帧/OCR/ASR/摘要/递归"]
    GOV["治理与去重<br/>清理/脱敏/评分/分层去重"]
    RT["模型注册 / 路由 / 熔断 / 配额<br/>Provider Adapter"]
    QG["多模态质量与安全门禁<br/>FastGate 必跑 / DeepJudge 按需"]
    EV["事件总线 / Webhook / DLQ<br/>画布节点状态同步"]
    COMP["合规 / 策略引擎 / 冷热分层<br/>跨模态与知识图谱占位"]
    OB["可观测：日志 / 指标 / 审计 / 成本占位"]
    STORE[("默认 local：SQLite + 本地向量/对象存储<br/>可选：PostgreSQL + pgvector / Qdrant / Redis / S3")]
  end

  subgraph UPSTREAM["上游 AI 供应商层"]
    LLM["豆包等 LLM"]
    VGEN["Seedance 等视频生成"]
    OTHER["其他模型 / API"]
  end

  WB --> GW
  GW --> ORCH
  ORCH --> PE
  ORCH --> MEM
  ORCH --> VD
  ORCH --> QG
  ORCH --> EV
  PE --> RT
  RT --> LLM
  RT --> VGEN
  RT --> OTHER
  MEM --> GOV
  VD --> GOV
  GOV --> MEM
  MEM --> STORE
  VD --> STORE
  ORCH --> STORE
  ORCH --> OB
  QG --> OB
  VD --> OB
  EV --> OB
  COMP --> ORCH
  WB -.->|"仅 /api/v1/*、/health、/metrics"| GW
```

**文本版架构图（兜底）**

```text
+--------------------------------------------------------------------------+
| C 端工作台层 — aid-studio 本地画布工作台（已剔除登录/租户/配额/充值）
+--------------------------------------------------------------------------+
|  用户 --> 本地画布（canvas / generation-node / video-node / memory-panel 规划）
|        仅调用网关 /api/v1/*、/health、/metrics（经服务端/同源代理，不直连 DB）
+--------------------------------------------------------------------------+
                                    |
                                    v
+--------------------------------------------------------------------------+
| 中间框架层 — 记忆增强 AI 编排网关（memory-gateway）
+--------------------------------------------------------------------------+
|  [接入与安全] 身份/租户上下文 · RBAC · API Key · 限流 · trace
|  [编排与任务] GenerationOrchestrator · 同步引擎 / queue 引擎 · 回调 · 幂等与取消
|  [Prompt 增强与 Harness] 解析 --> 通用增强 --> 记忆注入 --> 产品 Harness
|                         --> 校验 --> ProviderRequest 映射（无 raw_prompt）
|  [记忆服务] 召回 / 注入 / 写入评估 / 隔离候选 / 更新 / 遗忘 / 反馈 / 血缘
|  [视频反复拆解] 预处理 -> 场景/镜头 -> 关键帧 -> OCR/视觉/ASR -> 摘要/实体
|                 -> Embedding -> 递归/增量/重跑/版本树与差异/取消
|  [治理与去重] 过滤/清洗/脱敏/质量评分 -> SHA256 -> proven-audit 片段指纹
|                -> 文本近重复 -> 向量语义 -> 灰区审核（只写 dedup_relation）
|  [模型路由与上游适配] 模型注册 --> 路由/能力过滤/熔断/配额 --> ProviderAdapter
|  [质量与安全门禁] FastGate 必跑 · DeepJudge 按需 · 多模态与跨模态门禁
|  [平台治理] 事件总线/Webhook/DLQ/画布同步 · 合规守卫 · 策略引擎 · 分层
|               · 冷热存储 · 跨模态/知识图谱占位 · 审计/指标/成本占位
|  [存储] 默认 SQLite + 本地对象/向量；可选 PostgreSQL+pgvector / Qdrant / Redis / S3
+--------------------------------------------------------------------------+
                                    |
                                    v
+--------------------------------------------------------------------------+
| 上游 AI 供应商层
|  豆包等 LLM · Seedance 等视频生成 · 其他模型/API（默认 Mock）
+--------------------------------------------------------------------------+
```

## 3. 三层职责

| 层 | 职责 |
|---|---|
| C 端工作台层（aid-studio） | 本地画布节点编排、发起生成/拆解/记忆请求、展示结果与状态；本地单机操作者；不恢复登录/租户/配额/充值。 |
| 中间框架层（memory-gateway） | 身份/租户/RBAC 与限流、生成编排、任务引擎、记忆召回/写入/治理、Prompt 增强与 Harness、视频拆解、去重、模型路由与上游适配、多模态质量与安全门禁、事件/合规/策略/存储治理、可观测与审计。 |
| 上游 AI 供应商层 | 豆包等 LLM、Seedance 等视频生成及其他模型/API；通过 ProviderAdapter 适配，默认 Mock，真实适配器按配置懒加载。 |

## 4. 中间层核心模块与职责

1. **接入与安全**（`app/api/security_middleware.py`、`app/application/security/`）：统一解析 tenant/user/project/canvas 上下文、冲突拒绝、API Key、RBAC、限流、KMS/密钥接口与合规守卫。
2. **生成编排与任务引擎**（`app/application/orchestration/`、`app/infrastructure/tasks/`）：`GenerationOrchestrator` 强制生成链路；`SynchronousTaskEngine` 默认、`QueueTaskEngine` 进程内队列回退（旧 `queue` 模式，Worker/重试/超时/取消）与 `DurableQueueTaskEngine` 数据库持久租约队列（`durable` 模式，多 Worker/租约 reclaim）；任务查询、幂等记录、Provider 回调。
3. **Prompt 增强与产品 Harness**（`app/application/prompt/`）：解析、通用增强、记忆注入、Harness 模板/参数映射/负向约束/音画同步规则、校验、协议映射与多版本灰度/回滚。
4. **记忆服务**（`app/application/memory/`）：召回（混合召回/重排/时序过滤）、注入、写入评估、防污染准入、候选隔离与晋升、更新/遗忘、反馈、血缘、指标。
5. **视频反复拆解**（`app/application/video/`）：可插拔拆解管线、递归/增量/重跑/版本树/差异、取消、片段/产物/记忆血缘。
6. **治理与去重**（`app/application/dedup/`）：文件/文本/片段/语义分层去重、阈值与策略、`dedup_relation` 与人工复核、SemanticJudge 可选适配。
7. **模型路由与上游适配**（`app/application/routing/`、`app/infrastructure/providers/`）：模型注册、策略路由、能力过滤、fallback、熔断、配额、真实/Mock Provider 适配与回调。
8. **质量与安全门禁**（`app/application/quality/`、`app/application/compliance/`）：`QualityGate.evaluate`、FastGate/DeepJudge、失败模式库、审核队列、复核回流、校准/影子评估、Prompt 注入/投毒守卫、AIGC 溯源、删除/保留、SSRF/病毒/流式审核。
9. **事件与平台治理**（`app/application/events/`、`policy/`、`storage/`、`knowledge_graph/`、`eval/`、`billing/`）：事件总线/Webhook/DLQ、画布同步、策略引擎、冷热分层、跨模态/KG 占位、离线评估、用量/账单。
10. **可观测与存储**：`app/observability/`（审计/指标/结构化日志）；默认 SQLite + 本地对象/向量存储，可选 PostgreSQL+pgvector、Qdrant、Redis、S3/MinIO 等（懒加载，失败回退并显式 degraded）。

## 5. 三个核心闭环

### 5.1 请求闭环

```text
用户请求（aid-studio 画布节点）
→ 接入网关（身份/租户/RBAC/限流）
→ 编排器 → 记忆召回 → 注入
→ Prompt 解析 / 通用增强 / 记忆注入 / 产品 Harness / 约束校验
→ 模型路由与上游适配 → 上游生成
→ 多模态质量与安全门禁
→ 响应后处理 → 返回工作台
→ 可沉淀内容经写入评估、治理去重后写入记忆
```

### 5.2 记忆闭环

```text
召回记忆 → 注入 Prompt → 生成结果
→ 写入评估（write_evaluate）→ 过滤 / 清洗 / 脱敏 / 去重
→ 更新 / 合并 / 版本化 → 遗忘 / 衰减
→ 用户反馈反哺记忆与 Harness
```

### 5.3 视频拆解闭环

```text
视频登记 → 多粒度拆解 → 递归 / 增量 / 重跑（可取消）
→ 治理清洗去重 → 写入记忆库
→ 血缘与版本记录 → 工作台检索 / 复用
```

## 6. 视频反复拆解管线：模型/工具调用边界

底层视觉、语音、OCR、视频理解与生成模型不在本项目自研范围内：V1 只做 Mock 与接口对齐，V2/V3 通过适配器调用现有工具、模型或 API，不把模型权重、训练流程或底层算法纳入仓库。

自研边界仅包括：管线 DAG 与节点编排（`preprocess → scene_detect → keyframe → ocr / visual_caption / asr → summarize_entity → embedding → recursive/rerun`）、反复拆解机制（递归/增量/重跑/人工触发/版本血缘）、治理去重策略与 `dedup_relation` 编排、质量门禁策略（pass/suspect/fail、failure_modes、retry_action）、记忆准入（分类、accept/quarantine/reject、防污染与隔离候选）。

| 节点 | 本地默认（Mock/接口状态） | 可选真实实现（懒加载） |
|---|---|---|
| 预处理 `preprocess` | 本地元数据占位 | FFmpeg / PyAV |
| 场景镜头切分 `scene_detect` | 确定性 Mock 场景 | PySceneDetect 等 |
| 关键帧 `keyframe` | 本地 JSON 占位 | 规则采样 + 清晰度筛选等 |
| OCR `ocr` | 确定性 Mock 文本 | PaddleOCR 等 |
| 视觉描述 `visual_caption` | 复用镜头描述占位 | 视觉 LLM 等 |
| ASR `asr` | 确定性 Mock 语音文本 | faster-whisper 等 |
| 摘要/实体 `summarize_entity` | 规则合并 + 实体抽取 | LLM API + 自研结构化 Prompt/Schema 校验 |
| Embedding `embedding` | 本地确定性向量 | 可选向量模型 |
| 视频指纹去重 | `ProvenaAuditFingerprinter` 占位（接口对齐 proven-audit） | proven-audit（PyAV + PDQ + 片段级时间偏移） |
| 质量指标 | 规则 / Mock 评估器 | Ayase 指标层等可选实现 |

所有真实节点适配器必须与对应 `domain/ports` 接口一致；默认配置全部为 `mock`，未安装真实依赖或未配置密钥时必须回退到 Mock/本地实现并显式 degraded，保持既有 API 契约不变。

## 7. 关键约束

1. 用户原始 Prompt 不允许直通上游，必须经过增强与 Harness；`ProviderRequest` 无 `raw_prompt` 且 `extra="forbid"`。
2. 记忆库不是被动存储，必须参与召回、注入、写入评估和更新。
3. 用户数据和拆解产物入记忆库前必须过滤、清洗、脱敏、质量评分和去重。
4. 视频拆解必须支持反复拆解、版本化、父子任务和血缘，并提供可取消的队列生命周期。
5. 生成结果必须经过多模态质量与安全门禁，检测文本/图像/音频/视频/字幕/跨模态/拆解产物质量问题及违和感、错位、音画不同步等 failure_modes。
6. 全链路支持租户隔离、异步任务、幂等、审计和可观测；任何 `/api/v1/*` 新增端点必须有契约登记、租户隔离和 RBAC 校验。
7. 记忆写入必须先做输入分类与准入；系统 Prompt、Harness 模板、增强 Prompt 禁止回灌用户记忆，灰区写入进入隔离候选区。
8. 默认 local/mock 路径必须可运行；真实外部依赖缺失时显式 degraded 回退，不得伪造成功；密钥只从环境变量/Secret Manager 读取，不落库/日志/audit/payload。
9. 契约按行为/字段冻结，不按文件路径冻结；不修改既有 `/api/v1/*` 路径/请求字段/必需响应字段及 `ProviderRequest`、`QualityGate.evaluate`、`write_evaluate`、`dedup_relation` 既有必需字段。

## 8. 记忆防污染与写入准入（Memory Admission & Pollution Control）

记忆库不是“所有输入都写”，必须先做写入准入与防污染。

### 8.1 输入分类路由

- `chitchat` / `test` / `invalid`：闲聊、测试、无意义输入，直接丢弃，不写记忆。
- `ephemeral_instruction`：一次性临时指令，只写 `working_memory` / `session_memory`，短 TTL，不进长期记忆。
- `candidate_memory`：候选长期记忆，进入 `write_evaluate`。
- `system` / `harness` / `enhanced_prompt`：系统提示、Harness 模板、增强后 Prompt，禁止作为用户记忆写入。
- `failed` / `rejected` / `low_quality`：失败、被拒绝、低质量生成，默认不写长期记忆，可进入负面候选并标记待审核。
- `sensitive` / `violation`：敏感违规内容，拦截并审计。

### 8.2 write_evaluate 必须输出

`worth_remembering`、`memory_type`、`scope`（session/canvas/project/user）、`importance`、`confidence`、`ttl_at`、`source_type`、`pollution_risk`、`decision`（accept/quarantine/reject）——上述既有必需字段不得破坏。

### 8.3 暂存 / 隔离区

灰区或低置信度写入 `memory_candidate` / quarantine，不参与主召回；经用户再次确认、复用或人工审核后才晋升主记忆；超时/低质自动丢弃；支持按 `task_id` / `batch_id` 撤销写入。

### 8.4 禁止回灌污染

`enhanced_prompt` / `harness_template` / `system_prompt` 不得写入用户记忆；上游响应必须过质量门禁且带 `source` / `confidence` 才可写；模型摘要/标签低置信度只能进入暂存区。

### 8.5 负面记忆防噪

单次拒绝不直接永久生效；需次数/置信度门槛，可撤销、可过期；区分“本次拒绝”与“长期禁忌”。

### 8.6 指标与审计

记录写入拒绝率、暂存晋升率、冲突率、用户删除率、召回噪声率等；保留 `audit_log` / `trace_id`，支持按 `task_id` / `batch` 撤销写入。详细 Requirement/Scenario 见 [memory-service spec](../../openspec/specs/memory-gateway/memory-service/spec.md) 与 [security-compliance spec](../../openspec/specs/memory-gateway/security-compliance/spec.md)。

## 9. 文本去重与视频指纹去重选型

### 9.1 文本去重

- 默认：轻量自研 `FallbackTextDeduper`（文本归一化 + SHA256 精确去重 + 轻量 SimHash/Jaccard 近重复 + 向量余弦语义去重 + 阈值决策 + `dedup_relation` 写入），**不依赖外部文本去重库作为默认**。
- 分层顺序：文件/内容 SHA256 → proven-audit 片段级检测 → 文本精确/近重复 → 向量语义相似 → 灰区审核。
- 语义去重复用 `VectorStore`，不另造向量引擎；`SemanticJudge` 为可选适配（默认 mock）。
- 去重作用域必须带 `tenant_id` / `project_id` / `canvas_id` / `memory_type`，不能跨租户；不物理删除，写 `dedup_relation`，保留 `duplicate_of` 关联。

### 9.2 视频指纹去重（对齐 proven-audit）

- 接口对齐 **proven-audit**：PyAV 解码 + PDQ 帧哈希 + 片段级时间偏移匹配；`VideoFingerprinter` 端口含 `fingerprint/compare/detect_segment_matches`。
- 术语说明：文档统一使用 `proven-audit`；既有代码标识 `ProvenaAuditFingerprinter` / 配置值 `provena_audit` 保持兼容（改名不是纯文档变更）。`MEMORY_GATEWAY_VIDEO_FINGERPRINTER` 默认 `mock`，非默认依赖。
- 分层顺序：文件 SHA256 → proven-audit 片段级检测 → 文本 / 语义去重；默认保留接口 + Mock/占位回退，真实 proven-audit 适配需显式配置且依赖缺失回退 Mock 并显式 degraded。
- `dedup_relation` 输出至少包含：`dedup_level=video_segment`、`similarity`、`time_offset_ms`、`source_segment_range`、`target_segment_range`、`decision`；灰区进入 `suspected_duplicate` 审核队列，不物理删除。

## 10. 向量检索选型澄清

- **默认是本地 `sqlite`**（`MEMORY_GATEWAY_VECTOR_BACKEND=sqlite`），可选 `json`；`sqlite`/`json` 属逻辑分组 `local`；默认路径不依赖 pgvector 或 Qdrant。
- **pgvector 是可选的生产后端**（`MEMORY_GATEWAY_VECTOR_BACKEND=pgvector`，需 `MEMORY_GATEWAY_DB_URL` 指向 PostgreSQL）；缺 PostgreSQL/依赖时回退 `sqlite` 并显式 degraded。不在文档中写成“默认 pgvector”。
- **Qdrant 是可选适配器**（`MEMORY_GATEWAY_VECTOR_BACKEND=qdrant`）：懒加载 `qdrant_client`，配置 `QDRANT_URL` 后才尝试 probe；缺失/失败回退 `sqlite` 或 `pgvector` 并显式 degraded，绝不是默认依赖。
- 枚举：`sqlite | json | pgvector | qdrant`；新增后端必须实现 `VectorStore` 四方法（`upsert/search/filter_search/delete`），不改变 API 请求/响应模型与生成主链路。
- 去重阈值、策略与降级细节见 [dedup spec](../../openspec/specs/memory-gateway/dedup/spec.md) 与 [v3-design.md](v3-design.md) 的 Qdrant 可选章节。

## 11. 质量门禁自研边界与分级门禁

### 11.1 自研边界

自研的是：`QualityGate.evaluate` 接口与输出 schema（`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`）、Judge Prompt/Rubric 模板、确定性规则（关键词覆盖、时间轴对齐、字幕/ASR 对齐、时长/分辨率/镜头数校验）、抽帧/分段策略、聚合评分、阈值、pass/suspect/fail 决策、`failure_modes → retry_action` 映射、评测集/校准/人工复核回流、成本与延迟控制（FastGate vs DeepJudge）。

不自己训练多模态基座模型，不手写光流/口型/IQA 底层算法，不自己实现 CLIP/Embedding 模型；Ayase、LLM/VLM Judge、VLMEvalKit 等仅为可选适配器，缺失时回退规则/Mock/FastGate 并显式 degraded。

### 11.2 分级门禁

- **FastGate（默认每次必跑，低成本）**：文本格式/长度/关键词覆盖/负面约束、ASR-字幕-音画时间轴对齐、向量/Embedding 相似度、Ayase 基础指标（可用时）。
- **DeepJudge（可疑/失败/重点任务，可选抽样）**：Text LLM Judge、VLM Judge、跨模态一致性综合评分；由 `MEMORY_GATEWAY_DEEP_JUDGE_MODE` 等显式开启，默认关闭。
- 三个作用点不变：生成前预检、生成后多模态门禁、拆解产物入记忆前门禁。
- 详细 Requirement/Scenario 见 [quality-gate spec](../../openspec/specs/memory-gateway/quality-gate/spec.md)；阈值校准/影子评估/审核队列在 [docs/v3-design.md](v3-design.md) 与 openspec/specs 中定义。

## 12. 开源组件复用与接口对齐

总体原则：不自研重复组件。V1 做**接口对齐 + 本地轻量回退**，不引入真实开源组件的运行时强依赖；V2 起按“实现替换、接口不变”的方式逐层接入可选真实组件，`GenerationOrchestrator` / `MemoryService` / `QualityGate` 主链路不返工。

| 能力域 | 对齐接口 / 边界 | 默认本地回退 | 可选真实组件 |
|---|---|---|---|
| 记忆管理 | `MemoryBackend.add/search/get/update/delete` | `LocalMemoryBackend`（SQLite + `vector_index`） | Mem0（可选，缺依赖回退 local） |
| 时序记忆 | `valid_time` / `transaction_time` / `superseded_by` | 字段预留 + 本地时序适配（mock） | Graphiti（可选） |
| 向量检索 | `VectorStore.upsert/search/filter_search/delete` | `SqliteVectorStore`（默认）/ `JsonVectorStore` | pgvector（可选，需 PostgreSQL）；Qdrant（可选） |
| 文本去重 | `TextDeduper.compare` | 自研 `FallbackTextDeduper`（归一化/SHA256/SimHash/Jaccard/向量余弦） | 无默认外部库；语义层复用 VectorStore |
| 视频指纹去重 | `VideoFingerprinter.fingerprint/compare/detect_segment_matches` | `ProvenaAuditFingerprinter`（Mock/占位，对齐 proven-audit） | proven-audit（可选，PyAV+PDQ+片段偏移） |
| 片段搬运/裁剪检测 | `SegmentTransferDetector.detect` | 启发式占位 | proven-audit 子能力（可选） |
| 多模态质量指标 | `AyaseQualityEvaluator` / `EvaluationBundle` | 规则或 Mock 评估器 | Ayase 指标层（可选） |
| 语义 Judge | `SemanticJudge.judge` | mock/规则接口 | evalytic / api 适配（可选） |
| 离线回归评估 | `OfflineRegressionEvaluator.run` | 本地规则/Mock | VLMEvalKit / api（可选） |
| 上游模型/视频生成 | `ProviderAdapter.invoke`、`ProviderRequest`（无 `raw_prompt`） | `MockProvider` | 豆包 / Seedance 适配器（可选，按配置） |
| 任务执行 | `TaskEngine.submit`、`task_run` 状态机 | `SynchronousTaskEngine`（默认）/ `QueueTaskEngine`（本地进程内）/ `DurableQueueTaskEngine`（数据库租约队列，`task_engine=durable`） | 可选外部队列/Worker（非默认） |
| 对象存储 | `ObjectStore.put_bytes/read_bytes/exists` | `LocalObjectStore`（`local://`） | MinIO / S3 兼容存储（可选） |

接口对齐要求：替换组件只新增实现类，不修改 `GenerationOrchestrator` 主链路和既有 API 请求/响应模型；`ProviderRequest` 继续无 `raw_prompt`；`QualityGate.evaluate` 输出保持稳定；`/api/v1/*` 既有契约保持不变，新增能力通过可选字段或新端点提供。

## 13. 接口与数据演进约束

- 不破坏既有端口：`MemoryBackend` / `VectorStore` / `TextDeduper` / `VideoFingerprinter` / `QualityGate` / `Evaluator` / `SemanticJudge` / `OfflineRegressionEvaluator` / `TaskEngine`。
- 新增能力通过新增字段、可选配置或新适配器实现；迁移只增不减（`CREATE TABLE IF NOT EXISTS`/可空或默认列），编号 `migrations/NNN_*.sql` + SQLite `SCHEMA_SQL` 同步；详见 [migrations/README.md](../migrations/README.md)。
- 契约按行为/字段冻结，不按文件路径冻结；目录调整不得改变 `/api/v1/*` 路径、请求字段与必需响应字段（见 [v1-contracts.md](v1-contracts.md) 第 1 节）。
- 所有 `/api/v1/*` 新增端点必须具备契约登记、租户隔离、RBAC 校验与 contract/integration 测试；测试门禁见 [engineering-standards.md](../../docs/engineering-standards.md) 第 4 节。

## 14. 代码分层目录（当前落地）

```text
memory-gateway/
├─ app/
│  ├─ api/v1/                    # HTTP 协议转换（generation/video/memory/tasks/models/quality/eval/admin/events/compliance/policies/storage/knowledge_graph 等）
│  ├─ application/
│  │  ├─ contracts.py            # API/application 请求 DTO
│  │  ├─ orchestration/          # 生成/视频用例、任务查询/生命周期、幂等、回调
│  │  ├─ prompt/                 # 解析、增强、Harness、校验、映射
│  │  ├─ video/                  # 拆解管线、节点、递归/版本
│  │  ├─ memory/                 # 记忆服务、准入、治理、时序/混合召回
│  │  ├─ dedup/                  # 分层去重与语义去重
│  │  ├─ quality/                # 质量门禁、失败模式、复核
│  │  ├─ routing/                # 模型路由、熔断、配额
│  │  ├─ events/                 # 事件总线、Webhook、画布同步
│  │  ├─ security/               # RBAC、API Key、限流、KMS、身份上下文
│  │  ├─ compliance/             # 注入/投毒守卫、水印、删除/保留、SSRF、病毒、流式审核
│  │  ├─ eval/                   # 离线评估、校准、影子评估
│  │  ├─ billing/、policy/、storage/、knowledge_graph/、response/
│  ├─ domain/{models,enums,errors,policies,ports}/   # 纯领域模型/错误/策略/端口
│  ├─ infrastructure/            # persistence、vector、memory、providers、tasks、media、dedup、quality、storage、cache
│  ├─ observability/             # 审计、指标、结构化日志
│  ├─ config/                     # settings.py 环境变量与默认值；preflight.py 生产配置 preflight
│  ├─ container.py               # 组合根：按配置选择适配器并注入
│  ├─ main.py、worker.py
├─ configs/                      # harness、models、policies、quality 配置
├─ migrations/                   # PostgreSQL 增量迁移（001–012）与 README
├─ scripts/                      # demo_flows.py 一键 demo、migrate_postgres.py 迁移器、production_preflight.py
├─ tests/{unit,contract,integration,e2e}/
└─ docs/                         # 契约、总体架构、历史设计、审计
```

依赖方向：`api → application → domain ← infrastructure`；`application` 不 import `infrastructure`/`api`，`api` 不 import `infrastructure`；组合根 `app/container.py` 装配 adapter。默认 local 路径只使用 Mock Provider、SQLite、`SqliteVectorStore` 与本地对象存储；真实适配器由 infrastructure 工厂/组合根按配置选择，不进入 application 业务分支。aid-studio 侧最小接入结构见 [engineering-standards.md](../../docs/engineering-standards.md) 第 1.2 节。

V5-2 生产就绪补充：`app/config/preflight.py` 对 `MEMORY_GATEWAY_PROFILE=production|prod` 在 `build_container()` 前做静态安全基线检查（失败 fail-closed，不建数据库/不注册路由）；`app/infrastructure/persistence/migrations.py` + `scripts/migrate_postgres.py` 是 001–012 可重复迁移执行器，按 `schema_migration` 补缺并记录全部 12 个版本；真实 PG/pgvector 验收见 [v5-2-production-readiness.md](v5-2-production-readiness.md)。

V5-3 持久化任务队列补充：`MEMORY_GATEWAY_TASK_ENGINE=durable` 使用 `app/infrastructure/tasks/durable_queue_engine.py::DurableQueueTaskEngine` 与 `task_queue_job`（迁移 012）；按数据库租约领取、运行中续租、租约过期 reclaim、重试退避、超时与取消条件更新。`app/worker.py` 或独立进程可消费同一队列，`VideoService.run_durable_job` 通过容器注册的 `video_decompose` handler 重建执行上下文；旧 synchronous / queue 模式保持。验收见 [v5-3-durable-task-queue.md](v5-3-durable-task-queue.md)。

V5-4 可观测性与告警补充：`app/observability/{alerting,prometheus,snapshot}.py` 在既有 `/metrics` JSON 之上追加 `durable_queue`、`quota`、`alerts` 快照；`GET /metrics?format=prometheus|prom` 输出 Prometheus 文本，`GET /alerts` 输出无状态阈值告警（degraded、DLQ、失败率、延迟、队列、配额、成本）；阈值来自 `MEMORY_GATEWAY_ALERT_*`，默认不依赖 Prometheus/OpenTelemetry SDK。验收见 [v5-4-observability-alerting.md](v5-4-observability-alerting.md)。

V6-1 数据治理与规模化基线：QualityGate/MemoryService 读取租户 policy 阈值；`StorageTieringService` 增加归档恢复（`storage.tiering.restore`）与 restored 归档副本清理（`storage.archive.purged`），API 为 `POST /api/v1/storage/tiering/restore` 与 `POST /api/v1/storage/tiering/archive/purge`；`scripts/capacity_probe.py` 提供单进程容量基线，结果见 [v6-data-governance-capacity.md](v6-data-governance-capacity.md) 与 [v6-capacity-baseline.json](v6-capacity-baseline.json)。多模态/真实视频指纹/外部图谱仍需真实模型或外部依赖，未纳入本次。

V6-2 高级能力补强：显式 DB quality 策略增加 quality_pass_threshold 边界；MemoryService/搜索支持 modality 过滤与 metadata 展示；KnowledgeGraphService 支持有界 1–3 跳邻域；ProvenaAuditFingerprinter 修复 PDQ numpy API 并提供真实 64 hex 指纹/汉明比较（media 可选依赖）；capacity probe 支持 --concurrency/--db-url 并保存 PG 基线。

V7-1 真实 AI 节点适配器：`app/infrastructure/media/doubao_ai.py` 提供 `doubao_vision` caption、`llm` summary、`doubao` embedding 的 OpenAI-compatible HTTP 实现；在 `DOUBAO_API_KEY` 与对应 `DOUBAO_*_MODEL` 手动配置且 task_engine 为 queue/durable 时启用，失败显式回退 Mock/degraded。默认 mock；无真实 Key 时仅由 httpx MockTransport 契约测试验证。

## 15. 演进索引（历史设计 → 现行真相源）

> 详细配置切换长表与阶段工作项已迁出本文件，避免与现行配置/规格重复；按版本阅读以下历史设计，并以 `openspec/specs` 与 `v1-contracts.md` 为当前行为/契约依据。

| 版本 | 主题 | 历史设计与变更入口 | 现行行为规格 |
|---|---|---|---|
| V1 | 最小闭环、V1 契约冻结 | [v1-contracts.md](v1-contracts.md) / [v2-design.md](v2-design.md) | [generation](../../openspec/specs/memory-gateway/generation/spec.md)、[memory-service](../../openspec/specs/memory-gateway/memory-service/spec.md)、[video-decompose](../../openspec/specs/memory-gateway/video-decompose/spec.md) |
| V2-1～V2-4 | Provider 适配/任务引擎、媒体管线、PostgreSQL/pgvector/Mem0/Redis、Ayase/DeepJudge/安全可观测 | [v2-design.md](v2-design.md)；[v1-contracts.md](v1-contracts.md) §8–9 | [routing-provider](../../openspec/specs/memory-gateway/routing-provider/spec.md)、[quality-gate](../../openspec/specs/memory-gateway/quality-gate/spec.md)、[platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md) |
| V3-1～V3-4 | 时序/混合召回/Rerank/Qdrant 可选、模型路由/Harness、语义去重/递归拆解/SemanticJudge/自动重试、离线评估/校准/复核/影子 | [v3-design.md](v3-design.md)；[v1-contracts.md](v1-contracts.md) §10–12 | [memory-service](../../openspec/specs/memory-gateway/memory-service/spec.md)、[prompt-harness](../../openspec/specs/memory-gateway/prompt-harness/spec.md)、[dedup](../../openspec/specs/memory-gateway/dedup/spec.md)、[quality-gate](../../openspec/specs/memory-gateway/quality-gate/spec.md) |
| V4-1～V4-4 | 多租户/RBAC/API Key/限流/账单、事件总线/Webhook/画布同步、安全合规、策略/冷热分层/KG/多区域 | [v4-design.md](v4-design.md)；[v1-contracts.md](v1-contracts.md) §13–16 | [security-compliance](../../openspec/specs/memory-gateway/security-compliance/spec.md)、[events-webhooks](../../openspec/specs/memory-gateway/events-webhooks/spec.md)、[platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md) |
| V5-1 | 生成幂等与可取消任务生命周期 | [design.md](../../openspec/changes/v5-1-task-idempotency-cancel/design.md)（已归档变更 [changes/](../../openspec/changes/)） | [generation](../../openspec/specs/memory-gateway/generation/spec.md)、[video-decompose](../../openspec/specs/memory-gateway/video-decompose/spec.md)、[events-webhooks](../../openspec/specs/memory-gateway/events-webhooks/spec.md) |
| V5-2 | 生产就绪基线：PG 迁移验收与生产配置 preflight | [v5-2-production-readiness.md](v5-2-production-readiness.md)；[change](../../openspec/changes/v5-2-production-readiness/) | [platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md)、[security-compliance](../../openspec/specs/memory-gateway/security-compliance/spec.md) |
| V5-3 | 持久化任务队列与独立 Worker（durable 模式） | [v5-3-durable-task-queue.md](v5-3-durable-task-queue.md)；[change](../../openspec/changes/v5-3-durable-task-queue/) | [platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md)、[video-decompose](../../openspec/specs/memory-gateway/video-decompose/spec.md) |
| V5-4 | 可观测性与阈值告警（Prometheus 文本 / alerts） | [v5-4-observability-alerting.md](v5-4-observability-alerting.md)；[change](../../openspec/changes/v5-4-observability-alerting/) | [platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md) |
| V6-1 | 数据治理与规模化：策略阈值、归档恢复/清理、容量探针 | [v6-data-governance-capacity.md](v6-data-governance-capacity.md)；[change](../../openspec/changes/v6-data-governance-capacity/) | [quality-gate](../../openspec/specs/memory-gateway/quality-gate/spec.md)、[memory-service](../../openspec/specs/memory-gateway/memory-service/spec.md)、[platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md) |
| V6-2 | 高级能力补强与容量探针扩展 | [v6-2-advanced-capabilities.md](v6-2-advanced-capabilities.md)；[change](../../openspec/changes/v6-2-advanced-capabilities-scale/) | [quality-gate](../../openspec/specs/memory-gateway/quality-gate/spec.md)、[memory-service](../../openspec/specs/memory-gateway/memory-service/spec.md)、[platform-governance](../../openspec/specs/memory-gateway/platform-governance/spec.md) |
| V7-1 | 真实 AI 节点适配器（caption/summary/embedding） | [v7-real-ai-adapters.md](v7-real-ai-adapters.md)；[change](../../openspec/changes/v7-real-ai-node-adapters/) | [video-decompose](../../openspec/specs/memory-gateway/video-decompose/spec.md) |
| 历史审计 | 交付审计、上线检查表、已知限制 | [final-delivery-audit.md](final-delivery-audit.md) | 见 [openspec/specs](../../openspec/specs/) 与 [engineering-standards.md](../../docs/engineering-standards.md) |

- 配置变量与默认值的唯一现状清单见 [.env.example](../.env.example) 与 `app/config/settings.py`；历史设计文档中的示例若与 `.env.example` 冲突，以现行配置与规格为准。
- 跨项目文档：[aid-studio 接入说明](../../../aid-studio/doc/memory-gateway-integration.md)、[aid-studio specs](../../openspec/specs/aid-studio/)；新变更流程见 [engineering-standards.md](../../docs/engineering-standards.md) 第 7 节。
- 更完整的 V3-2/3-3/3-4 与 V4-1/4-2/4-3/4-4 落地说明保留在 [v3-design.md](v3-design.md)、[v4-design.md](v4-design.md) 的对应章节；V5-1 变更件保存于 [openspec/changes/v5-1-task-idempotency-cancel/](../../openspec/changes/v5-1-task-idempotency-cancel/)。
