# dedup 能力域规格

## Purpose

定义文件、视频片段、文本与语义分层去重的判定顺序、阈值与作用域隔离，`dedup_relation` 的契约与人工复核回流，确保只记录关系不物理删除、灰区可审核、阈值可配置且可选依赖缺失时显式降级。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 5.4–5.5、6、11、16 节及 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md) 去重/向量选型。相关能力域：memory-service、video-decompose、quality-gate、events-webhooks。

## Requirements

### Requirement: 去重必须按分层顺序在隔离作用域内判定

去重 MUST 按既定顺序组合：文件/内容 SHA-256 精确匹配 → `proven-audit` 片段级指纹（默认 Mock，接口 `VideoFingerprinter`）→ 文本归一化/精确/SimHash/Jaccard 近重复 → 向量语义相似度（`VectorStore`）→ 灰区审核；作用域 MUST 覆盖 `tenant_id`/`project_id`/`canvas_id`/`memory_type` 等既有隔离维度，不得跨租户命中。文本去重默认 MUST 为轻量自研 `FallbackTextDeduper`，不依赖外部文本去重库；`proven-audit` 是接口对齐术语，不是默认依赖。

#### Scenario: 文本近重复命中并保留原记录
- GIVEN 默认 local 配置下已存在记忆文本
- WHEN 写入高度相似但不完全相同的新文本
- THEN 判定为重复或疑似重复，写入新的 `dedup_relation` 并返回 `dedup.decision`/`relation_id`
- AND 既有记忆不被删除，新内容与 `duplicate_of_memory_id` 或候选关系可追溯

#### Scenario: 不同租户/项目/类型隔离不误判
- GIVEN 租户 A 已写入某文本
- WHEN 租户 B（或不同 project/canvas/memory_type）写入相同文本
- THEN 不跨作用域命中，B 的写入按自有作用域独立评估，不返回 A 的 `duplicate_of_memory_id`

#### Scenario: 精确内容重复按文件级/文本级处理
- GIVEN 相同 `file_sha256` 或规范化后完全相同的文本已存在
- WHEN 再次写入/视频登记
- THEN 命中对应精确层并记录 `dedup_level` 与关系，不触发代价更高的语义层重复调用

### Requirement: dedup_relation 必须保持冻结字段并禁止物理删除

`dedup_relation` MUST 保留既有必需列（至少 `tenant_id`、`level`、`dedup_level`、`similarity`、`time_offset_ms`、`source_segment_range`、`target_segment_range`、`decision`、`reviewed_decision`，以及既有 `duplicate_of_memory_id` 等原始关联字段）。去重 MUST 只写关系/审核状态，不得物理删除重复对象；新增列必须可空或有默认值并向后兼容。

#### Scenario: 视频片段重复关系输出完整契约字段
- GIVEN 两段视频存在相同/近似片段
- WHEN 片段级去重命中
- THEN 写入的 `dedup_relation` 包含 `dedup_level=video_segment`、`similarity`、`time_offset_ms`、`source_segment_range`、`target_segment_range`、`decision`、`reviewed_decision` 等字段
- AND 原视频/片段/产物/记忆仍可查询，不被删除

#### Scenario: 灰区进入审核队列而不自动删除
- GIVEN 语义相似度落在 suspect 阈值区间
- WHEN 去重判定完成
- THEN `decision=suspected_duplicate`，`human_review_required` 为真/进入审核队列，发布 `dedup.suspected` 事件，不写 `duplicate_of` 终态删除

#### Scenario: 旧列与新列共存且可查
- GIVEN 新建 SQLite 库或升级既有库
- WHEN 执行 `init_schema()` / 应用迁移 004 等
- THEN `PRAGMA table_info(dedup_relation)` 仍包含既有必需列与新增可选列（`reviewed_decision` 等），既有数据可读

### Requirement: 语义去重必须复用 VectorStore 并在缺失时显式降级

语义去重 MUST 复用 `VectorStore.search` 与 Embedding 能力，按 `MEMORY_GATEWAY_SEMANTIC_DEDUP_DUPLICATE_THRESHOLD`（默认 0.92）与 `SUSPECT_THRESHOLD`（默认 0.78）区分 `duplicate`/`suspected_duplicate`/`unique`；`MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED` 默认 true。向量/Embedding 不可用或语义层异常 MUST 回退到较低层结果并显式 degraded，不得伪造语义命中。

