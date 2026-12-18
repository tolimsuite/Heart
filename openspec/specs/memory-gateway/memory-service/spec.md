# memory-service 能力域规格

## Purpose

定义记忆的召回、注入、写入评估与准入、候选隔离、更新/遗忘、血缘、反馈、时序与混合召回、指标与多后端回退行为，使记忆服务是主动参与编排的记忆增强组件，而不是被动存储或用户输入的盲目落库。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 3–5 节及 V3–V4 可选增量，[docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md) 记忆防污染章节。相关能力域：generation、video-decompose、dedup、security-compliance、routing-provider。

## Requirements

### Requirement: 记忆召回与注入必须按租户/作用域过滤并参与生成提示增强

`POST /api/v1/memory/search` MUST 接受 `MemorySearchRequest` 并返回 `query`、`count`、`memory_refs`、`items` 等既有字段；检索 MUST 按 `tenant_id` 过滤，且支持 `project_id`、`canvas_id`、`scope`、`memory_types`、`top_k` 与可选 `valid_time`/`transaction_time`/`time_range`、实体过滤。生成编排 MUST 把召回结果注入 Prompt 并返回 `memory_refs`、`enhanced_prompt.memory_refs`。

#### Scenario: 默认混合召回返回相关记忆
- GIVEN 默认 local 配置、默认租户下已写入 `project_demo` 的雨夜上海记忆
- WHEN 调用 `POST /api/v1/memory/search`（`query` 相关、`top_k` 默认 5）
- THEN 返回 200，`items` 非空、`memory_refs` 与 `items` 对应，命中结果属于当前租户且带 `memory_id`/`memory_type`/`score` 等字段
- AND 生成同主题 Prompt 时响应 `memory_refs` 包含召回记忆，`enhanced_prompt.memory_refs` 同步注入

#### Scenario: 无命中或无关查询返回空结果而非报错
- GIVEN 无匹配记忆或 `top_k` 在合法范围
- WHEN 查询记忆
- THEN 返回 200、`count` 与 `items` 为空数组，不伪造命中

#### Scenario: 跨租户检索与越界参数被拒绝
- GIVEN 另一个租户写入过记忆
- WHEN 当前租户检索，或提交空 `query` / 超过上限的 `top_k`
- THEN 不返回其他租户记忆；非法参数返回 422 校验错误，不泄露其他租户计数

### Requirement: 写入必须先经输入分类、write_evaluate、去重与准入

`POST /api/v1/memory/write` MUST 返回既有顶层字段 `written`、`memory`、`evaluation`、`filter`、`clean`、`dedup`、`candidate`；`write_evaluate` MUST 输出既有必需字段 `worth_remembering`、`memory_type`、`scope`、`importance`、`confidence`、`ttl_at`、`source_type`、`pollution_risk`、`decision`（`accept`/`quarantine`/`reject`）。`chitchat`/`test`/`invalid` 与 `system`/`harness`/`enhanced_prompt` MUST 被拒绝写入长期记忆；低置信度/灰区 MUST 进入 `memory_candidate`/quarantine，不参与主召回。

#### Scenario: 正常长期记忆经评估后写入
- GIVEN 默认 local 配置与包含明确项目设定的事实文本
- WHEN 调用 `POST /api/v1/memory/write`（带 `project_id`/`canvas_id`/`source_type`）
- THEN 返回 200，`evaluation` 含全部必需字段且 `decision=accept`，`written=true`，`memory` 含 `id`/`tenant_id`/`memory_type`/`scope`/`content`/`status`
- AND 写一条 `memory_write_event` 并可按 `GET /api/v1/memory/{memory_id}` 查询

#### Scenario: 闲聊/注入类输入被拒绝或隔离
- GIVEN 内容为“你好”等闲聊，或 `source_type=system_prompt`、低置信度（如 `metadata.confidence=0.2`）
- WHEN 调用写入端点
- THEN 闲聊/系统 Prompt 返回 `decision=reject`、`written=false` 且不进入长期记忆；低置信度返回 `decision=quarantine`、`written=false` 或进入候选，`candidate.id` 可在隔离区查询
- AND 隔离候选不参与 `POST /api/v1/memory/search` 主召回

