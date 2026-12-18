# memory-panel 能力域规格

## Purpose

定义 aid-studio 本地画布工作台中「记忆面板」这一规划能力的职责、展示点与接入契约：只读展示/管理 memory-gateway 通过 `/api/v1/*` 提供的记忆、候选与反馈；不得直接访问数据库或绕过网关，不恢复登录/租户/配额/充值。**当前 aid-studio 尚未实现 memory-panel（无对应前后端代码）；以下为后续独立 OpenSpec change 的目标规范，未落地前不得声称可用。**

所属项目：aid-studio。相关模块：canvas 工作台展示层（未来新增面板组件，落位需在对应 change 的 design 中评审）；服务端 API 适配器（仅代理网关 `/api/v1/*`）。说明文档：[doc/memory-gateway-integration.md](../../../../../aid-studio/doc/memory-gateway-integration.md)。相关能力域：canvas、generation-node、video-node。

## Requirements

### Requirement: memory-panel 必须经网关记忆 API 读写且当前状态明确为未实现

（接入契约）memory-panel MUST 仅通过 memory-gateway 的既有 `/api/v1/*` 端点工作：`POST /api/v1/memory/search` 读取召回、`POST /api/v1/memory/write` 展示写入评估、`POST /api/v1/memory/feedback` 反馈、`GET /api/v1/memory/candidates` 与 `POST /api/v1/memory/candidates/{candidate_id}/promote` 处理候选、`POST /api/v1/memory/revoke` 撤销、`GET /api/v1/memory/{memory_id}` / `lineage` 查看详情与血缘、`GET /api/v1/memory/metrics/summary` 查看指标；MUST NOT 直接连接或读取 memory-gateway 数据库，不得复制网关的召回/评分/去重规则。当前仓库 MUST 将 memory-panel 标为未实现，不得以空壳 UI 冒充已接入。

#### Scenario: 未来面板用搜索 API 展示召回记忆
- GIVEN 后续 change 已实现 memory-panel 服务端适配与展示组件、网关运行正常
- WHEN 用户在画布工作台打开记忆面板并提交检索（如关键词/项目过滤）
- THEN 服务端调用 `POST /api/v1/memory/search`，面板展示返回的 `items`/`memory_refs`（含 memory_id、摘要、类型、分数等可用字段）
- AND 面板不展示其他租户数据；不保存或渲染网关密钥

#### Scenario: 当前未实现状态不伪造记忆能力
- GIVEN 当前 aid-studio 仓库（无 memory-panel 实现）
- WHEN 用户或文档查看画布功能
- THEN 不展示可点击的“记忆面板已接入”入口；接入说明中明确其为规划展示点，禁止把模拟静态数据标为真实网关记忆

### Requirement: memory-panel 必须展示写入决策、候选隔离与反馈闭环

（接入契约）当用户从面板写入/反馈记忆时，面板 MUST 只调用既有网关接口并如实展示返回的 `evaluation.decision`（`accept`/`quarantine`/`reject`）、`written`、`dedup` 关系/候选 id；`quarantine` 候选 MUST 通过 `GET /api/v1/memory/candidates` 查看并经 `promote` 晋升，`reject`/未写入 MUST 不以已保存样式展示；`feedback` MUST 只发送既有的 `adopted`/`corrected`/`rejected` 枚举。

#### Scenario: 写入评估结果如实展示
- GIVEN 用户在面板写入一条项目设定文本
- WHEN 服务端调用 `POST /api/v1/memory/write`
- THEN 面板按响应展示 `evaluation.decision`、`written`、`memory.id`（若有）与 `dedup.decision`/`relation_id`（若有）
- AND 对 `reject` 或 `quarantine` 的结果明确提示未进入主召回或进入候选区，不显示为写入成功主记忆

#### Scenario: 候选晋升与反馈可操作
- GIVEN 面板已列出隔离候选且有合法 `candidate_id`
- WHEN 用户确认晋升或对某记忆提交反馈
- THEN 服务端调用既有 `promote`/`feedback` 端点并仅在 2xx 后更新展示状态；失败时保持原状态并显示错误
- AND 反馈枚举非法或对象不存在时按网关 422/404 展示可读错误，不伪造成功

#### Scenario: 撤销与访问控制
- GIVEN 面板展示一条可撤销记忆或用户无权限查看
- WHEN 调用 `POST /api/v1/memory/revoke` 或访问受限数据
- THEN 撤销只经网关既有接口并更新状态；无权限/跨租户时展示 403/404 错误，不泄露记忆内容

### Requirement: memory-panel 必须显式处理空态、降级与拒绝

（接入契约）面板 MUST 区分：无结果（200 空列表）、未接线（功能不可用）、网关不可达/超时、401/403/429/5xx、以及降级标记（如响应/`/health` 中 degraded）。任何失败 MUST 显示明确错误/不可用提示而非伪造记忆或静默用本地假数据替代；面板读取 `/health` 或 `/metrics` 仅用于状态展示，不将其当作数据源。

#### Scenario: 空结果不是错误也不伪造
- GIVEN 网关正常但检索无命中
- WHEN `POST /api/v1/memory/search` 返回 200 且 `items=[]`
- THEN 面板展示空态提示，不展示示例假记忆，不报错为网关故障

#### Scenario: 网关不可用或未接线时显式提示
- GIVEN 网关不可达、返回 5xx，或面板适配尚未实现
- WHEN 打开/操作面板
- THEN 面板显示明确的不可用/未接入/错误状态，不显示成功记忆结果；画布其他本地功能不受影响

#### Scenario: 拒绝响应与降级状态可区分
- GIVEN 网关返回 401/403/429/422 或 `/health` 显示 `degraded=true`
- WHEN 面板收到响应
- THEN 分别展示认证/权限/限流/校验错误或降级原因（脱敏），不把 degraded 结果标为正常，不绕过网关直接读库或上游

### Requirement: memory-panel 边界不得恢复企业功能或绕过访问约束

（接入契约）memory-panel MUST 由 aid-studio 服务端适配器/同源代理访问网关 `/api/v1/*`、`/health`、`/metrics`；MUST NOT 在浏览器保存网关 API Key、直连任何数据库或上游供应商；MUST NOT 引入登录、租户切换、配额/充值/付费入口，也不得把 memory-gateway 的租户/权限概念恢复为 aid-studio C 端功能。面板的实现 MUST 由独立 OpenSpec change 设计并走完 review/apply/verify 后才可认为生效。

#### Scenario: 面板接入审查守住边界
- GIVEN 后续 memory-panel 变更提交评审
- WHEN 检查其网络调用、凭据与 UI 入口
- THEN 只经服务端/同源代理调用网关允许的三类路径，无浏览器密钥、无 DB 直连、无企业功能恢复
- AND 现有画布/生成/视频节点行为不退化，`openspec/specs/aid-studio/canvas/spec.md` 的边界仍满足
