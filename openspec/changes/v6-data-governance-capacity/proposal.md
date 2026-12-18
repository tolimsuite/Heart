# 变更提案：V6-1 数据治理与规模化基线（第七、第八项首阶段）

> 状态：已完成。日期：2026-12-18。文件：`openspec/changes/v6-data-governance-capacity/`。

## 摘要

用户要求先推进后续路线第七项（数据治理与高级能力）和第八项（规模化与高可用），第六项真实 AI 能力接入需要真实模型 Key，本轮不做。本变更只覆盖不依赖外部模型 Key、可本地验证的首阶段：

1. 将租户质量/记忆策略阈值接入运行时：QualityGate 的 `quality_suspect_threshold`；MemoryService 的 `confidence_quarantine_threshold`、`pollution_quarantine_threshold`、`ttl_days`。
2. 让既有冷热分层具备可执行的恢复/清理流程：恢复归档行到 hot、清理已恢复的归档副本，并通过租户隔离 API 和 audit 留痕。
3. 新增可重复运行的本地容量探针 `scripts/capacity_probe.py`，输出 p50/p95/p99 与吞吐，并记录 JSON 基线。

## 边界（未在本次声称完成）

- 第六项真实 AI 能力接入（真实模型调用/CLI 等）仍需用户提供真实 Key 和网络/供应商配置，未执行。
- 第七项中依赖真实模型/外部依赖的多模态记忆、真实视频指纹、Graphiti/Neo4j 生产适配不在本次；不伪造“真实”验收。
- 第八项的容量数字是单进程 SQLite + mock/local 基线，不是多进程、PG、真实模型或 Qdrant/Redis/Broker 的压测结论；尚无多区域/容灾。
- aid-studio 仍为规划占位、暂缓（不是剔除），未接线。

## 变更文件

- `app/application/quality/gate.py`、`app/quality_factory.py`、`app/container.py`：注入 PolicyEngine 并读取 quality 策略阈值。
- `app/application/memory/service.py`、`app/domain/policies/admission.py`、`app/container.py`：读取 memory 策略阈值的 TTL/准入阈值。
- `app/application/storage/tiering.py`、`app/api/v1/storage.py`、`app/application/contracts.py`：`restore`、`purge_restored_archive` 以及两条 API。
- `scripts/capacity_probe.py`、`docs/v6-capacity-baseline.json`：本地容量探针与可复现基线。
- 测试：`tests/integration/test_v6_data_governance.py`。

## 兼容性与回滚

- 不新增迁移，不改既有 `/api/v1/*` 路径字段以及 `/metrics` V5-4 契约。
- 未激活租户策略覆盖时，quality gate 与 memory admission 保持默认行为；`quality_pass_threshold` 不用于收紧 pass 边界，避免升级后默认把现有正常摘要降级。
- 新增存储 API 仅在显式调用时影响 `storage_tier` / `storage_archive`；只允许源表白名单、租户边界校验，全部写 audit。回滚可删除两条路由与存储 service 新方法、恢复旧默认。

