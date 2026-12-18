# 设计：V5-4 可观测性与阈值告警

## 1. 落位与依赖

- `app/observability/alerting.py`：纯函数 `evaluate_alerts(payload, settings)`；只依赖标准库与 `app.domain.ids.iso_now`。
- `app/observability/prometheus.py`：纯函数 `render_prometheus(payload)`；只依赖标准库。
- `app/observability/snapshot.py`：`build_metrics_payload(container)`，整合现有 `/metrics` 汇总与新增 durable_queue/quota/alerts 快照。只读 container 的 metrics/backend_status/db/services；不 import api。
- `app/main.py`：用 `build_metrics_payload(container)` 替代现有内联 metrics 汇总，`/metrics?format=prometheus|prom` 返回 text/plain，`/alerts` 返回告警快照。
- `app/config/settings.py` / `.env.example`：新增 11 个 `MEMORY_GATEWAY_ALERT_*` 配置项及解析。
- 无数据库迁移、无新表；不改变 `/api/v1/*` 路由。

## 2. 指标快照模型（在既有字段上追加）

`GET /metrics`（JSON 默认）**保留**现有 `counters`、`timings`、`tasks`、`quality_gate`、`dedup`、`degradation`、`provider`、`safety`、`backends`、`degraded`、`events`、`webhooks`、`billing_usage`、`quota` 等字段，并追加：

```json
"durable_queue": {"state_counts": {"queued": 0, "leased": 0, "completed": 0, "failed": 0, "canceled": 0}, "queued": 0, "leased": 0, "oldest_queued_age_seconds": 0.0, "available": true},
"quota": {"enabled": false, "window_seconds": 86400, "limits": {"max_tokens": 1000000, "max_duration_ms": 3600000, "max_calls": 10000}, "usage": {"calls": 0, "tokens": 0, "duration_ms": 0, "cost_placeholder": 0.0}, "ratios": {...}, "max_usage_ratio": 0.0},
"alerts": {"enabled": true, "status": "ok|alerting|disabled", "active_count": 0, "critical_count": 0, "warning_count": 0, "alerts": [], "thresholds": {...}, "generated_at": "..."}
```

- `durable_queue.oldest_queued_age_seconds` 由 `task_queue_job.created_at` 中 queued/leased 的最早时间计算；无记录为 0.0。
- `quota.usage` 来自 `model_usage` 在 `quota_window_seconds` 窗口的聚合（calls/tokens/duration_ms/cost_placeholder）；`ratios` 为各限额使用比例（-1/未设限额不参与 max）；`max_usage_ratio` 为最接近限额的比值。
- 查询失败导致不可用用 `available=false` 或零值，不能使 `/metrics` 500；原字段保持。

## 3. Prometheus 文本导出（`/metrics?format=prometheus`）

- 返回 `Content-Type: text/plain; version=0.0.4; charset=utf-8`；`# HELP` / `# TYPE` + 样本行；label 值转义 `\`、`"`、`\n`。
- 固定导出：
  - `memory_gateway_info{service="memory-gateway"} 1`、`memory_gateway_uptime_seconds`、`memory_gateway_degraded`；
  - `memory_gateway_backend_degraded{component="..."}`（0/1）；
  - `memory_gateway_alerts_active` / `memory_gateway_alerts_critical` / `memory_gateway_alerts_warning`；`memory_gateway_alert_active{code,severity}`；`memory_gateway_alert_value{code,severity}`；
  - `memory_gateway_durable_queue_jobs{state="..."}`、`..._oldest_queued_age_seconds`；
  - `memory_gateway_dlq_open`（来自 events.dlq_open）；
  - `memory_gateway_tasks_success_rate` / `...failure_rate`、`memory_gateway_task_duration_ms_max`；
  - `memory_gateway_quality_gate_fail_rate`；`memory_gateway_provider_success_rate`、`memory_gateway_provider_cost_placeholder_total`；
  - `memory_gateway_model_usage_calls_total`、`..._tokens_total`、`..._cost_placeholder_total`、`memory_gateway_quota_usage_ratio_max`；
  - 所有现有 snapshot `counters` 转成 `memory_gateway_<name>`（点替换 `/`；label 拆为 `{}`）并带原来值；所有 `timings` 转 `_count/_sum_ms/_avg_ms/_max_ms`。
