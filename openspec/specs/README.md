# OpenSpec 主规格索引

> 本目录是行为真相源。OpenSpec 配置与规则见 [../config.yaml](../config.yaml)；工程工作流与文档分层见 [../../docs/engineering-standards.md](../../docs/engineering-standards.md)。
>
> **当前实现状态**：aid-studio 与 memory-gateway 尚未接线，下文 aid-studio 的 4 个能力域是规划/接入契约的**占位**，不能视为已有具体实现；原第 3 项最小接入已暂缓（不是剔除）。V5-2 生产基线与 V5-3 durable 任务队列已落地（详见 `memory-gateway/docs/v5-2-production-readiness.md`、`v5-3-durable-task-queue.md`）。

## memory-gateway（10 个能力域）

| 能力域 spec | 覆盖范围 |
|---|---|
| [generation](memory-gateway/generation/spec.md) | 生成主入口、增强/Harness 强制、冻结响应、质量门禁、幂等、自动重试、租户与降级 |
| [prompt-harness](memory-gateway/prompt-harness/spec.md) | Prompt 解析/增强、产品 Harness 渲染与校验、版本化/灰度/回滚、记录与降级 |
| [video-decompose](memory-gateway/video-decompose/spec.md) | 视频登记与指纹、拆解同步/队列、递归/版本树/差异、取消竞态、隔离与失败 |
| [memory-service](memory-gateway/memory-service/spec.md) | 召回/注入、写入评估与准入、候选/撤销/反馈、生命周期、时序/混合召回、后端回退 |
| [dedup](memory-gateway/dedup/spec.md) | 分层去重与 proven-audit、文本/语义去重、`dedup_relation` 冻结、人工复核、策略/降级 |
| [quality-gate](memory-gateway/quality-gate/spec.md) | `QualityGate.evaluate` 必需字段、FastGate/DeepJudge、失败模式、复核、校准/影子、外部依赖降级 |
| [routing-provider](memory-gateway/routing-provider/spec.md) | 模型注册、路由策略/能力过滤、熔断、配额/账单、Provider 适配器与回调、边界 |
| [events-webhooks](memory-gateway/events-webhooks/spec.md) | 事件信封/存储/脱敏、事件类型、DLQ/replay、Webhook 签名投递、画布同步、broker 降级 |
| [security-compliance](memory-gateway/security-compliance/spec.md) | 身份/租户、RBAC、API Key、限流/KMS、注入/投毒守卫、合规、SSRF/病毒/流式、生产基线 |
| [platform-governance](memory-gateway/platform-governance/spec.md) | 配置默认值、迁移 001–012、durable 队列、health/metrics/audit、策略引擎、冷热分层、KG 占位、发布门禁 |

## aid-studio（4 个能力域）

| 能力域 spec | 覆盖范围 |
|---|---|
| [canvas](aid-studio/canvas/spec.md) | 本地画布工作台、单机操作者、企业功能不恢复、网关访问边界与展示点 |
| [generation-node](aid-studio/generation-node/spec.md) | 生成节点展示与状态、未来经网关生成的幂等/错误/降级/安全契约 |
| [video-node](aid-studio/video-node/spec.md) | 视频节点展示、未来登记→拆解→查询/取消的既有 API 契约、状态与边界 |
| [memory-panel](aid-studio/memory-panel/spec.md) | 规划中的记忆面板：经网关只读/写入/候选/反馈/撤销、空态/降级/拒绝、边界（当前未实现） |

## 规格使用说明

- 所有主规格采用 OpenSpec 结构：`## Purpose` → `## Requirements` → `### Requirement:` → `#### Scenario:`（GIVEN/WHEN/THEN），每个 Requirement 至少一个 Scenario，覆盖正常、降级与拒绝路径。
- 标注「接入契约」的 aid-studio 条目属于后续接入变更的约束；在独立 OpenSpec change 落地前，aid-studio 现有行为保持未接线状态（见 [aid-studio 接入说明](../../../aid-studio/doc/memory-gateway-integration.md)）。
- 历史变更增量：V5-1 见 [../changes/v5-1-task-idempotency-cancel/](../changes/v5-1-task-idempotency-cancel/)；V5-2 见 [../changes/v5-2-production-readiness/](../changes/v5-2-production-readiness/)；V5-3 见 [../changes/v5-3-durable-task-queue/](../changes/v5-3-durable-task-queue/)；V5-4 见 [../changes/v5-4-observability-alerting/](../changes/v5-4-observability-alerting/)。对应行为已并入本目录的 generation / video-decompose / events-webhooks / security-compliance / platform-governance 规格。 V6-1 见 [../changes/v6-data-governance-capacity/](../changes/v6-data-governance-capacity/)。 V6-2 见 [../changes/v6-2-advanced-capabilities-scale/](../changes/v6-2-advanced-capabilities-scale/)。 V7-1 见 [../changes/v7-real-ai-node-adapters/](../changes/v7-real-ai-node-adapters/)。
- 规格变更遵循 [../config.yaml](../config.yaml) 的 rules；契约字段以 [memory-gateway/docs/v1-contracts.md](../../memory-gateway/docs/v1-contracts.md) 为准。
