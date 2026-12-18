# generation-node 能力域规格

## Purpose

定义 aid-studio 画布中生成类节点（文本/图像/视频生成展示点）的职责与边界。当前生成节点沿用 aid-studio 自有生成链路；本规格给出后续接入 memory-gateway 时必须以服务端适配器遵守的展示、幂等、错误与安全约束，未接线前不得声称已启用网关记忆增强。

所属项目：aid-studio。相关模块：`frontend/web/components/studio/canvas/StudioNodeGenerationSurface.tsx`、`StudioNodeGeneratingPreview.tsx`、`StudioNodeCard.tsx`、`frontend/web/utils/business/generation.ts`、`frontend/web/utils/business/media.ts`、`frontend/web/utils/api.ts`。说明文档：[doc/memory-gateway-integration.md](../../../../../aid-studio/doc/memory-gateway-integration.md)。相关能力域：canvas、video-node、memory-panel。

## Requirements

### Requirement: 生成节点必须保留既有画布内的提交与状态展示

画布 MUST 保留生成类节点（文本/图像/视频）的既有提交、排队/生成中/完成/失败状态展示与结果预览；生成请求 MUST 通过 aid-studio 既有 API 客户端（`utils/api.ts` 的 `/url` 开发代理或同源 `/aid` 前缀）发往 aid-studio 自身后端；MUST NOT 因接入规范而删除现有节点类型或既有权衡。

#### Scenario: 不依赖网关时生成节点仍可用
- GIVEN aid-studio 本地后端按现有方式运行、memory-gateway 未启动
- WHEN 在画布中打开并使用既有图像/文本/视频生成节点
- THEN 节点按既有逻辑展示生成状态与结果预览，画布编辑与本地已有结果不受影响
- AND 未接入网关的节点不显示“已由 memory-gateway 记忆增强”等不实标注

#### Scenario: 生成节点错误可被明确展示
- GIVEN aid-studio 自有后端返回失败或配额（内部免费执行预算）错误
- WHEN 生成节点收到失败响应
- THEN 节点进入既有失败/可重试展示，不以成功样式显示空结果或伪造内容；不恢复 C 端登录/租户/充值入口

### Requirement: 接入 memory-gateway 生成时必须以节点级幂等键经网关增强

（接入契约；需独立 OpenSpec change 实现后生效）generation-node 的网关适配器 MUST 仅由 aid-studio 服务端/同源代理调用 `POST /api/v1/generation/tasks`（`/api/v1/*` 路径）；MUST 传递用户原始 Prompt 作为 `raw_prompt` 并接受网关强制 Prompt 增强/Harness；同一节点同一次重试 MUST 使用稳定的 `Idempotency-Key` 并在收到 `Idempotency-Replayed: true` 时复用同一结果，不重复创建生成任务。

#### Scenario: 生成节点接入网关后的正常提交
- GIVEN 后续 change 已启用 generation-node 的网关适配并配置网关 API Base
- WHEN 用户在生成节点提交一次合法 Prompt
- THEN aid-studio 服务端向 `POST /api/v1/generation/tasks` 发起请求并转发成功响应到节点展示；请求不直接发往上游 AI 供应商，也不携带网关密钥到浏览器
- AND 节点展示 `task_id` 对应的状态、结果以及可用时的 `enhanced_prompt`/`quality_result`/`memory_refs`（只读展示，不改写网关字段）

#### Scenario: 重试幂等不重复生成
- GIVEN 网关已为某节点请求返回 200 并保存响应
- WHEN 客户端重试同一节点同一次提交并带同一 `Idempotency-Key`
- THEN 服务端透传网关响应，节点复用首次结果；不产生新的 `task_id` 或重复上游调用
- AND 若同 key 对应不同请求返回 409 `idempotency_conflict`，节点显式展示冲突错误并允许用户改用新请求

#### Scenario: 网关校验/权限/限流拒绝被显式展示
- GIVEN 网关返回 422（非法 Prompt/Idempotency-Key）、401/403（认证/权限）、409 或 429
- WHEN 生成节点适配器收到响应
- THEN 节点进入失败/错误提示状态，显示可读的既有错误码与重试入口，不把拒绝显示为成功；不绕过网关改用上游直连

### Requirement: 生成节点必须显式处理网关不可用与未接线状态

（接入契约）网关未启动、超时、5xx、`provider_unavailable`（503）或存在 degraded 时，生成节点 MUST 显示明确的不可用/降级/错误状态，不伪造成功，也不把 mock 回退结果标注为真实上游成功。未启用网关适配时 MUST 沿用 aid-studio 既有生成路径，并在文档与 UI 中保持“未接入网关”的现状。

#### Scenario: 网关不可用时的降级展示
- GIVEN 网关适配已启用但 `http://127.0.0.1:8000/health` 不可达或生成请求 503
- WHEN 用户在生成节点发起网关生成
- THEN 节点显示“网关不可用/降级”状态与既有错误摘要，不把空结果或缓存显示成新生成成功
- AND 画布其他不依赖网关的节点与本地功能继续可用

#### Scenario: 未接线功能不得伪装记忆增强
- GIVEN 当前仓库尚未实现生成节点的网关适配（默认）
- WHEN 用户查看节点/文档
- THEN 不声称该节点已通过 memory-gateway 生成或已经具备记忆召回；仅在接入说明文档中标注规划中的展示点与约束

### Requirement: 生成节点边界不得直连数据库、上游或恢复企业功能

generation-node 的对接代码（未来）MUST 经 aid-studio 服务端适配器/同源代理访问 memory-gateway 的 `/api/v1/*`、`/health`、`/metrics`；MUST NOT 直接访问任何数据库，MUST NOT 在浏览器保存网关 API Key，MUST NOT 在 aid-studio 中恢复登录/租户/配额/充值或复制一套网关增强/质量门禁逻辑。

#### Scenario: 接入代码审查边界
- GIVEN 审查一次生成节点接入变更
- WHEN 检查其网络调用和依赖
- THEN 仅新增 API 适配/展示层代码，不包含数据库连接、上游 Provider 直连、硬编码密钥或企业功能恢复
- AND 现有 aid-studio 生成链路与默认本地测试/构建不被破坏
