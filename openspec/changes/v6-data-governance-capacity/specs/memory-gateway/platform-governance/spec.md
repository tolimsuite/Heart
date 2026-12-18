# platform-governance 规格增量（V6-1）

## ADDED Requirements

### Requirement: 归档恢复与已恢复副本清理必须受租户边界控制且可审计

memory-gateway MUST 提供 `POST /api/v1/storage/tiering/restore` 与 `POST /api/v1/storage/tiering/archive/purge`，请求 `{tenant_id?, source_table, source_id}`；source_table 仅允许五张受控表；只操作 identity.tenant_id 数据，跨租户 tenant_id 返回 403。restore 将源行置 hot、归档 status=restored 并写 `storage.tiering.restore` audit；purge 仅允许 restored，删归档副本而保留源行并写 `storage.archive.purged`；缺失 404、非法表名 400、未恢复先 purge 409。

#### Scenario: 归档后可恢复且保留源行
- GIVEN 一条 task_run 已被冷分层并存在 storage_archive
- WHEN 调用 restore API
- THEN 返回 restored=true/storage_tier=hot，storage_archive.status=restored，产生 restore audit；同一租户可继续查询源行

#### Scenario: 受控清理与拒绝
- GIVEN 归档尚未 restored
- WHEN 调用 archive/purge
- THEN 返回 409，归档仍存在；restore 后 purge 返回 200、删除归档副本且源行仍在；其他租户请求 403

### Requirement: 必须提供可重复的本地容量基线而非宣称生产压测

memory-gateway MUST 提供 `scripts/capacity_probe.py`（`--iterations/--warmup/--output`），用 TestClient 运行混合本地请求，输出请求数、错误数、吞吐、p50/p95/p99 与 per-endpoint 指标，并在结果中明确单进程/SQLite/mock/local 限制；基线 JSON 记为 docs/v6-capacity-baseline.json。不得将单进程基线当作 Qdrant/Redis/Broker/多区域容量结论。

#### Scenario: 运行本地探针得到可复核 JSON
- GIVEN 默认 local 环境
- WHEN 运行 `capacity_probe.py --iterations 10 --warmup 2 --output docs/v6-capacity-baseline.json`
- THEN 输出含 total_requests/ok_count/error_count/throughput_rps/latency_ms/per_endpoint，exit 0，且 limitations 说明仅单进程 mock 基线

