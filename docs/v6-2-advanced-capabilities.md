# V6-2 高级能力补强与容量探针扩展验收记录

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。接续 V6-1，用于补齐用户要求的第七/第八项；未引入真实模型 API Key。
> 变更件：v6-2-advanced-capabilities-scale。

## 1. 本轮继续完成

- `quality_pass_threshold`：对显式激活的 tenant/global DB `quality` 策略生效（低于 pass 且无硬失败 → suspect）；file/builtin 默认保持旧边界，避免升级回归。
- MemorySearchRequest 增加可选 `modality`；按 metadata.modality 过滤并最多返回 top_k；MemoryRef 返回 metadata。
- KnowledgeGraphService.neighbors：1–3 跳有界邻域，depth/limit 参数，严格 tenant_id 过滤，跨租户 404；新增 `GET /api/v1/knowledge-graph/entities/{entity_id}/neighbors`。
- 真实本地视频指纹：修复 ProvenaAuditFingerprinter 的 pdqhash numpy 调用问题，输出 64 位十六进制 PDQ hash，使用汉明距离比较；缺依赖/文件显式 degraded。新增可选 extra `media`（av/numpy/pdqhash/pillow）。
- capacity_probe 新增 `--concurrency`、`--db-url`；已用真实 PostgreSQL 测试库运行并保存 PG 基线。

## 2. 验证结果

| 项 | 结果 |
|---|---|
| `tests/integration/test_v6_data_governance.py` | **6 passed** |
| 默认全量 pytest | **293 passed, 3 skipped**（exit 0） |
| PG 全量 pytest | **296 passed**（exit 0） |
| `scripts/demo_flows.py` | exit 0 |
| `scripts/capacity_probe.py --iterations 10 --warmup 2`（SQLite） | 44/44 成功，p95 160.903ms，17.85 rps |
| `... --iterations 5 --warmup 1 --db-url <PG test DSN>` | 22/22 成功，p95 390.359ms，6.62 rps |
| `... --iterations 4 --warmup 1 --concurrency 2`（SQLite） | 18/18 成功，p95 335.465ms，9.68 rps；较高延迟，未证明并发增益 |

基线 JSON：[v6-capacity-baseline.json](v6-capacity-baseline.json)、[v6-capacity-pg-baseline.json](v6-capacity-pg-baseline.json)。

## 3. 新增测试覆盖

- quality_suspect_threshold 的租户生效、默认兼容；显式激活后 quality_pass_threshold 收紧边界。
- memory 阈值/TTL 租户隔离；多模态 modality 过滤（image 命中、audio 0 条、metadata 展示）。
- KG neighbors depth=1/2 的实体/关系计数、跨租户 404。
- 合成 MP4 经 PyAV+Pillow+PDQ 产出非 degraded、非 placeholder、64 hex 指纹；自身相似度 1.0，缺失文件 degraded。
- storage restore/purge/audit/403（V6-1 已覆盖，并在 V6-2 回归中继续通过）。

## 4. 明确限制

- 真实 AI 能力接入（第六项）仍需用户提供真实模型 API Key/端点；没有伪造真实模型调用。
- Graphiti/Neo4j 与真实多模态语义理解仍需真实外部服务；本地知识图谱邻域与 modality 过滤不等价于这些生产适配。
- 容量数字为单进程 TestClient + mock/local provider；`--concurrency` 也仅共享 TestClient，不代表多 Worker、真实 HTTP 网络、真实模型或 Qdrant/Redis Broker 容量。多区域/容灾仍未做。
- 视频指纹需安装 `pip install -e ".[media]"`；默认 local 环境缺少该 extra 时仍按原契约显式 degraded 回退 mock。
