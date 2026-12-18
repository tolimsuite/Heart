# canvas 能力域规格

## Purpose

定义 aid-studio 本地画布工作台（Next.js 创作端 + 单机 Java 服务端）的保留能力与边界：本地单机操作者、画布项目/节点编排、无登录/租户/配额/充值，以及未来接入 memory-gateway 时的访问边界。本规格中标注「接入契约」的条目在独立 OpenSpec change 落地前不改变 aid-studio 现有行为。

所属项目：aid-studio（`G:/Project/aid-studio`）。说明文档：[doc/memory-gateway-integration.md](../../../../../aid-studio/doc/memory-gateway-integration.md) 与 `doc/后端单机版重构说明.md`。相关能力域：generation-node、video-node、memory-panel。

## Requirements

### Requirement: aid-studio 必须保持本地单机操作者模式，不恢复登录/租户/配额/充值

aid-studio MUST 保持 `aid.standalone.enabled=true` 默认的单机模式：`LocalAuthenticationFilter` 在请求无有效令牌时注入本地操作者（默认 `operator-user-id=1`、`operator-username=admin`），Web 创作端 `POST /auth/public-config` 返回 `standalone=true` 且登录/支付/营销渠道关闭，不显示登录弹窗；MUST NOT 恢复已删除的 C 端登录/验证码/实名、`tenant_id` 租户概念、配额/权益、钱包/积分/充值/支付、邀请返佣或相关前端入口。后台管理端可保留 RuoYi 管理登录，不影响创作端本地会话。

#### Scenario: 无令牌打开本地工作台直接成为本地操作者
- GIVEN `aid.standalone.enabled=true` 且没有有效 JWT
- WHEN Web 创作端加载或调用 `/api/user/project/list` 等本地接口
- THEN `LocalAuthenticationFilter` 注入本地操作者，接口按本地操作者数据返回；`POST /auth/public-config` 的 `standalone=true`，登录/支付渠道均关闭
- AND 前端不显示登录弹窗或充值入口，`emitRechargeEvent()` 不触发充值弹窗

#### Scenario: 不恢复已剔除的企业功能
- GIVEN 本地画布工作台运行中
- WHEN 检查前后端路由、菜单与用户资料字段
- THEN 不存在 C 端注册/登录/验证码/实名、租户切换、配额不足拦截、余额/积分/充值/支付订单/邀请返佣接口或字段
- AND 画布创建/协作/生成不因 `requireFeature`/权益额度被拦截，仅受项目/成员权限与 `canvasMapper.selectCanvasConfig()` 系统配置上限约束

#### Scenario: 管理端登录与本地操作者共存
- GIVEN 通过后台管理端登录的 RuoYi 管理员
- WHEN 访问后台管理功能
- THEN 原有 `JwtAuthenticationTokenFilter` 与后台登录保持兼容；创作端无令牌时仍由本地操作者注入，不要求登录

### Requirement: 画布工作区必须保留节点编排、项目与展示能力

aid-studio Web 端 MUST 保留自由画布工作区（`frontend/web/app/canvas`、`components/studio/canvas/StudioCanvas.tsx`）及其节点/连线编排；节点种类沿用 `StudioNodeKind`（`image`、`video`、`frame_breakdown`、`smart_edit`、`text`、`storyboard_script`、`director`、`style_library`、`official_asset`、`voice`、`note`）。画布访问控制 MUST 只基于项目/成员权限与系统配置，不依赖已被剔除的权益/配额。

#### Scenario: 本地创建并打开画布工作区
- GIVEN 本地操作者已登录/已注入本地身份且数据库初始化完成
- WHEN 进入 `/canvas/work` 并创建/打开项目画布
- THEN `StudioCanvas` 加载节点、连线与工具栏，既有本地节点类型可用，项目/画布数据归属本地操作者

#### Scenario: 节点与素材继续支持既有展示
- GIVEN 画布内已有 `image`/`video`/`text` 等节点及素材
- WHEN 渲染画布
- THEN 节点卡片/预览/生成状态组件按既有 `aid-studio` 前端逻辑展示，不因剔除配额/权益而无法创建或展示