- 无参数 `/metrics` 与 `?format=json` 一律返回原有 JSON 对象；`format` 的其他值也按 JSON 处理，不新增 4xx 行为。

## 4. 告警规则（无状态、每次请求重算）

`evaluate_alerts(payload, settings)` 使用下列 active 规则；各告警包含 `code`、`severity`、`summary`、`value`、`threshold`、`details`：

| code | severity | 条件（默认阈值） |
|---|---|---|
| `degraded_backend` | critical | 任意 `/health.backends[*].degraded` 为 true |
| `event_dlq_open` | warning | `events.dlq_open >= alert_dlq_open_threshold`（1） |
| `task_failure_rate_high` | warning | `tasks.total >= min_samples` (5) 且 `tasks.failure/tasks.total >= alert_task_failure_rate_threshold`（0.2） |
| `quality_fail_rate_high` | warning | `quality_gate.total >= min_samples` 且 fail/total >= (0.2) |
| `provider_failure_rate_high` | warning | `provider.calls >= min_samples` 且 failures/calls >= (0.2) |
| `task_latency_high` | warning | `tasks.duration_ms.max_ms >= alert_task_latency_ms`（60000） |
| `durable_queue_backlog_high` | warning | `durable_queue.queued >= alert_queue_backlog_threshold`（20） |
| `durable_queue_oldest_age_high` | warning | `durable_queue.oldest_queued_age_seconds >= alert_queue_age_seconds`（300） |
| `quota_usage_high` | warning | `quota.max_usage_ratio >= alert_quota_usage_ratio_threshold`（0.9） |
| `model_cost_high` | warning | 阈值 >0 且 `billing_usage.cost_placeholder >= threshold`（默认 0 禁用） |

- 同一 payload 的告警按 severity（critical 优先）再 code 排序；`status = alerting` 当 `alerts` 非空，否则 `ok`；`alerting_enabled=false` 返回 `status=disabled` 和空 alerts。
- `GET /alerts` 返回同一 `alerts` 快照（含阈值、计数、generated_at、alerts）；不持久化、无告警恢复状态，读取后条件正常则自然恢复。
- 不包含 tenant_id/user_id/raw_prompt/密钥；degraded 仅列受控 backend 名称与已有脱敏 reason。

## 5. 设置

`Settings` 与 `get_settings()` 新增（均默认安全且低噪声）：

`alerting_enabled=True`、`alert_min_samples=5`、`alert_task_failure_rate_threshold=0.20`、`alert_quality_fail_rate_threshold=0.20`、`alert_provider_failure_rate_threshold=0.20`、`alert_task_latency_ms=60000`、`alert_queue_backlog_threshold=20`、`alert_queue_age_seconds=300`、`alert_dlq_open_threshold=1`、`alert_quota_usage_ratio_threshold=0.90`、`alert_cost_placeholder_threshold=0.0`。

对应环境变量全名以 `MEMORY_GATEWAY_ALERT_` 开头（`MEMORY_GATEWAY_ALERTING_ENABLED` 为首项）；限幅与 `_env_int/_env_float/_env_bool` 解析一致，全部在 `.env.example` 登记。

## 6. 测试策略

1. `tests/unit/test_v5_4_observability.py`：告警规则逐项触发/阈值边界/min_samples 抑制/恢复/禁用/排序；Prometheus 文本转义与格式；配置默认值。
2. `tests/integration/test_v5_4_observability_api.py`：`/metrics` 旧 JSON 键不回归、新 `durable_queue/quota/alerts` 存在；`/metrics?format=prometheus` 文本含关键指标；`/alerts` 在 degraded 配置下出现 critical；`/alerts` 正常为空；既有生成后质量失败会驱动 quality alert。
3. 回归：全量 `pytest` 默认 276 passed 3 skipped 为下限（新增测试后以最终数为准）；`scripts/demo_flows.py` exit 0。
4. 文档：README、architecture-overview、v1-contracts §19、.env.example、新增 docs/v5-4-observability-alerting.md 验收记录。

