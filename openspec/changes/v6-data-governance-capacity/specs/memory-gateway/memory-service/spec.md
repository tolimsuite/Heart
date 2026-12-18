# memory-service 规格增量（V6-1）

## ADDED Requirements

### Requirement: 租户 memory 策略阈值与 TTL 必须进入写入评估

MemoryService.write_evaluate MUST 读取租户 `memory` 生效策略：`confidence_quarantine_threshold`、`pollution_quarantine_threshold` 传给 AdmissionPolicy；`ttl_days[memory_type]` 用于 `ttl_at` 计算。缺失、非法值或未激活策略回退既有默认（0.55/0.65/TTL 表）；租户覆盖不得污染其他租户。

#### Scenario: 降低 confidence 隔离阈值后候选可通过
- GIVEN 默认 memory 策略下 confidence=0.4 的候选被 quarantine
- WHEN 租户激活 `confidence_quarantine_threshold=0.3` 且 `ttl_days.working_memory=321`
- THEN 同一输入被 accept 且 ttl_at 约 321 天后；其他租户仍为 quarantine

#### Scenario: 默认兜底
- GIVEN 策略引擎不可用或无该字段
- WHEN write_evaluate
- THEN 使用默认 0.55/0.65 与 `_TTL_DAYS`，不使写入评估中断

