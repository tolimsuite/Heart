# 变更提案：V6-2 高级能力补强与容量探针扩展

> 状态：已完成（2026-12-18）。本轮继续补齐用户要求的第 7/8 项，不等待下一轮。

## 内容

- QualityGate：显式激活 tenant/global DB 策略时应用 `quality_pass_threshold`；未激活时保持旧 pass 边界（兼容）。
- MemoryService：MemoryRef 暴露 metadata；`POST /api/v1/memory/search` 新增可选 `modality` 过滤（先扩大候选池再过滤，截断 top_k）。
- KnowledgeGraphService：新增有界 1–3 跳邻域遍历 `neighbors` 与 `GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors`（租户隔离、limit≤500、缺失 404）。
- 真实本地视频指纹：修复现有 `ProvenaAuditFingerprinter` 与 `pdqhash` numpy 接口不匹配问题，输出 64 位十六进制 PDQ hash，compare 用真实 PDQ 位汉明距离；新增可选依赖 extra `media = av/numpy/pdqhash/pillow`。
- capacity_probe：新增 `--concurrency` 与 `--db-url`，用真实 PostgreSQL 运行并保存 `docs/v6-capacity-pg-baseline.json`。

## 边界

- 仍不使用真实模型 API Key；真实多模态模型理解、Graphiti/Neo4j 外部服务适配、多区域/容灾不在本轮。
- `--concurrency` 基于共享 TestClient：可测但不应当作真实多 Worker/HTTP 压力结论；仍注明单进程限制。
- 默认 local 行为与全量测试兼容。