#### Scenario: 访问超出成员权限的项目被拒绝
- GIVEN 画布项目不属于当前本地操作者或成员范围
- WHEN 请求打开或修改该项目
- THEN 按既有项目/成员权限规则拒绝（返回权限错误），不返回他人项目内容；不引入租户或配额判断替代权限

### Requirement: 画布必须遵守 memory-gateway 访问边界（接入契约）

后续接入 memory-gateway 时，aid-studio MUST 仅通过网关的 `/api/v1/*`、`/health`、`/metrics` 与其交互；MUST NOT 直接连接或读取 memory-gateway 的 SQLite/PostgreSQL 或对象存储；浏览器 MUST NOT 持有 memory-gateway 密钥；调用 MUST 经 aid-studio 服务端适配器或同源代理（开发态 Next.js `/url` → `NEXT_PROXY_TARGET` 默认 `http://127.0.0.1:8080` 为 aid-studio 自有后端；网关默认 API Base 为 `http://127.0.0.1:8000`）。CORS 不得作为安全边界：现有 aid-studio `ResourcesConfig` 的宽 CORS 与网关 `CORSMiddleware` 均不得被依赖为浏览器直连授权；应使用同源代理并在服务端注入身份/密钥。未接线的功能 MUST 明确显示“未接入/不可用”，不得伪造网关成功。

#### Scenario: 接入适配只命中网关允许的路径
- GIVEN 后续变更启用了 memory-gateway 接入适配（独立 change 评审通过）
- WHEN aid-studio 需要健康检查、生成、拆解或记忆数据
- THEN 网络请求目标仅为网关 `/api/v1/*`、`/health`、`/metrics` 之一，经过服务端适配器/同源代理
- AND 请求不携带数据库连接串到前端，不在浏览器存储网关 API Key，不直接调用上游 AI 供应商

#### Scenario: 网关不可用或未接线时显式降级
- GIVEN memory-gateway 未启动、超时、返回 5xx，或接入适配尚未实现
- WHEN 画布请求依赖网关的展示点
- THEN 画布既有本地功能（画布编辑/本地已保存数据等）继续可用；依赖网关的入口显示明确的不可用/降级/错误状态，不回退成伪造成功或静默用 mock 假冒网关结果

#### Scenario: 接入不绕过网关或直连数据库
- GIVEN 审查 aid-studio 的网络请求与依赖
- WHEN 搜索直接数据库连接、直连上游 Provider 或读取网关数据的代码/文档
- THEN 不得存在此类接入路径；所有 AI 生成/拆解/记忆访问必须经 `/api/v1/*`，健康/指标只读 `/health`、`/metrics`

### Requirement: 接入说明与展示点必须可定位且不重做完整 C 端画布

aid-studio MUST 保留 `doc/memory-gateway-integration.md` 作为接入说明（API Base、CORS/dev proxy、generation/video/memory 展示点）；接入 MUST 以画布内展示点/适配器增量为限，不得把完整 C 端画布重做进 memory-gateway，也不得借接入恢复已剔除的登录/租户/配额/充值或企业级多租户功能。

#### Scenario: 接入文档随规范可发现
- GIVEN 新贡献者阅读 aid-studio 文档
- WHEN 按 `doc/memory-gateway-integration.md` 查看接入说明
- THEN 能看到网关默认 API Base `http://127.0.0.1:8000`、前端 dev proxy `NEXT_PROXY_TARGET`（默认 `http://127.0.0.1:8080`）、CORS 注意事项及 generation/video/memory 展示点位置
- AND 文档写明当前“未接线”状态与后续变更流程，不声称已实现不存在的代码

#### Scenario: 变更边界守住
- GIVEN 一次计划接入网关的改动
- WHEN 评审其范围
- THEN 改动只涉及 aid-studio 的 API 适配/展示点与对应 OpenSpec 变更，不包含恢复登录/租户/配额/充值或复制一整套 memory-gateway 的网关/数据库到 aid-studio