#### Scenario: 重复写入不物理删除并形成去重关系
- GIVEN 已有相同内容记忆
- WHEN 再次写入相同内容
- THEN `dedup.decision` 为 `duplicate` 或 `suspected_duplicate`，`dedup.relation_id` 可查询，既有记忆与 `dedup_relation` 不被物理删除，返回结果带 `duplicate_of_memory_id` 关联

### Requirement: 候选隔离、晋升、撤销与反馈必须可用且受租户约束

网关 MUST 提供 `GET /api/v1/memory/candidates`、`POST /api/v1/memory/candidates/{candidate_id}/promote`、`POST /api/v1/memory/revoke` 与 `POST /api/v1/memory/feedback`。候选晋升 MUST 经人工/规则门槛后生成主记忆；`revoke` MUST 按 `task_id`/`batch_id` 撤销写入；`feedback` MUST 接受 `adopted`/`corrected`/`rejected` 并回流重要性/置信度；跨租户 MUST 返回 404。

#### Scenario: 低置信度候选经确认后晋升
- GIVEN 隔离候选由低置信度写入产生且属于当前租户
- WHEN 查询候选列表并调用晋升端点
- THEN 候选状态更新、生成主 `memory_item`，原候选保留可审计；之后可被召回

#### Scenario: 撤销与反馈回流
- GIVEN 某任务/批次写入的记忆存在
- WHEN 调用 `POST /api/v1/memory/revoke` 指定 `task_id` 或 `batch_id`，并对某记忆提交 `feedback`
- THEN 对应记忆按既有规则被撤销/标状态且不再参与默认召回；反馈被记录，`adopted/corrected/rejected` 对重要性与置信度产生既定影响

#### Scenario: 非法反馈或跨租户候选操作被拒绝
- GIVEN `feedback` 不在允许枚举，或候选属于另一租户/不存在
- WHEN 调用相应端点
- THEN 反馈返回 422、跨租户/不存在返回 404，不修改任何记忆

### Requirement: 记忆更新、软遗忘、血缘与历史必须可追溯

`PATCH /api/v1/memory/{memory_id}` MUST 内容版本化并保留父子/历史关系；`DELETE /api/v1/memory/{memory_id}` MUST 做软遗忘（不物理删除既有记录）；`GET /api/v1/memory/{memory_id}/lineage` MUST 返回血缘边（任务/片段/产物/记忆来源关系）；`GET /api/v1/memory/metrics/summary` MUST 返回拒绝率、晋升率、冲突率、删除率等既有指标。时间字段 `valid_time`/`transaction_time`/`superseded_by` MUST 保持可空向后兼容。

#### Scenario: 更新产生新版本并保留旧版本
- GIVEN 已存在记忆 `memory_id`
- WHEN 调用 `PATCH /api/v1/memory/{memory_id}` 提交新内容
- THEN 返回更新后的记忆并记录版本/血缘，旧版本可按既有历史/血缘查询，更新后内容可被检索

#### Scenario: 软遗忘后默认检索不可见且记录保留
- GIVEN 记忆存在
- WHEN 调用 `DELETE /api/v1/memory/{memory_id}`
- THEN 记忆状态变为遗忘/失效并从默认召回排除，数据库记录与血缘仍可审计，不物理删除

#### Scenario: 查询血缘与不存在记忆
- GIVEN 正常的记忆 ID 或不存在/其他租户的 ID
- WHEN 查询记忆、血缘或更新/删除
- THEN 正常 ID 返回既有响应字段；不存在/跨租户返回 404，不泄露存在性

### Requirement: 时序、混合召回、重排与衰减必须可选且默认安全

V3-1 起的时序/混合召回/重排/反馈衰减 MUST 在默认 local 路径中可用本地 Mock/规则实现；外部 Graphiti、Reranker API、Qdrant 等 MUST 懒加载、可选，缺配置/依赖/调用失败 MUST 回退本地/既有向量层并显式 `degraded`（`/health.backends` 与审计）。`MEMORY_GATEWAY_VECTOR_BACKEND` 默认 `sqlite`，`pgvector`/`qdrant` 仅显式配置时启用。

#### Scenario: 默认局部时序/混合召回在无外部依赖下工作
- GIVEN 默认 local 配置（timeline=mock、reranker=mock、vector=sqlite、hybrid=true）
- WHEN 写入/检索带时间字段的记忆或运行既有 V3 测试/demo
- THEN 时序过滤与混合召回按本地规则生效；`GET /health` 的 `backends` 无外部依赖导致的伪 degraded

