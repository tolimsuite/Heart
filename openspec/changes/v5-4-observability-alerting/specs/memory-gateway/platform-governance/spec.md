# platform-governance 能力域规格增量（V5-4 可观测性与告警）

> 现有规格：`openspec/specs/memory-gateway/platform-governance/spec.md`。不新建重复能力域。

## ADDED Requirements

### Requirement: 必须提供既有 JSON 兼容的 Prometheus 指标导出与告警快照

memory-gateway MUST 保持 `GET /metrics` 默认 JSON 及 `/health` 既有字段不变，并在 `/metrics?format=prometheus|prom` 输出合规 Prometheus 文本（HELP/TYPE、label 转义），同时提供只读 `GET /alerts` JSON 快照（与 `/metrics` 的 alerts 字段一致）。导出 MUST 覆盖既有 counters/timings、degraded backend、DLQ、任务失败率与延迟、质量失败率、provider 失败率、durable 队列积压与最老等待时长、配额使用率及模型成本 placeholder。新增观测不得引入默认外部依赖，也不得暴露密钥、raw_prompt 或租户明细。

#### Scenario: 默认 JSON 契约保持且新快照可读
- GIVEN 默认 local/mock 配置运行 create_app
- WHEN 调用 `GET /metrics`
- THEN 返回既有 JSON 必需键（counters/timings/tasks/quality_gate/dedup/degradation/provider/safety/backends/degraded 等）且追加 durable_queue/quota/alerts 可选顶层字段；无需 Prometheus SDK/Prometheus 服务
- AND `/health` 原字段不变，`/api/v1/*` 既有路径和字段不变

#### Scenario: Prometheus 文本可抓取且格式安全
- GIVEN 先产生一些 counters、timings 或告警状态
- WHEN 调用 `GET /metrics?format=prometheus`
- THEN Content-Type 为 text/plain Prometheus 版本、包含 HELP/TYPE 与 `memory_gateway_*` 指标、告警 active gauge 与 backend degraded gauge；label 含双引号/反斜杠时正确转义
- AND 不带 format 或 `format=json` 仍返回 JSON，未知 format 不改旧行为

#### Scenario: 告警覆盖关键故障并可恢复
- GIVEN 设置允许的 degraded backend（例如配置不可用的 event_bus）、有 DLQ、任务/质量失败率或延迟超过阈值、durable 队列积压/等待超阈值、配额使用率超阈值
- WHEN 调用 `GET /alerts` 或读取 `/metrics.alerts`
- THEN 对应 code/severity/value/threshold 出现于 alerts，critical 优先排序，status=alerting；修复状态后再次读取时该告警消失（无状态重算）
- AND alerting_enabled=false 时 status=disabled 且 alerts=[]；阈值/结果内容不含密钥、raw_prompt 或 tenant 明细

### Requirement: 告警阈值必须显式可配且默认低噪声

新增 `MEMORY_GATEWAY_ALERT_*` 设置并同步 `.env.example`：alerting_enabled 默认 true；最低样本 min_samples=5；任务/质量/provider 失败率阈值 0.2；任务延迟 60000ms；durable 队列 backlog 20、最老等待 300s；DLQ open 1；配额使用率 0.9；成本 placeholder 阈值 0（禁用）。阈值参数须校验/clamp 为合理非负值，未知或缺失保持默认；阈值由 Settings 在进程启动时读取，修改环境变量后需重启进程（测试构造新的 Settings 即可）才影响下一次评估。

#### Scenario: 默认阈值低噪声与可配置
- GIVEN 空/健康指标及默认 Settings
- WHEN 调用 `/alerts`
- THEN alerts 为空、status=ok；thresholds 字段列出当前配置；默认 alerting_enabled=true 不影响既有测试
- AND 将 min_samples 或阈值调整后，相同指标在边界（数量不足/刚好达到）下按新阈值触发或抑制

#### Scenario: 观测查询失败不破坏主诊断
- GIVEN task_queue_job 或 model_usage 查询抛错误（例如测试中注入的不可用 DB 包装）
- WHEN 调用 `/metrics`
- THEN 既有 metrics 字段仍返回 200；新增 durable_queue/quota 字段降级为空或零值，alerts 仍可读（无异常），不返回虚假数据成功

