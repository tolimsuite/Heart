# V6-1 数据治理与规模化基线验收记录（第七、第八项首阶段）

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。变更件：v6-data-governance-capacity。
> 范围：第七项（数据治理）和第八项（规模化与高可用）中不依赖真实模型 Key、可在本地复现的首阶段。第六项真实 AI 能力接入需要真实 API Key，本轮未执行。

## 1. 本轮完成

### 1.1 策略阈值接线

- QualityGate 已通过 container -> quality_factory 注入 PolicyEngine；`quality_suspect_threshold` 按租户生效，范围外安全回退 0.65。
- MemoryService 读取租户 memory 策略的 `confidence_quarantine_threshold`、`pollution_quarantine_threshold`、`ttl_days`；AdmissionPolicy 支持显式阈值参数，默认值保持 0.55/0.65。
- 未激活租户策略时，默认行为与旧测试一致；其他租户不受影响。
- 保留决定：`quality_pass_threshold` 本轮未用于收紧 pass 边界。现有配置值 0.8 高于门禁历史行为 0.65，直接启用会改变默认摘要写入；后续如需启用应单独评估/迁移。

### 1.2 归档恢复与清理

- 新增 `StorageTieringService.restore`：把符合白名单的已归档源行 `storage_tier` 恢复为 `hot`，archive.status 置 `restored`，幂等并写 `storage.tiering.restore` audit。
- 新增 `StorageTieringService.purge_restored_archive`：仅允许删除 restored 归档副本，保留源行，写 `storage.archive.purged` audit。
- 新增租户隔离 API：`POST /api/v1/storage/tiering/restore` 与 `POST /api/v1/storage/tiering/archive/purge`，请求体 `{tenant_id?, source_table, source_id}`；缺失/非法/未恢复/跨租户分别 404/400/409/403。
- 无新迁移；复用既有 storage_archive 与 storage_tier。

### 1.3 本地容量探针

`scripts/capacity_probe.py --iterations 10 --warmup 2 --output docs/v6-capacity-baseline.json`：

| 指标 | 结果 |
|---|---|
| 总请求 | 44 |
| 成功/错误 | 44 / 0 |
| 吞吐 | 17.85 rps |
| p50 / p95 / p99 | 41.816 / 160.903 / 163.978 ms |
| generation avg | 153.779 ms |
| memory_write avg | 43.395 ms |
| memory_search avg | 39.407 ms |

原始 JSON 见 [v6-capacity-baseline.json](v6-capacity-baseline.json)。环境：单进程 TestClient、SQLite、synchronous、mock/local provider、warmup 2；不代表多进程、PostgreSQL、真实模型、Qdrant/Redis Cluster/外部 Broker 或跨区域容量。

## 2. 验证

- 新增 `tests/integration/test_v6_data_governance.py`：策略阈值/TTL 接线、租户隔离、restore/purge/审计/错误码，3 passed。
- 默认 local 全量 pytest：**290 passed, 3 skipped**（exit 0）；设置 PG 测试 DSN 后：**293 passed**（exit 0）；scripts/demo_flows.py：**exit 0**。契约测试含在全量中，已通过。
- `scripts/capacity_probe.py` 10 次迭代 exit 0，44/44 请求成功。

## 3. 未完成边界（下一批）

- 第六项真实 AI 能力接入：需要用户提供真实模型/API Key 与目标供应商；当前不伪造真实调用验收。
- 第七项剩余：多模态记忆、真实视频指纹（PyAV/PDQ 等）真实数据验收、外部图谱 Graphiti/Neo4j 生产适配；本轮未改。策略引擎仍有 `quality_pass_threshold`、安全/配额等阈值未全面接入运行时。
- 第八项剩余：多进程/PostgreSQL/可选后端压测、容量阈值与后端选型结论、多区域/容灾；本轮仅建立单进程可复现基线。
- aid-studio 仍为规划占位、暂缓（不是剔除），未接线。
