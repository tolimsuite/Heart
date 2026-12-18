# quality-gate 能力域规格

## Purpose

定义多模态质量与安全门禁的必达输出、FastGate/DeepJudge 分级策略、生成前预检/生成后评估/拆解产物入记忆前评估三个作用点、失败模式与自动重试依据、人工复核、阈值校准与影子评估的本地可用和显式降级行为。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 5.6–5.7、6、9–12 节及 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md) 质量门禁自研边界。相关能力域：generation、prompt-harness、dedup、video-decompose、memory-service、routing-provider。

## Requirements

### Requirement: QualityGate.evaluate 必须保持既有必需输出字段

`QualityGate.evaluate` MUST 返回既有必需字段：`quality_score`、`overall_score`、`modality_scores`、`cross_modal_scores`、`failure_modes`、`decision`、`retry_action`、`human_review_required`、`details`；`decision` MUST 为 `pass`/`suspect`/`fail` 之一。附加信息只能通过 `details` 或新增可选字段提供；不得删除/重命名既有字段。

#### Scenario: 正常评估返回完整结构
- GIVEN 默认 local 规则/Mock 配置与合法生成结果
- WHEN 调用 `QualityGate.evaluate`（生成后）或相关门禁作用点
- THEN 返回的 `QualityResult` 含齐全九个必需字段，`decision` 为 pass/suspect/fail 之一，`failure_modes` 为列表，`retry_action` 与 `human_review_required` 为既有类型
- AND `details` 可包含 `fast_gate`/`deep_judge`/`safety`/`degraded` 等可选内容

#### Scenario: 明确失败与疑似结果不被伪装为通过
- GIVEN 输入触发质量失败（如 `options.simulation_mode=quality_fail` 或实际规则命中）
- WHEN 执行评估
- THEN `decision=fail` 且 `failed_quality_gate` 由生成编排正确传导，`failure_modes` 与 `retry_action` 可解释
- AND 当仅达 suspect 时，`decision=suspect`、`human_review_required=true` 并进复核队列，不写成 pass

### Requirement: 门禁必须在三个作用点生效并采用 FastGate 必跑、DeepJudge 按需

质量门禁 MUST 在生成前预检、生成后多模态评估、拆解产物入记忆前评估三个既有作用点生效。默认 `MEMORY_GATEWAY_QUALITY_BACKEND=rule`、`QUALITY_JUDGE=mock`、`VLM_JUDGE=mock`、`FAST_GATE_ENABLED=true`、`DEEP_JUDGE_MODE=off`：FastGate 每次 MUST 运行且低成本（文本格式/长度/关键词/负面约束、时间轴对齐、向量相似度等）；DeepJudge 仅在显式开启/可疑/失败/抽样任务时按配置运行，默认关闭。

#### Scenario: 默认 FastGate 必跑、DeepJudge 关闭
- GIVEN 默认 local 配置（rule/mock、deep_judge_mode=off）
- WHEN 生成或拆解物入记忆前评估执行
- THEN `details.fast_gate` 存在且 `fast_gate_executed=true`（既有字段），`deep_judge` 默认执行标记为关闭/未启用，`decision` 基于规则/Mock
- AND 全流程无外网、无需真实 Judge 密钥

#### Scenario: 开启 DeepJudge 后仅在命中样本调用并回退
- GIVEN `MEMORY_GATEWAY_DEEP_JUDGE_MODE` 设为合法采样/可疑模式
- WHEN 评估遇到可疑/失败/被抽样样本
- THEN 尝试调用已配置的 Text/VLM Judge；缺密钥、缺依赖、超时或异常时 MUST 回退规则/Mock 或 FastGate 结论并显式 `degraded` 与脱敏原因
- AND 未命中样本不额外调用 DeepJudge

#### Scenario: 生成前预检拒绝明显非法输入
- GIVEN 文本过短/空、缺失必要条件或触发预检规则
- WHEN 生成前预检执行
- THEN 返回明确预检失败结果并阻止上游调用，不把预检责任推给 Provider

### Requirement: 质量失败必须进入失败模式库、复核与自动重试的正确分支

质量门禁 MUST 依据 `configs/quality/failure_modes.json`（缺失/损坏回退内置）将 `failure_modes` 映射为 `retry_action`，并据此决定是否可自动重试（默认关闭）。`GET /api/v1/quality/reviews`、`POST /api/v1/quality/reviews`、`POST /api/v1/quality/reviews/{item_id}/decision`、`POST /api/v1/quality/reviews/actions` 等既有复核端点 MUST 可查询/处理质量、去重与候选复核；复核 MUST 保留原记录并写 `reviewed_*`、审计与离线样本，受 RBAC `quality:review` 与租户隔离约束。

