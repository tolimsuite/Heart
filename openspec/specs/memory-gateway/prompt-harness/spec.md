# prompt-harness 能力域规格

## Purpose

定义 Prompt 结构化解析、通用增强、记忆注入、产品 Harness 渲染/校验与版本化管理的必达行为，确保原始 Prompt 不直通上游、生成参数与产品能力约束一致、Harness 可灰度可回滚，并在真实依赖缺失时回退本地规则并显式降级。

所属项目：memory-gateway。契约依据：[docs/v1-contracts.md](../../../../memory-gateway/docs/v1-contracts.md) 第 3–5、10 节与 [docs/architecture-overview.md](../../../../memory-gateway/docs/architecture-overview.md)。相关能力域：generation、routing-provider、security-compliance、platform-governance。

## Requirements

### Requirement: Prompt 必须结构化解析并经通用增强后才进入 Harness

`GenerationOrchestrator` MUST 在调用 Harness 前完成 `PromptParser`（结构化为 subject/scene/action/camera/style/lighting/duration_ms/aspect_ratio/audio/subtitles/references 等字段）与 `PromptEnhancer`（补充镜头、光影、动作细节并置 `enhanced=true`）。解析/增强 MUST 使用确定性本地规则，不依赖外网模型；结果 MUST 写入 `prompt_enhancement_run` 与响应 `enhanced_prompt`。

#### Scenario: 正常解析与增强产出结构化 Prompt
- GIVEN 合法自然语言 `raw_prompt` 与默认参数
- WHEN 生成链路开始
- THEN 解析结果包含 subject/scene/action 等结构化字段，增强结果包含 `enhanced=true` 与 `enhancement_notes`
- AND `prompt_enhancement_run` 新增记录，`enhanced_prompt` 随生成响应返回且不返回 `raw_prompt` 回显字段

#### Scenario: 解析/增强缺字段时使用保守默认而非直通
- GIVEN 输入只包含少量关键词或缺少时长/画幅等可选信息
- WHEN 解析与增强执行
- THEN 缺失字段按既有默认策略补齐（如默认时长/画幅），仍生成合法 `enhanced_prompt` 并进入 Harness
- AND 不把未经增强的原始 Prompt 直接映射成 `ProviderRequest.prompt`

#### Scenario: 非法输入在进入 Harness 前被拒绝
- GIVEN `raw_prompt` 为空白、超长（>20,000 字符）或包含高风险 Prompt 注入
- WHEN 请求到达生成端点
- THEN 分别返回 422 校验错误或安全拦截错误，不构造 `ProviderRequest`、不调用 Provider

### Requirement: 产品 Harness MUST 完成模板渲染、参数映射、约束校验与协议映射

`HarnessEngine` MUST 按产品选择已启用的 Harness 配置，渲染产品模板、映射模型参数、附加负向约束与音画同步规则，并由 `PromptValidator` 校验非空、已增强、能力范围（时长/分辨率/比例/音频/参考图/首尾帧等）与音画约束。校验 MUST 在构造 `ProviderRequest` 之前完成；校验失败 MUST 阻止上游调用。

#### Scenario: 正常生成使用当前激活 Harness 渲染
- GIVEN 产品 `seedance_mock` 存在激活的 Harness 版本且请求参数在其能力范围内
- WHEN 执行 `HarnessEngine.render` 与 `PromptValidator.sync_check`
- THEN 响应 `harness` 含 `version`、`model_version`、`params`，`provider_input.raw_prompt_passthrough` 为 `false`
- AND `harness_selection` 记录所选 profile/version 与原因，生成仍走原有 provider 适配边界

#### Scenario: 超出 Harness 能力范围被拒绝
- GIVEN 请求的时长、分辨率、画幅或音频/参考图需求不在所选 Harness 能力范围内
- WHEN 执行 Harness 校验
- THEN 返回 4xx 校验错误并记录失败原因，不调用 ProviderAdapter、不产生生成结果

#### Scenario: 已增强 Prompt 的约束被破坏时拒绝上游
- GIVEN 校验器检测到 Prompt 未增强、空内容、负向约束缺失或音画同步参数不合法
- WHEN 构造 `ProviderRequest` 前执行校验
- THEN 生成失败并写相应失败审计，`ProviderRequestMapper` 不被调用

### Requirement: Harness 配置 MUST 支持版本化、灰度、对比、激活与回滚

