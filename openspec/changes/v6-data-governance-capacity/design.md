# 设计：V6-1 数据治理与规模化基线

## 1. 策略阈值接线

- `QualityGate` 新增可选构造参数 `policy_engine`；`quality_factory.build_quality_runtime` 与 container 传递已有 PolicyEngine。
- `QualityGate._policy_thresholds(context)` 用 `get_effective_config('quality', tenant_id)` 读取 `quality_suspect_threshold`，0..1 范围外回退 0.65；只把 suspect 阈值用于 `_decision_for`。
- **不**把 `quality_pass_threshold` 接入 pass 边界：默认配置 0.8 高于已有实际门禁 0.65，直接启用会改变默认摘要写入/测试行为，本次保持兼容；后续需单独的迁移验收。
- `MemoryService` 新增可选 `policy_engine`，`_memory_policy(tenant_id)` 读取 memory 策略；`write_evaluate` 将 `confidence_quarantine_threshold`、`pollution_quarantine_threshold` 传给 `AdmissionPolicy.assess`，并按 `ttl_days[memory_type]` 计算 `ttl_at`（保留环境默认兜底）。
- 无 tenant_id 或未激活策略时，走既有默认行为；租户策略不会泄漏到另一租户。

## 2. 存储分层恢复/清理

- `StorageTieringService.restore(...)`：源表必须在 `task_run/audit_log/event_store/artifact/generation_task` 白名单；要求 storage_archive 与源行存在；把源行 `storage_tier='hot'`，archive.status='restored'；写 `storage.tiering.restore` audit，metrics 计数。幂等（已 restored 返回 changed=false）。
- `StorageTieringService.purge_restored_archive(...)`：仅允许 archive.status='restored'；删除归档副本（`storage_archive` 行），源行保留；写 `storage.archive.purged` audit。未 restore 前返回 409。
- API：`POST /api/v1/storage/tiering/restore`、`POST /api/v1/storage/tiering/archive/purge`；请求体 `StorageArchiveActionRequest {tenant_id?, source_table, source_id}`；成功 200，缺失 404、非法 400、未恢复先 purge 409、跨租户 403。
- 未修改 `storage_archive` 表结构，因此无迁移；现有 run/status/dry-run 行为保持。

## 3. 容量探针

- `scripts/capacity_probe.py`：创建临时数据目录的 Settings，使用 TestClient 对真实 ASGI 路由发混合请求：generation、memory_write、memory_search、health、metrics；先 warmup 再计时。
- 输出的 JSON 包含 total_requests/ok_count/error_count、throughput_rps、latency p50/p95/p99/max、per_endpoint avg/p95、环境与限制说明。
- 实测 10 次迭代 + 2 次 warmup：44 请求全成功，p50=41.816ms、p95=160.903ms、p99=163.978ms、吞吐=17.85 rps；数据存于 `docs/v6-capacity-baseline.json`。该结果仅代表单进程 SQLite + mock/local 基线。
- 是否启用 Qdrant/Redis Cluster/外部 Broker 不据此直接下结论：先积累真实/多进程压测数据，超过本地基线阈值后另行评估。

## 4. 测试

- `tests/integration/test_v6_data_governance.py`：租户 quality 阈值改变 post-memory-write 判定、其他租户不受影响；memory 阈值/TTL 生效及跨租户隔离；归档 restore 到 hot、未恢复先 purge 409、purge 仅删归档源行保留、审计动作存在、跨租户恢复 403。
- 全量 pytest 与 demo 回归在变更完成后运行，准确数见验收文档。