#### Scenario: failure_modes 映射到 retry_action 并驱动重试判定
- GIVEN 质量评估产出 `failure_modes`
- WHEN 读取失败模式库并确定 retry_action
- THEN 映射结果写入 `retry_action`/`details`，可重试模式在自动重试开启时可触发完整重试，`human_review`/`none` 不自动重试
- AND 失败模式库文件缺失/损坏时回退内置映射且 `/health.backends` 或审计记录 degraded reason，不阻塞评估

#### Scenario: 人工复核回流保留原始结论
- GIVEN 一个既有 quality/dedup/candidate 复核对象属于当前租户
- WHEN 具备权限的复核者提交 pass/fail/keep/duplicate 等合法决策
- THEN 返回成功，写入 `human_review_action` 与 `reviewed_decision`/`reviewed_by`/`reviewed_at` 等既有列，并回写离线样本/失败模式统计与事件
- AND 原 `decision` 字段不被覆盖或删除，复核结果可查询

#### Scenario: 无权限或非法复核被拒绝
- GIVEN 调用方无 `quality:review` 权限、对象不存在或属于其他租户、或 decision 非法
- WHEN 调用复核端点
- THEN 返回 403/404/422 对应错误，不写审计中的成功结论、不改变对象

### Requirement: 阈值校准与影子评估必须默认关闭且显式生效/不改主响应

阈值校准 MUST 默认关闭（`MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED=false`），开启后仅生成候选建议，MUST 经显式 `POST /api/v1/calibration/apply` 写入激活的 `threshold_config`，不得自动修改运行中阈值；影子/AB 评估 MUST 默认关闭且采样率 0.0，开启后只记录 `shadow_eval_record`/审计/指标，不覆盖主响应。

#### Scenario: 默认配置下无自动校准与影子副作用
- GIVEN 默认 local 配置
- WHEN 运行生成、评估、复核与离线评估端点
- THEN 不自动生成/应用阈值变更，不写影子记录，不改变既有主响应；`GET /api/v1/eval/shadow`、`/api/v1/calibration/suggestions` 等可返回空结构

#### Scenario: 显式应用校准候选
- GIVEN 校准开启且已生成候选阈值建议
- WHEN 有权限方对指定 suggestion 调用 `POST /api/v1/calibration/apply`
- THEN 校验参数并写入激活的 `threshold_config`、记录审计与版本/操作者，后续评估读取新阈值
- AND 非法 suggestion/参数或未授权调用返回 422/404/403，不修改现有阈值

#### Scenario: 影子采样仅观测不改主结果
- GIVEN 影子评估开启并设置合法采样率，或任务 `options.shadow_eval=true`
- WHEN 生成完成
- THEN 记录影子评估结果到 `shadow_eval_record` 并写 `shadow.eval.recorded` 审计，主响应/主质量结论不被覆盖

### Requirement: 质量评估外部依赖必须可选且显式降级

Ayase 指标层、LLM/VLM Judge、离线 VLMEvalKit/API、语义 Judge 等 MUST 以可选依赖懒加载；缺依赖/缺密钥/初始化失败/执行失败 MUST 回退规则/Mock/FastGate 并在响应 `details.degraded`、`/health.backends` 与 `audit_log` 中显式记录，不得伪造评估成功。

#### Scenario: 未安装 Ayase/Judge 依赖仍可本地评估
- GIVEN 默认环境未安装任何可选评估依赖、未设置 Judge 密钥
- WHEN 运行生成/评估与 demo
- THEN 仅用 `rule`/`mock` 完成评估并返回完整必需字段，`degraded` 状态与实际回退一致，无外网访问

#### Scenario: 配置了真实 Judge 但缺失凭据时显式降级
- GIVEN `MEMORY_GATEWAY_QUALITY_JUDGE` 等配置要求真实 Judge，但密钥/依赖缺失
- WHEN 调用评估
- THEN 在 `details`/审计/健康状态给出 `degraded=true` 与脱敏原因，回退规则/Mock 结果，不把 mock 结果谎称为外部 Judge 的成功结果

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

### Requirement: 显式激活的质量策略必须同时执行 pass 与 suspect 阈值

QualityGate MUST 在 `quality` 策略来源为 tenant_db/global_db 时读取 `quality_pass_threshold`：分数低于 pass 阈值且无 hard failure 时判 suspect；未激活 DB 策略或来源为 file/builtin 时保持旧 pass 边界，不得因升级突增嫌疑。`quality_suspect_threshold` 仍生效。

#### Scenario: 激活后 pass 阈值生效
- GIVEN 一条默认返回 pass 的摘要（分数约 0.76）
- WHEN 租户激活 `quality_pass_threshold=0.8`（source=tenant_db）
- THEN 同一摘要判 suspect；未激活的租户仍 pass

