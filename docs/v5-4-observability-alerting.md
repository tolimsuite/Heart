# V5-4 可观测性与阈值告警验收记录

> **2026-12-19 说明**：Heart 现为内部 AI 编排后台：普通 BrainID 用户会话与 service token 可调用 AI 编排 API，只有配置后台接口要求 usertype=admin。V4-1 的 billing、租户 RBAC、API Key 管理及旧规划已移除；本文中相关描述属于历史设计，当前以 README 与 engineering-standards.md 为准。

> 日期：2026-12-18。范围：后续路线第 5 项（可观测性与告警）。aid-studio 最小接入仍按用户要求暂缓（不是剔除），且当前仅为规划占位、没有具体实现。
> 变更件：v5-4-observability-alerting。

## 1. 实现摘要

- 保持 `GET /metrics` 默认 JSON 及 `/health` 既有字段不变；`/metrics` 追加 `durable_queue`、`quota`、`alerts` 三个只读快照。
- `GET /metrics?format=prometheus`（或 `prom`）返回 `text/plain; version=0.0.4` Prometheus 文本，含 HELP/TYPE、label 转义、既有 counters/timings 与核心 gauge。
- 新增 `GET /alerts` 返回与 `/metrics.alerts` 相同的无状态告警快照，恢复后自动消失；`MEMORY_GATEWAY_ALERTING_ENABLED=false` 时 status=disabled。
- 新增 cover 面：degraded backend、DLQ、任务失败率、质量失败率、provider 失败率、任务最大延迟、durable 队列积压、最老等待时长、配额使用率、可选模型成本阈值。
- 未新增 `/api/v1/*` 业务端点、无数据库迁移/新表、无默认外部依赖；使用现有 `task_queue_job`、`model_usage` 等只读查询。

## 2. 新增文件与接口

- `app/core/observability/alerting.py`：`evaluate_alerts(payload, settings)`。
- `app/core/observability/prometheus.py`：`render_prometheus(payload)`。
- `app/core/observability/snapshot.py`：`build_metrics_payload(container)`、`durable_queue_snapshot`、`quota_snapshot`。
- `app/core/main.py`：`GET /metrics?format=prometheus|prom`；`GET /alerts`。默认 `/metrics` 仍返回 JSON。
- `app/core/config/settings.py` 与 `.env.example`：新增 11 个 `MEMORY_GATEWAY_ALERT*` 阈值配置。
- 测试：`tests/unit/test_v5_4_observability.py`、`tests/integration/test_v5_4_observability_api.py`。

## 3. 默认阈值（`.env.example`）

| 环境变量 | 默认 |
|---|---|
| `MEMORY_GATEWAY_ALERTING_ENABLED` | `true` |
| `MEMORY_GATEWAY_ALERT_MIN_SAMPLES` | `5` |
| `MEMORY_GATEWAY_ALERT_TASK_FAILURE_RATE_THRESHOLD` | `0.20` |
| `MEMORY_GATEWAY_ALERT_QUALITY_FAIL_RATE_THRESHOLD` | `0.20` |
| `MEMORY_GATEWAY_ALERT_PROVIDER_FAILURE_RATE_THRESHOLD` | `0.20` |
| `MEMORY_GATEWAY_ALERT_TASK_LATENCY_MS` | `60000` |
| `MEMORY_GATEWAY_ALERT_QUEUE_BACKLOG_THRESHOLD` | `20` |
| `MEMORY_GATEWAY_ALERT_QUEUE_AGE_SECONDS` | `300` |
| `MEMORY_GATEWAY_ALERT_DLQ_OPEN_THRESHOLD` | `1` |
| `MEMORY_GATEWAY_ALERT_QUOTA_USAGE_RATIO_THRESHOLD` | `0.90` |
| `MEMORY_GATEWAY_ALERT_COST_PLACEHOLDER_THRESHOLD` | `0`（关闭成本告警） |

阈值由 Settings 在进程启动时读取；修改环境变量后需重启（测试中构造新的 Settings 即可）。

## 4. 验证结果

| 命令/场景 | 结果 |
|---|---|
| `pytest -o addopts='' -q tests/unit/test_v5_4_observability.py tests/integration/test_v5_4_observability_api.py` | **11 passed** |
| 默认 local 全量 `pytest -o addopts='' -q` | **287 passed, 3 skipped**（exit 0） |
| 设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 后全量 pytest | **290 passed**（exit 0） |
| `scripts/demo_flows.py` | **Demo completed successfully**（exit 0） |

功能验证要点：

- 默认 `/metrics` JSON 既有必需键不回归，并出现 `durable_queue`/`quota`/`alerts`；`?format=prometheus` 返回 text/plain 且包含 `memory_gateway_*` 指标与告警 gauge；未知 format 仍回退 JSON。
- degraded backend（配置不可用的 event_bus）触发 critical `degraded_backend`，`memory_gateway_alert_active{code="degraded_backend",severity="critical"} 1`。
- 质量门禁失败（`failed_quality_gate`）配合 `alert_min_samples=1` 触发 `quality_fail_rate_high`；durable 队列 queued 任务/等待时长超阈值触发队列告警；`/alerts` 与 `/metrics.alerts` 一致。
- alerting_enabled=false 时 status=disabled、alerts=[]，但指标仍可读；`/metrics` 查询失败时新增快照返回零值/available=false，不使旧字段或接口失败。

## 5. 边界与后续

- 指标/告警以进程本地 MetricsRegistry 与本地 DB 快照为基础；多实例部署时每个实例输出本进程计数，需要由 Prometheus/监控侧聚合。
- 当前没有 Prometheus/OpenTelemetry SDK 依赖，也不做告警推送/静默/确认；外层采集系统可按 `memory_gateway_alert_active` 和 `/alerts` 做告警。
- `/alerts` 与 `/metrics`、`/health` 一样是只读诊断面，不在此层新增鉴权；生产建议置于受控网络或网关访问策略之后。
- alerting 无状态，不存储历史告警；恢复/轮转/抑制需由外部告警平台实现。
- 仍未完成：真实外部适配器验收、可扩展存储/多区域等后续项；aid-studio 接入仍是规划占位、暂缓。
