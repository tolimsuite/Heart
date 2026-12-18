# Tasks: V5-4 可观测性与阈值告警

> 状态：已完成（2026-12-18）；行为增量已合并进 openspec/specs，验收记录见 memory-gateway/docs/v5-4-observability-alerting.md。aid-studio 最小接入仍为规划占位、暂缓（不是剔除）。

## 1. 审计与设计
- [x] 读 observability metrics/logging/audit、main metrics/health、billing/event 汇总与相关测试
- [x] 确认不破坏 `/metrics` JSON 必需键，采用 `format=prometheus` 与 `/alerts` 只读诊断面
- [x] 建立 proposal/design/specs/tasks 变更件

## 2. 配置与告警评估
- [x] Settings 新增 11 个 alert 配置并写 .env.example
- [x] 新增 app/observability/alerting.py 规则与返回值
- [x] 新增 app/observability/prometheus.py 文本导出（HELP/TYPE、转义、数值）
- [x] 新增 app/observability/snapshot.py 整合 metrics 与 durable_queue/quota/alerts

## 3. 接口接线
- [x] main.py 的 /metrics 支持 format=prometheus|prom，默认 JSON 不变
- [x] 新增 /alerts 只读诊断端点
- [x] 已有 /health 与 /api/v1 路由/字段不改

## 4. 测试
- [x] 新增 unit 告警规则测试（逐项触发、阈值边界、min_samples、排序、恢复、禁用）
- [x] 新增 unit Prometheus 文本格式/转义/指标覆盖测试
- [x] 新增 integration API 测试（旧 metrics 键、JSON/文本、/alerts degraded、quality failure 触发告警、无泄露）
- [x] 运行 pytest 全量与 scripts/demo_flows.py

## 5. 文档
- [x] 更新 README 当前状态/文档地图/接口说明
- [x] 更新 architecture-overview 观测与告警说明
- [x] v1-contracts 增加 §19（非 /api/v1 诊断增量）
- [x] 新增 docs/v5-4-observability-alerting.md 验收记录
- [x] 合并主规格 platform-governance 并提交任务清单

