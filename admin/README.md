# Heart 管理端（UmiJS）

Heart 的「网关管控」管理前端，最小 UmiJS 工程。

- 技术栈：`@umijs/max` 4 + Ant Design 5 + `@ant-design/pro-components` 2
- 路由与菜单：
  - `/gateway/models`（菜单「模型注册表」）
  - `/gateway/credentials`（菜单「接入凭证」）
  - `/gateway/audit`（菜单「审计记录」）
  - `/gateway/righthand`（菜单「RightHand 对接」）
  - `/login`（BrainID 管理员登录入口，不使用管理端布局）
- 外观与退出登录由全局 header 统一提供（`src/components/GlobalHeaderActions.tsx`），页面内不再重复渲染
- 所有数据来自真实 Heart Admin API，不使用 localStorage 或 mock

## 本地开发

```powershell
cd admin
npm install
npm run dev        # http://127.0.0.1:8001
npm run typecheck  # tsc --noEmit
npm run build
```

Umi dev server 默认监听 8001（避开 8000/3100/5173/8080），代理同源转发：

- `/api` → `http://127.0.0.1:8000`
- `/auth` → `http://127.0.0.1:8000`

代理不改变 cookie 域名（127.0.0.1 同源），不放宽 CORS。
验收隔离 Heart 实例时可以用环境变量 `HEART_ADMIN_API_TARGET` 临时覆盖代理目标；
默认值必须是 `http://127.0.0.1:8000`。

## 鉴权

- 复用 Heart 的 BrainID OIDC 管理员会话（cookie `heart_admin_session`，usertype=admin），不做本地密码登录。
- 未登录（401 `auth_required`）会自动跳到 `/login`；没有管理员权限（403 `admin_required`）会显示错误提示。
- `/login` 的「使用 BrainID 管理员账号登录」链接到 Heart 的 `/auth/brainid/login`。
  登录回调成功后 Heart 会 302 到 `HEART_OIDC_SUCCESS_REDIRECT_URI`，本地可设置为
  `http://127.0.0.1:8001/gateway/models`。
- 退出登录调用 `POST /auth/logout`。

## 调用接口

模型注册表：

- `GET /api/v1/admin/model-registry`（keyword / vendor / provider / modality / status / page / page_size）
- `GET /api/v1/admin/model-registry/{route_key}`（路径使用 encodeURIComponent）
- `POST /api/v1/admin/model-registry/validate?mode=create|update`
- `POST /api/v1/admin/model-registry/reload`
- `POST /api/v1/admin/model-registry/models`
- `PUT /api/v1/admin/model-registry/models/{route_key}`（必带 `expected_revision`，409 提示刷新后重试）
- `POST /api/v1/admin/model-registry/models/{route_key}/status`（带 `expected_revision`）
- `DELETE /api/v1/admin/model-registry/models/{route_key}`（query 带 `expected_revision`）

审计记录：

- `GET /api/v1/admin/model-registry/audit`（route_key / action / user_id / actor / created_from / created_to / page / page_size）

接入凭证：

- `GET /api/v1/admin/provider-credentials`（可选 `provider` 过滤）
- `PUT /api/v1/admin/provider-credentials/{env_name}`
- `DELETE /api/v1/admin/provider-credentials/{env_name}`

RightHand 对接：

- `GET /api/v1/admin/integration/righthand`（`limit` 取值 1..100，默认 20）

接口契约与目录说明见 [docs/frontend/admin.md](../../docs/frontend/admin.md)；后端路由位于 `app/api/v1/admin.py`。