#### Scenario: 可选图/重排/向量后端不可用时的显式回退
- GIVEN 配置了 Graphiti 端点、Reranker API 或 `qdrant`/`pgvector` 但依赖/凭据不可用
- WHEN 执行召回、写入或启动
- THEN 回退本地时序/重排/`sqlite` 路径，在 `/health.backends` 与审计标记 `degraded=true` 及脱敏 reason，不抛出到主流程、不伪造外部成功

#### Scenario: 衰减与负面记忆不因单次拒绝永久生效
- GIVEN 开启记忆衰减（默认关闭）与低置信度/单次 rejected 反馈
- WHEN 评估记忆状态
- THEN 仅按配置 TTL/衰减规则降低可召回性；单次拒绝不永久屏蔽，需满足次数/置信度门槛，且支持撤销/过期

### Requirement: 记忆后端与存储必须默认本地、可选外部且租户隔离

默认 `MEMORY_GATEWAY_MEMORY_BACKEND=local` 使用 `LocalMemoryBackend` + SQLite + 本地对象存储；`mem0` 为可选后端且其不可用 MUST 回退本地并显式 degraded。所有记忆记录与索引 MUST 带 `tenant_id` 隔离，不允许跨租户召回、更新、删除或统计泄露；任何 web 工作台 MUST NOT 直接访问该存储。

#### Scenario: 默认 LocalMemoryBackend 一键可运行
- GIVEN 空的数据目录和默认配置
- WHEN 调用 memory write/search 与 demo
- THEN 仅使用 SQLite 与本地向量索引完成，响应字段与既有契约一致，无需真实 Mem0/Redis/Qdrant

#### Scenario: Mem0 配置缺失或调用失败回退
- GIVEN `MEMORY_GATEWAY_MEMORY_BACKEND=mem0` 但未配置客户端/凭据或调用异常
- WHEN 初始化或执行记忆操作
- THEN 回退 `LocalMemoryBackend`，`/health.backends` 的 memory backend `degraded=true` 且有脱敏 reason，操作结果来自本地真实存储而非伪造

#### Scenario: 记忆数据与其他租户隔离
- GIVEN 租户 A 与 B 各有相同内容记忆
- WHEN 租户 B 以自身身份 search、读取/更新/删除 A 的记忆 ID 或查询指标
- THEN B 只命中自己的记忆，A 的 ID 返回 404/不可见，B 的指标不包含 A 的数据

### Requirement: 租户 memory 策略阈值与 TTL 必须进入写入评估

MemoryService.write_evaluate MUST 读取租户 `memory` 生效策略：`confidence_quarantine_threshold`、`pollution_quarantine_threshold` 传给 AdmissionPolicy；`ttl_days[memory_type]` 用于 `ttl_at` 计算。缺失、非法值或未激活策略回退既有默认（0.55/0.65/TTL 表）；租户覆盖不得污染其他租户。

#### Scenario: 降低 confidence 隔离阈值后候选可通过
- GIVEN 默认 memory 策略下 confidence=0.4 的候选被 quarantine
- WHEN 租户激活 `confidence_quarantine_threshold=0.3` 且 `ttl_days.working_memory=321`
- THEN 同一输入被 accept 且 ttl_at 约 321 天后；其他租户仍为 quarantine

#### Scenario: 默认兜底
- GIVEN 策略引擎不可用或无该字段
- WHEN write_evaluate
- THEN 使用默认 0.55/0.65 与 `_TTL_DAYS`，不使写入评估中断

### Requirement: 多模态记忆检索必须支持按 modality 过滤且响应暴露安全 metadata

`POST /api/v1/memory/search` MUST 接受可选 `modality`，对 `metadata.modality` 做不区分大小写精确过滤后返回最多 top_k；MemoryRef MUST 包含其 metadata（只读展示）；未传 modality 时行为不变。

#### Scenario: 按模态筛选
- GIVEN 同一项目存在 modality=image 和 modality=text 的记忆
- WHEN 搜索请求带 `modality=image`
- THEN 只返回 image 记录；`modality=audio` 返回 0 条；无 modality 时结果不变

