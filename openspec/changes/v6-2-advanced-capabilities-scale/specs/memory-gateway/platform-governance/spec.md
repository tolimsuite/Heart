# platform-governance 规格增量（V6-2）

## ADDED Requirements

### Requirement: 知识图谱必须提供租户隔离的有界邻域查询

memory-gateway MUST 提供 `GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors`（`depth` 1–3，`limit` 1–500）；从 id（可回退 name）定位根，返回根及邻域实体和相邻关系，BFS 所有查询限定 tenant_id；其他租户访问 MUST 返回 404；禁用时返回 disabled 空结果。

#### Scenario: 两跳邻域
- GIVEN tenant_demo 中 A→B→C 两条关系
- WHEN depth=1 请求 A 的 neighbors
- THEN 返回 2 实体/1 关系；depth=2 返回 3 实体/2 关系；tenant_other 查询 A 返回 404

### Requirement: 真实本地视频指纹必须通过可选依赖工作并在缺失时显式降级

当 `video_fingerprinter=provena_audit`、`task_engine` 为 queue/durable 且本地视频文件存在时，MUST 使用 PyAV 解码、Pillow 低方差统计、PDQ 生成 256-bit（64 hex）帧指纹、非 placeholder 的分段指纹，并以 PDQ 汉明距离比较；依赖/文件缺失 MUST 回退 mock 并标记 degraded，不得伪称非降级。

#### Scenario: 合成视频真实 PDQ
- GIVEN 安装 `.[media]` 并有本地合成 MP4
- WHEN ProvenaAuditFingerprinter.fingerprint 与 compare
- THEN degraded=false、placeholder=false、backend=provena_audit、所有 pdq_hash 长 64、自身 compare=1.0、缺失文件 degraded=true

### Requirement: 容量探针必须支持 PostgreSQL 和并发选项并保持限制声明

`scripts/capacity_probe.py` MUST 支持 `--concurrency` 与 `--db-url`，输出含 database、concurrency 与总请求/错误/延迟/吞吐；baseline `docs/v6-capacity-pg-baseline.json` MUST 来自 PG 环境成功运行，并说明 TestClient 并发不代表多 Worker/真实网络容量。

#### Scenario: PG 探针
- GIVEN 本地 PG17 测试 DSN 可用
- WHEN 运行 `capacity_probe.py --iterations 5 --warmup 1 --db-url ... --output docs/v6-capacity-pg-baseline.json`
- THEN exit 0；database=postgresql，22 请求全成功，输出 p95 与吞吐

