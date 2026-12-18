# 设计：V6-2 高级能力补强与容量探针扩展

- `_decision_for` 增加 `pass_threshold`；`QualityGate._policy_thresholds` 仅在 `get_policy(...).source in {tenant_db, global_db}` 时读取 `quality_pass_threshold`，保证 file/builtin 默认升级不突变。
- MemoryRef 增加 `metadata` 字段；recall 三个构造路径填充 metadata。MemorySearchRequest 增加 `modality`；搜索先 `top_k*4` 召回，按 metadata.modality casefold 相等过滤后回 `top_k`。
- KnowledgeGraphService.neighbors：从 id 或 name 定位根实体，BFS 最多 3 层；关系查询限定 tenant_id，收集去重 relations，实体 IN 查询也限定 tenant_id；其他租户抛 NotFoundError。
- ProvenaAuditFingerprinter._pdq_value：PIL -> numpy 数组，再调 pdqhash.compute，取返回 tuple 第一项，256 bit ndarray 转 64 hex。compare 用两个 PDQ hash 的汉明距离/位宽；缺失依赖/文件走原有显式 degraded + mock fallback。
- 容量探针新增 `--concurrency`（ThreadPoolExecutor 共享 TestClient）和 `--db-url`（Settings.db_url）。PostgreSQL 基线：5 iterations + 1 warmup = 22 请求，0 错误，p50 83.332ms、p95 390.359ms、6.62 rps；结果 JSON 保存。

