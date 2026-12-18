# video-node 能力域规格

## Purpose

定义 aid-studio 画布视频节点（素材展示、视频生成/拆解结果展示）的职责边界，以及后续接入 memory-gateway 视频/拆解/取消能力时的展示契约、状态映射与降级要求。当前视频节点仍使用 aid-studio 自有后端；未接线前不得伪造网关拆解/记忆结果。

所属项目：aid-studio。相关模块：`frontend/web/components/studio/canvas/StudioVideoNodePreview.tsx`、`StudioNodeMediaVideoTools.tsx`、`StudioVideoClipDock.tsx`、`frontend/web/utils/business/media.ts`。说明文档：[doc/memory-gateway-integration.md](../../../../../aid-studio/doc/memory-gateway-integration.md)。相关能力域：canvas、generation-node、memory-panel。

## Requirements

### Requirement: 视频节点必须保留既有素材/视频预览与播放能力

画布 MUST 保留视频节点（`StudioNodeKind='video'`）的既有预览、播放与媒体工具入口（`StudioVideoNodePreview`、`StudioVideoClipDock` 等）；视频素材与生成结果 MUST 继续通过 aid-studio 现有 API 客户端与媒体后端展示；不得因后续网关接入而移除既有节点或把视频节点功能重做进 memory-gateway。

#### Scenario: 无网关时视频节点正常展示
- GIVEN aid-studio 自有后端可用、memory-gateway 未启动
- WHEN 画布渲染已有视频节点
- THEN 节点显示视频预览/时长/素材与既有工具入口，按现有逻辑播放或触发自有视频处理
- AND 不出现伪造的网关拆解状态或错误标记为已增强

#### Scenario: 视频加载或处理失败时显式提示
- GIVEN 视频地址失效或 aid-studio 自有媒体处理返回失败
- WHEN 渲染/执行视频节点操作
- THEN 节点展示既有失败/不可用状态，不伪造播放成功或空结果成功

### Requirement: 接入 memory-gateway 视频拆解时必须走登记→提交→查询/取消的既有 API

（接入契约；需独立 OpenSpec change 实现后生效）视频节点适配器 MUST 通过 aid-studio 服务端/同源代理仅调用网关既有路径：`POST /api/v1/videos` 登记视频源、`POST /api/v1/decompose-tasks` 提交拆解（可在 `options` 携带 `project_id`/`canvas_id` 与稳定 `idempotency_key`）、`GET /api/v1/tasks/{task_id}` 或 `GET /api/v1/canvas/{canvas_id}/task-status` 查询状态、`POST /api/v1/tasks/{task_id}/cancel` 取消（仅 queue 模式非终态可取消）。MUST NOT 直接写网关数据库。

#### Scenario: 视频节点接入后的拆解提交与状态展示
- GIVEN 后续 change 已启用视频节点网关适配、网关运行且视频已登记
- WHEN 用户提交视频拆解
- THEN 服务端依次调用 `POST /api/v1/videos` 与 `POST /api/v1/decompose-tasks`，节点以返回 `task_id` 追踪任务
- AND 根据查询结果展示 `queued/running/succeeded/partial/failed/timeout/canceled` 等状态（含取消），结果/片段预览来自网关既有响应或既有查询接口

#### Scenario: 取消拆解、不可取消拒绝与明确反馈
- GIVEN 网关 queue 模式下存在本画布 `task_id` 的 `queued`/`running` 任务
- WHEN 用户在视频节点点击取消
- THEN 服务端调用 `POST /api/v1/tasks/{task_id}/cancel`；200 且 `status=canceled` 时节点显示 canceled 并停止轮询
- AND 对终态任务返回 409 `task_not_cancelable` 或同步引擎 `task_cancel_unsupported` 时，节点展示可读原因并按查询结果展示实际终态，不显示为取消成功

#### Scenario: 新提交/重试保持幂等
- GIVEN 同一视频节点同一拆解操作在一个请求中带 `idempotency_key`
- WHEN 客户端超时后重试相同请求
- THEN 网关既有 `idempotent_replay: true` 与相同 `task_id` 被透传，节点不创建重复拆解任务

### Requirement: 视频节点必须正确处理网关失败、降级与未接线状态

（接入契约）当网关不可达、请求被拒绝（401/403/404/409/422/429/5xx）或任务为 `failed`/`timeout`/`partial` 时，视频节点 MUST 展示明确的失败、降级或部分完成状态并可重试/取消（按状态允许时），不得把失败结果标注为成功；网关 `canvas_sync_enabled=false` 时应使用任务查询接口而非假设有推送状态。未接线时 MUST 沿用 aid-studio 既有视频能力并保持“未接入”状态。

#### Scenario: 任务失败/部分完成/超时的展示
- GIVEN 网关返回任务 `failed`、`timeout` 或 `partial`
- WHEN 视频节点轮询到该状态
- THEN 节点分别显示失败/超时/部分完成的明确状态；`partial` 可展示已产出的片段/记忆摘要但不伪装为全部成功
- AND 不自动将失败任务重试为重复任务（重试需保持幂等键或用户确认）

#### Scenario: 网关关闭或未接线时的降级
- GIVEN 网关未启动、503 或视频节点网关适配未启用
- WHEN 用户查看/操作视频节点
- THEN 不依赖网关的本地预览继续可用；依赖网关的拆解入口显示不可用/委托自有的说明，不伪造拆解完成或 memory 写入结果

### Requirement: 视频节点边界必须租户/安全对齐且不恢复企业功能

（接入契约）视频节点的网关调用 MUST 经服务端适配器/同源代理，服务端从环境/Secret Manager 获取凭据并注入网关所需身份，浏览器 MUST NOT 保存网关 API Key；MUST NOT 直接访问网关或业务数据库、MUST NOT 直连上游视频供应商绕过网关、MUST NOT 恢复登录/租户/配额/充值或新增企业级计费入口。

#### Scenario: 视频节点接入评审边界
- GIVEN 审查视频节点网关接入改动
- WHEN 检查依赖与页面入口
- THEN 只看到对 `/api/v1/*`、`/health`、`/metrics` 的间接调用与展示层适配；无数据库连接、无浏览器密钥、无企业功能恢复
- AND 现有 aid-studio 视频节点自有流程与测试/构建不退化
