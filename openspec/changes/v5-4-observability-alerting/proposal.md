# 变更提案：V5-4 可观测性与阈值告警

> 状态：实施中（2026-12-18）。变更位于 `openspec/changes/v5-4-observability-alerting/`，仅归属 memory-gateway。

## 摘要

在既有 `/metrics` JSON、`/health`、结构化日志与 audit 之上补齐可抓取导出与阈值告警：

1. `GET /metrics` 新增可选 `format=prometheus`，返回 Prometheus 文本格式（默认仍返回既有 JSON，既有字段与必需键不变）；
2. `GET /alerts` 返回当前告警判定快照（无状态、每次按当前指标重新评估，恢复后自动消失）；
3. 新增 durable 任务队列、配额、成本等观测快照；告警覆盖 degraded 后端、DLQ、任务失败率/延迟、质量失败率、Provider 失败率、durable 队列积压/等待、配额使用率与可选的模型成本阈值；
4. 阈值通过 `MEMORY_GATEWAY_ALERT_*` 环境变量配置，阈值和判定逻辑均为代码内可测的无外部依赖实现，不要求 Prometheus/OpenTelemetry SDK。

## 为什么

- 现有 `/metrics` 只有 JSON 快照；没有 Prometheus 兼容文本，也无法直接接入标准抓取体系。
- 当前没有告警判定规则：degraded 后端、DLQ、失败率、延迟、队列积压、配额与成本只能人工看 `/metrics`，不能在故障时自动识别。
- V5-3 已经引入 `task_queue_job`/独立 Worker，需要把队列积压和等待时间纳入观测；V5-2 有 `degraded` 后端语义但没有告警快照。

## 变更内容

- 新增 `app/observability/alerting.py::evaluate_alerts`：纯函数评估 active alerts，输出 `status`、`active_count`、`critical_count`、`warning_count`、`alerts[]`；不保存状态，阈值恢复则告警消失。
- 新增 `app/observability/prometheus.py::render_prometheus`：无第三方依赖的 Prometheus 文本导出（HELP/TYPE、label 转义、数值格式化）。
- 新增 `app/observability/snapshot.py::build_metrics_payload`：整合既有 `/metrics` 字段（原样保留）与新增 `durable_queue`、`quota`、`alerts` 快照。
- `app/main.py`：`GET /metrics?format=prometheus|prom` 返回 `text/plain`；默认无参数仍为原 JSON；新增 `GET /alerts` 返回 alerts JSON。两者是既有 `/health`、`/metrics` 同级只读诊断面，不属于 `/api/v1/*` 业务 API。
- 新增设置（默认值）：`MEMORY_GATEWAY_ALERTING_ENABLED=true`、`..._ALERT_MIN_SAMPLES=5`、`..._ALERT_TASK_FAILURE_RATE_THRESHOLD=0.2`、`..._ALERT_QUALITY_FAIL_RATE_THRESHOLD=0.2`、`..._ALERT_PROVIDER_FAILURE_RATE_THRESHOLD=0.2`、`..._ALERT_TASK_LATENCY_MS=60000`、`..._ALERT_QUEUE_BACKLOG_THRESHOLD=20`、`..._ALERT_QUEUE_AGE_SECONDS=300`、`..._ALERT_DLQ_OPEN_THRESHOLD=1`、`..._ALERT_QUOTA_USAGE_RATIO_THRESHOLD=0.9`、`..._ALERT_COST_PLACEHOLDER_THRESHOLD=0`（0 关闭成本告警）。
- 文档同步：README、architecture-overview、v1-contracts（新增 §19 诊断增量）、.env.example、docs/v5-4-observability-alerting.md。无新增业务 API 路径、无新数据库迁移、无新默认外部依赖。

## 能力域

| 能力域 | 影响 |
|---|---|
| `platform-governance` | 新增指标导出、告警规则、durable 队列/配额观测、新增诊断配置与文档。 |
| 其他 memory-gateway 域 | 仅消费既有 metrics/health/event/usage 数据，不改其行为与 API 契约。 |
| `aid-studio` | 不改；aid-studio 接入仍仅为规划占位、没有具体实现（暂缓，不是剔除）。 |

## 契约与兼容性

- `/metrics` 默认 JSON 响应字段不删不改；只追加 `durable_queue`、`quota`、`alerts` 顶层可选字段。`?format=prometheus|prom` 才返回纯文本；其他未知 format 按 JSON 返回（避免破坏现状）。
- `/health`、`/health` 已有字段及 `/api/v1/*` 路径/字段均不变；无新增 `/api/v1/*` 端点。
- 默认 local/mock 无需 Prometheus/OpenTelemetry/Prometheus SDK；新增观测查询只读现有 SQLite/PG 表，不改变业务数据。
- 告警读数基于进程内 MetricsRegistry（非集群聚合）；多实例时每个实例各自输出本进程结果，集群聚合由抓取层负责。
- 默认 `alerting_enabled=true`，但默认空/正常指标下 `active_count=0`，不影响现有测试与 demo。

## 兼容性风险与回滚

| 风险 | 缓解 |
|---|---|
| 新增 `/alerts` 和 `format` 查询参数影响旧调用 | 无参数 `/metrics` 仍返回 JSON；旧测试与契约不变；`/alerts` 只是新增只读路由 |
| 告警阈值误报 | 默认有 `min_samples` 与保守阈值；所有阈值环境变量可调；默认成本阈值为 0 表示关闭；snapshot 每次重算可自动恢复 |
| Prometheus 标签转义/注入 | 统一转义 `\`、`"`、换行；只导出受控字段与已知标签；无 tenant_id/用户原文 label |
| 观测查询失败影响 `/metrics` | queue/quota/额外 summary 查询用 try/except 降级为空快照；保留原有字段与行为 |
| 回滚 | 移除 `/alerts` 与 `format=prometheus` 分支及新模块即可；不涉及数据库/迁移/旧 API 变更；阈值配置有默认值可禁用告警 |

