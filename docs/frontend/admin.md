# Heart 管理端（admin/）

Heart 管理端是仓库根目录下的独立 UmiJS 工程，负责网关模型注册表、接入凭证、审计记录和 RightHand 集成状态管理。它与 Python 后端分离构建、分离部署，不被 `app/` 目录导入。

## 技术栈

- UmiJS 4（`@umijs/max`）
- React 18
- Ant Design 5 + `@ant-design/pro-components`
- TypeScript

## 目录结构

```text
admin/
├─ .umirc.ts                  # Umi 路由与开发代理
├─ package.json
├─ tsconfig.json
├─ README.md
└─ src/
   ├─ app.tsx                 # 应用入口
   ├─ global.less
   ├─ components/             # 外观设置、全局 header 动作等通用组件
   ├─ pages/
   │  ├─ GatewayModels/        # 模型注册表管理
   │  ├─ ProviderCredentials/  # 接入凭证
   │  ├─ AuditRecords/         # 审计记录
   │  ├─ RightHandIntegration/ # RightHand 集成状态
   │  ├─ Login/
   │  └─ NotFound/
   ├─ services/               # HTTP 客户端与 Admin API 封装
   ├─ theme/                  # 主题与外观
   └─ utils/                  # 反馈等工具
```

## 本地开发

在 `admin/` 目录执行：

```powershell
npm install
npm run dev        # http://127.0.0.1:8001
npm run typecheck  # tsc --noEmit
npm run build      # 生产构建，产物位于 dist/
```

Umi dev server 专业代理到本地 Heart 后端：

- `/api` → `http://127.0.0.1:8000`
- `/auth` → `http://127.0.0.1:8000`

可通过 `HEART_ADMIN_API_TARGET` 临时覆盖代理目标，默认值必须保持为 `http://127.0.0.1:8000`。

## 鉴权

- 复用 Heart 的 BrainID OIDC 管理员会话，cookie 为 `heart_admin_session`，usertype=admin。
- 未登录（401 `auth_required`）会跳转 `/login`；无管理员权限（403 `admin_required`）显示错误提示。
- `/login` 的登录入口调用 Heart 的 `/auth/brainid/login`；退出调用 `POST /auth/logout`。

## 后端接口

管理端调用 `app/api/v1/admin.py` 中的管理接口，主要包括：

- `GET /api/v1/admin/model-registry`
- `GET /api/v1/admin/model-registry/{route_key}`
- `POST /api/v1/admin/model-registry/validate?mode=create|update`
- `POST /api/v1/admin/model-registry/reload`
- `POST /api/v1/admin/model-registry/models`
- `PUT /api/v1/admin/model-registry/models/{route_key}`
- `POST /api/v1/admin/model-registry/models/{route_key}/status`
- `DELETE /api/v1/admin/model-registry/models/{route_key}`（query 带 `expected_revision`）
- `GET /api/v1/admin/model-registry/audit`
- `GET /api/v1/admin/provider-credentials`（可选 `provider` 过滤）
- `PUT /api/v1/admin/provider-credentials/{env_name}`
- `DELETE /api/v1/admin/provider-credentials/{env_name}`
- `GET /api/v1/admin/integration/righthand`（`limit` 取值 1..100）

接口实现和契约测试分别位于 `app/api/v1/admin.py` 与 `tests/integration/`。

## 构建与版本管理

- `admin/node_modules/`、`admin/dist/`、`.umi/` 和 `.umi-production/` 均由 `admin/.gitignore` 忽略，不提交。
- 前端构建产物由 Heart 的部署流程单独托管，不放入 Python 包。
- 环境配置只使用 `.env.example` 中的占位配置，不提交真实凭据。
