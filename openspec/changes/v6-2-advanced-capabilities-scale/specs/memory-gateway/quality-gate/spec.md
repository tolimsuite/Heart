# quality-gate 规格增量（V6-2）

## ADDED Requirements

### Requirement: 显式激活的质量策略必须同时执行 pass 与 suspect 阈值

QualityGate MUST 在 `quality` 策略来源为 tenant_db/global_db 时读取 `quality_pass_threshold`：分数低于 pass 阈值且无 hard failure 时判 suspect；未激活 DB 策略或来源为 file/builtin 时保持旧 pass 边界，不得因升级突增嫌疑。`quality_suspect_threshold` 仍生效。

#### Scenario: 激活后 pass 阈值生效
- GIVEN 一条默认返回 pass 的摘要（分数约 0.76）
- WHEN 租户激活 `quality_pass_threshold=0.8`（source=tenant_db）
- THEN 同一摘要判 suspect；未激活的租户仍 pass