#### Scenario: 语义层给出三档判定
- GIVEN 语义去重开启、向量索引可用，阈值使用默认 0.92/0.78
- WHEN 新片段摘要向量与前序片段比较
- THEN 高于 duplicate 阈值记为 `duplicate`，介于两阈值间记为 `suspected_duplicate`，低于 suspect 阈值记为 `unique`
- AND 结果写入片段 metadata/`dedup_relation`，并出现在 `semantic_duplicates_detail` 等既有可选字段

#### Scenario: 向量能力缺失时回退且不伪造
- GIVEN 语义去重开启但向量搜索/Embedding 依赖异常或索引不可用
- WHEN 执行去重
- THEN 不抛出主流程失败，回退到精确/文本/指纹层结论，记录 `degraded` 原因到既有 backend 状态或审计
- AND 不产生伪造的 `semantic_segment` 重复关系

#### Scenario: 关闭语义开关保持既有行为
- GIVEN `MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED=false`
- WHEN 写入或拆解
- THEN 不执行语义层，仅保留低层判定，既有响应字段与同步流程不受影响

### Requirement: 人工去重复核必须回写审核结论并可追溯

`POST /api/v1/dedup/review` MUST 接受 `relation_id` 与 `decision ∈ {keep, duplicate}`（可选 `note`）；成功 MUST 更新 `dedup_relation.reviewed_decision` 等既有审核字段并记录审计/事件，原 `decision` 不被删除。复核 MUST 受租户隔离与 RBAC `memory:review` 约束；非法决策或不存在/跨租户关系 MUST 被拒绝。

#### Scenario: 人工确认保留或判重
- GIVEN 本租户存在待复核的 `dedup_relation`（`relation_id`）
- WHEN 具备权限的调用方以 `decision=keep` 或 `duplicate` 调用 `POST /api/v1/dedup/review`
- THEN 返回 200 与既有字段（`relation_id`、`dedup_level`、`similarity`、`decision`、`reviewed_decision` 等），写入复核审计与 `dedup.reviewed`/`quality.reviewed` 事件
- AND 复核后主记忆召回/推荐按审核结论生效，但原始记录不被物理删除

#### Scenario: 非法决策、未知关系或跨租户被拒绝
- GIVEN `decision` 不属于 keep/duplicate，或 `relation_id` 不存在/属于其他租户，或调用方无 `memory:review` 权限
- WHEN 调用复核端点
- THEN 分别返回 422、404 或 403，且不修改任何 `dedup_relation`

### Requirement: 阈值与语义 Judge 配置必须可治理且显式回退

去重阈值 MUST 可由版本化策略 `configs/policies/dedup.json` 及 `tenant dedup` 策略覆盖（`PolicyEngine`），策略缺失/损坏 MUST 回退内置默认并显式 degraded；`SemanticJudge` 为可选适配器（默认 mock），缺依赖/密钥 MUST 回退规则/Mock 并记录 degraded，不得伪造语义裁决。

#### Scenario: 策略覆盖阈值后生效
- GIVEN 管理员激活了本租户 dedup 策略并设置合法阈值
- WHEN `VideoPipeline` 执行语义去重
- THEN 优先使用该租户策略阈值而非内置默认，审计/策略版本可追溯，既有响应必需字段不变

#### Scenario: 策略文件缺失或损坏时回退
- GIVEN `configs/policies/dedup.json` 缺失、格式损坏或未通过校验
- WHEN 启动/执行去重
- THEN 使用内置默认阈值继续运行，在 `/health.backends.policies` 或相关状态记录 `degraded=true` 与原因，不阻塞 local/mock 生成/拆解

#### Scenario: 外部 SemanticJudge 不可用回退本地
- GIVEN 配置了外部语义 Judge 但密钥/依赖缺失或调用失败
- WHEN 进入语义判定
- THEN 回退 mock/规则判定并写降级审计，不将其结果标记为来自外部 Judge 的成功结果
