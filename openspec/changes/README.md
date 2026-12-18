# OpenSpec Changes

本目录保存 memory-gateway × aid-studio 的变更件（proposal / design / tasks / specs 增量）。

- 已完成变更：`v5-1-task-idempotency-cancel/`（生成幂等提交与可取消任务生命周期；本项目由 `memory-gateway/openspec` 迁至根级 `openspec/changes/`，内容行为未改，只修复相对链接）。该变更对应的能力已合并进 `openspec/specs/memory-gateway/` 的 generation、video-decompose、events-webhooks、security-compliance 与 platform-governance。
- 已完成变更：`v5-2-production-readiness/`（V5-2 生产就绪基线：PG 迁移执行器与真实 PG/pgvector 验收、生产配置 preflight 与启动 fail-closed；aid-studio 原第 3 项按用户要求暂缓，不是剔除）。行为增量已合并进 `openspec/specs/memory-gateway/platform-governance/spec.md` 与 `security-compliance/spec.md`，验收结果见 `memory-gateway/docs/v5-2-production-readiness.md`。
- 已完成变更：`v5-3-durable-task-queue/`（V5-3 持久化任务队列与独立 Worker：`task_queue_job`、数据库租约领取、心跳/过期 reclaim、重试与取消竞态；`task_engine=durable` 显式启用，旧 synchronous/queue 保持）。行为增量已合并进 `platform-governance` 与 `video-decompose` 主规格，验收结果见 `memory-gateway/docs/v5-3-durable-task-queue.md`。
- 已完成变更：`v5-4-observability-alerting/`（V5-4 可观测性与阈值告警：`GET /metrics?format=prometheus|prom` 文本导出、`GET /alerts` 阈值快照；degraded/DLQ/失败率/延迟/durable 队列/配额/成本告警）。行为增量已合并进 `platform-governance` 主规格，验收结果见 `memory-gateway/docs/v5-4-observability-alerting.md`。
- 新变更流程与文件要求见 [docs/engineering-standards.md](../../docs/engineering-standards.md) 第 7 节与 [openspec/config.yaml](../config.yaml)。
- 接受的变更按 `openspec/changes/archive/<yyyy-mm-dd>-<change-id>/` 归档；未完成/回滚的变更保留在本目录并标注状态。
- 已完成变更：`v6-data-governance-capacity/`（V6-1 第七/第八项首阶段：租户质量/记忆策略阈值接线、归档恢复/已恢复归档清理 API、单进程容量探针与基线；第六项真实 AI Key 未提供且未执行）。
- 已完成变更：`v6-2-advanced-capabilities-scale/`（V6-2 高级能力补强：激活态 quality pass 阈值、modality 过滤、KG neighbors、真实 PDQ 视频指纹、PG/并发探针）。
- 已完成变更：`v7-real-ai-node-adapters/`（V7-1 真实 AI 节点适配器：Doubao vision caption / LLM summary / embedding，OpenAI-compatible HTTP + mock契约 + 缺配置显式降级）。
