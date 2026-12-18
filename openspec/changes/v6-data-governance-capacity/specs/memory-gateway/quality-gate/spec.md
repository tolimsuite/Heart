# quality-gate 规格增量（V6-1）

## ADDED Requirements

### Requirement: 租户 quality 策略阈值必须影响质量判定

QualityGate MUST 在上下文存在 tenant_id 时读取该租户 `quality` 生效策略的 `quality_suspect_threshold` 并用于 suspect 判定；无策略/无效值 0..1 之外回退默认 0.65。配置仅影响该租户，不得泄露到其他租户；本轮不改变 `quality_pass_threshold` 的 pass 边界，保持默认行为。

#### Scenario: 租户提高 suspect 阈值改变判定
- GIVEN 默认 QualityGate 对一条摘要返回 pass，租户 A 激活 `quality_suspect_threshold=1.0`
- WHEN 租户 A 调用 `evaluate_decomposition`
- THEN 判定为 suspect；租户 B 同一输入仍为 pass

#### Scenario: 默认行为保持
- GIVEN 未激活租户策略或策略无该字段
- WHEN 质量判定
- THEN 使用 0.65 的既有 suspect 默认值，不改变旧集成测试的 pass 行为