网关 MUST 提供既有 Harness 管理端点：`GET /api/v1/harness/profiles`、`GET /api/v1/harness/profiles/compare`、`GET /api/v1/harness/profiles/{profile_id}`、`POST /api/v1/harness/profiles`、`POST /api/v1/harness/profiles/{profile_id}/activate`、`POST /api/v1/harness/profiles/{profile_id}/rollback`。profile MUST 区分 active/canary/disabled，支持按租户/用户确定性灰度、显式 override 与版本回滚；写操作 MUST 受 RBAC `harness:manage` 与租户隔离约束，读操作受 `harness:read`。

#### Scenario: 管理员注册并激活新版本
- GIVEN 具备 `harness:manage` 权限的 admin 身份
- WHEN 调用 `POST /api/v1/harness/profiles` 注册新版本，再调用 `POST /api/v1/harness/profiles/{profile_id}/activate`
- THEN 返回成功并记录版本、状态与审计；后续选择器按 active/canary 策略选择该版本，`GET /api/v1/harness/profiles` 可列出
- AND 同时被测版本可通过 `GET /api/v1/harness/profiles/compare` 比较差异

#### Scenario: 非授权角色或跨租户操作被拒绝
- GIVEN RBAC 开启且调用方为 viewer/editor 或属于其他租户
- WHEN 调用注册/激活/回滚或查询他租户 profile
- THEN 返回 403 `forbidden` 或 404（跨租户），写 `rbac.denied` 审计，profile 状态不变

#### Scenario: 回滚到上一可用版本
- GIVEN 产品存在此前激活版本与当前激活版本
- WHEN 管理员调用 `POST /api/v1/harness/profiles/{profile_id}/rollback`
- THEN 当前激活状态回退并写审计，后续生成选择回滚后的版本，既有生成响应必需字段不变

#### Scenario: 缺版本/缺少参数时仍可回退默认 Harness
- GIVEN 配置的 Harness 版本目录缺失、文件损坏或没有任何可用 profile
- WHEN 启动或发起生成
- THEN 自动回退内置默认 Harness 并显式 `degraded=true`/记录 `harness.selection.degraded` 审计，不阻塞默认 local/mock 生成

### Requirement: Harness 与 Prompt 记录必须可追溯且不泄露密钥

网关 MUST 将 Prompt 增强、Harness 选择、版本比较、灰度命中与回滚记录到既有表/审计（`prompt_enhancement_run`、`generation_task`、`audit_log`），并 MUST 使日志/审计的 detail 不含任何 API Key、Secret、Token 或签名。`ProviderRequest` MUST 继续禁止 `raw_prompt` 与未知字段（`extra="forbid"`）。

#### Scenario: 可查询一次生成的 Harness 选择轨迹
- GIVEN 一次已完成的生成任务
- WHEN 查询 `GET /api/v1/tasks/{task_id}` 与 `GET /api/v1/tasks/{task_id}/audit`
- THEN 任务响应含 `harness_version`/`harness_selection` 等可选字段，审计包含 Harness 选择/校验相关事件与 trace_id
- AND 审计 detail 与结构化日志不包含密钥或完整敏感原文

#### Scenario: 外部配置或增强模型缺失时显式降级
- GIVEN 配置了需要真实密钥的增强/Judge 依赖但未提供凭据
- WHEN 生成进入增强/Harness 阶段
- THEN 使用本地规则/Mock 完成增强与校验并显式标记 `degraded=true` 与原因，不请求外网、不伪造外部调用成功

### Requirement: 外部增强/Harness 依赖必须可选且默认不启用

默认 `MEMORY_GATEWAY_PROFILE=local` 下，解析、增强、Harness 渲染与校验 MUST 仅使用本地规则、配置目录 `configs/harness` 与内置模板；任何外部 LLM、Judge、Embedding 或 Reranker 依赖 MUST 仅经可选配置懒加载，缺配置/缺依赖/失败必须回退本地并显式 degraded。

#### Scenario: 默认 local 零外部依赖完成增强与 Harness
- GIVEN 未设置任何真实外部密钥或依赖、`configs/harness` 仅含本地模板
- WHEN 运行 `scripts/demo_flows.py` 或 `pytest -q`
- THEN 所有生成相关流程仅用 Mock/本地规则完成，相关断言通过，无外网访问

#### Scenario: 可选外部组件失败不阻塞主链路
- GIVEN 可选的外部增强/Judge 配置存在但依赖缺失或调用失败
- WHEN 执行生成或评测
- THEN 捕获并降级为本地规则结果，输出显式 `degraded` 与脱敏 `reason` 到健康/审计，不把失败结果伪造成外部成功
