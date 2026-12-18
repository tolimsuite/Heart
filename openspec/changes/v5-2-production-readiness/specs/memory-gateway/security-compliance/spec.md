# security-compliance 能力域规格增量（V5-2 生产就绪基线）

> 本文件是 `openspec/specs/memory-gateway/security-compliance/spec.md` 的增量规格，不新建重复能力域。
> 既有安全基线见 `memory-gateway/docs/final-delivery-audit.md` 的生产上线前检查表。

## ADDED Requirements

### Requirement: 生产启动前必须强制安全基线检查

生产 profile MUST 通过统一 preflight 校验下列安全开关后才允许 `build_container()`：AUTH、RBAC、API Key 认证、租户隔离、限流、KMS strict 必须开启；KMS 不得使用 local；URL guard 必须开启且不得允许 localhost；合规总开关、Prompt 注入守卫与记忆投毒守卫不得关闭。任一阻塞项为 false 时启动 MUST fail-closed，错误信息不得包含原始密钥。

#### Scenario: 逐项关闭安全开关都会被阻塞
- GIVEN profile=production 且其余必填安全基线满足
- WHEN 分别将 auth_enabled、rbac_enabled、api_key_auth_enabled、tenant_enforcement_enabled、rate_limit_enabled、kms_strict_mode、url_fetch_guard_enabled、compliance_enabled、prompt_injection_guard_enabled、memory_poisoning_guard_enabled 设为 false，或把 url_fetch_allow_localhost 设为 true
- THEN 每个变体都产生稳定 error code，preflight.ok=false，create_app 抛出 RuntimeError，容器不被构建

#### Scenario: KMS 生产后端缺少前置条件时拒绝
- GIVEN profile=production 且 kms_strict_mode=true
- WHEN kms_backend=env 且 `MEMORY_GATEWAY_API_KEY_PEPPER` 与 `API_KEY_PEPPER` 均未设置；或 kms_backend=vault 而 `KMS_VAULT_URL`/`KMS_VAULT_TOKEN` 缺失
- THEN preflight 分别报告 `kms_pepper_missing` 或 `kms_vault_config_missing` 并阻止启动，不回显 pepper/token

#### Scenario: 安全基线全部开启时允许启动
- GIVEN profile=production，PostgreSQL DSN/pgvector 配置有效，上述安全开关全部开启并能提供所需 KMS 配置，URL localhost 关闭，合规/注入/投毒守卫开启
- WHEN 执行 preflight 与创建 app
- THEN errors 为空、ok=true，启动不被 preflight 阻止；mock provider 等非安全项只能作为 warning 呈现

#### Scenario: 错误信息脱敏且可用于发布流水线
- GIVEN 任一 preflight 失败场景，环境中存在真实 DSN、KMS token、API Key pepper 等值
- WHEN 读取 preflight 报告文本或运行 `scripts/production_preflight.py`
- THEN 报告仅含 profile.error.warning code 与固定 message，不包含上述任何值；CLI 存在 error 时退出码为 1，可用于发布门禁

