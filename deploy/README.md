# Heart 单镜像部署

本目录按 BrainID 单镜像结构组织 Heart：一个镜像内同时包含 UmiJS 管理端、FastAPI 后端、Nginx 和 supervisord，运行时使用非 root 用户（UID/GID `10001`），对外只暴露 `8080`。

## 镜像结构

- `admin-builder`（`node:22-bookworm-slim`）：复制 `admin/`，执行 `npm ci` 与 `npm run build`，产出 `admin/dist`。
- `backend-deps`（`python:3.12-slim`）：按 `pyproject.toml` 安装项目及 extras（默认 `v2_3,v2_4,media,vault`），生成独立虚拟环境 `/opt/venv`。
- `runtime`（`python:3.12-slim`）：安装 `nginx`、`supervisor`、`curl`、`gettext-base`、`ca-certificates`、`tzdata`、`socat`；复制 `app/`、`configs/`、`migrations/`、`scripts/`、`pyproject.toml`、管理端构建产物和 `deploy/` 运行脚本。
- 运行时布局：
  - `/app`：代码与配置；`/app/admin`：管理端静态文件；`/data`：持久化卷。
  - Nginx 监听 `0.0.0.0:8080`；Uvicorn 只监听 `127.0.0.1:8000`，由 supervisord 管理 `oidc-loopback`、`heart-api`、可选 `heart-worker` 和 `nginx`。
- 默认环境变量（镜像内已设置）：
  - `MEMORY_GATEWAY_BASE_DIR=/app`
  - `MEMORY_GATEWAY_DATA_DIR=/data`
  - `MEMORY_GATEWAY_DB_PATH=/data/memory_gateway.db`
  - `MEMORY_GATEWAY_OBJECT_DIR=/data/objects`
  - `MEMORY_GATEWAY_VECTOR_PATH=/data/vectors.json`
  - `MEMORY_GATEWAY_HARNESS_DIR=/app/configs/harness`
  - `MEMORY_GATEWAY_POLICY_DIR=/app/configs/policies`
  - `PYTHONPATH=/app`
- 核心依赖包含 `cryptography`，用于通过 BrainID 平台 JWKS 验证 back-channel logout `logout+jwt` 的 RS256 签名；`/auth/logout` 保存服务端 `id_token` 以执行 RP-initiated logout，`/logout/connect/back-channel/heart-local` 接收 BrainID back-channel 通知并持久化会话撤销记录。
- 可选依赖默认全部安装：`v2_3`（`psycopg[binary]`、`redis`、`boto3`）、`v2_4`（`openai`）、`media`（`av`、`numpy`、`pdqhash`、`pillow`）、`vault`（`hvac>=2.3,<3`）。如仅需部分能力，可通过 `--build-arg HEART_EXTRAS=v2_3,v2_4` 覆盖默认 extras 构建降级镜像（需要 Vault KMS 时保留 `vault`）。
- Vault KMS 使用 `MEMORY_GATEWAY_KMS_BACKEND=vault` + `KMS_VAULT_URL`/`KMS_VAULT_TOKEN`，不需要 `MEMORY_GATEWAY_API_KEY_PEPPER`；`vault` extra 已包含默认镜像。使用 `env` KMS 时由应用启动 preflight 强制要求 `MEMORY_GATEWAY_API_KEY_PEPPER`（或 `API_KEY_PEPPER`），缺失会在容器启动阶段失败。

## 构建镜像

版本只在 `pyproject.toml` 声明。Dockerfile 不内置版本号；构建时从 `pyproject.toml` 读取版本并通过 `HEART_VERSION` build arg 写入 OCI `org.opencontainers.image.version` 标签，同时用于本地镜像 tag。

Dockerfile 不再声明 `# syntax=docker/dockerfile:1.7`，使用现代 Docker BuildKit 内置的 Dockerfile frontend（支持 `--mount=type=cache`、heredoc、`COPY --chown`、`--platform` 等本文件用法），构建时无需从 Docker Hub 额外拉取 `docker/dockerfile:*` frontend 镜像。若宿主机 Docker 版本过旧（未启用 BuildKit），请升级或启用 BuildKit 后构建，不要依赖宿主机手工预拉/tag frontend。

Bash：

```bash
HEART_VERSION="$(python -c 'import pathlib,tomllib; print(tomllib.loads(pathlib.Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])')"
docker build --build-arg HEART_VERSION="${HEART_VERSION}" \
  -t "heart:${HEART_VERSION}-local" .
```

PowerShell：

```powershell
$heartVersion = python -c "import pathlib,tomllib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])"
docker build --build-arg HEART_VERSION=$heartVersion -t "heart:$heartVersion-local" .
```

发布到镜像仓库时使用与 BrainID 相同的仓库前缀：

```bash
docker build --build-arg HEART_VERSION="${HEART_VERSION}" \
  -t "ccr.ccs.tencentyun.com/tolim/heart:${HEART_VERSION}" .
```

镜像构建完成后可检查：

```bash
docker image inspect heart:<version>-local --format '{{.Id}} {{.Size}} {{json .Config.Labels}}'
```

## 生产部署（单容器 compose）

`docker-compose.yml` 使用 `ccr.ccs.tencentyun.com/tolim/heart:${HEART_VERSION:-latest}`，默认宿主端口 `${HEART_HTTP_PORT:-8000}:8080`，挂载 `/data` 卷，并带有健康检查、日志轮转和资源限制。

```bash
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env，至少填写所有空白必填项（数据库、服务令牌、OIDC、KMS pepper、Redis、S3 等）
docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d
```

- `deploy/.env` 是部署主机本地文件，不应提交；`.dockerignore` 已排除 `.env` / `.env.*`。
- compose 中使用 `:?` 的变量为必填项，缺失时 compose 会直接拒绝启动。`MEMORY_GATEWAY_API_KEY_PEPPER` 在 compose 中为可选项：`env` KMS 在 production profile 下由 preflight 强制校验，`vault` KMS 无需该 pepper（使用 `KMS_VAULT_URL`/`KMS_VAULT_TOKEN`）。
- OIDC 登出与 back-channel：`POST /auth/logout` 返回带 `id_token_hint` 的 BrainID `end_session_endpoint` 登出 URL 并清除 `heart_admin_session`；`post_logout_redirect_uri` 默认由 `BRAINID_OIDC_REDIRECT_URI` 的 origin + `/` 推导，可用 `BRAINID_OIDC_POST_LOGOUT_REDIRECT_URI` 显式覆盖。`POST /logout/connect/back-channel/heart-local` 使用 BrainID 平台 JWKS（默认 `<BRAINID_OIDC_ISSUER 的 origin>/connect/jwks`，可用 `BRAINID_OIDC_LOGOUT_JWKS_URI` 覆盖）验证 RS256 `logout+jwt`，并按 `sid`（以及无 `sid` 旧会话的 `sub`+`iat`）撤销 Heart 会话。`GET /auth/session` 为管理端启动守卫提供公开的 `{authenticated: boolean}` 状态，不返回用户信息。
- OIDC loopback 转发：当 `BRAINID_OIDC_ISSUER` 的 host 为 `127.0.0.1` 或 `localhost` 时，`supervisord` 启动 `oidc-loopback`，通过 `socat` 将容器内 `127.0.0.1:<issuer 端口>` 转发到 `HEART_OIDC_LOOPBACK_TARGET`（默认 `host.docker.internal`）的同端口，仅用于本地/开发在 bridge 网络容器内访问宿主机上的 BrainID loopback issuer；只监听容器内 loopback，不向宿主机暴露新端口。生产使用公网域名 issuer（如 `https://sso.example.com/...`）或 issuer 为空/非法时，该进程输出禁用信息并以退出码 0 结束，由 supervisor 标记为 `EXITED`（预期状态，不重启）。
- 生产默认 `MEMORY_GATEWAY_PROFILE=production`。容器启动时 `run-heart.sh` 会先执行：

  ```bash
  python /app/scripts/migrate_postgres.py --url "${MEMORY_GATEWAY_DB_URL}"
  ```

  迁移成功后才启动 Uvicorn；迁移失败时脚本退出，由 supervisor 重启并持续报错，避免带未迁移数据库对外服务。生产 profile 仍会执行 Heart 原生 `evaluate_production_preflight` 与 `evaluate_production_readiness` 严格门禁，不会绕过或放宽。
- `local` profile 跳过 PostgreSQL 迁移，由 `Database.init_schema()` 自动初始化 SQLite。
- Compose 中的媒体/质量后端与对象存储默认为非 mock 的生产形态（`pyav`、`openai_compatible`、`doubao`、`provena_audit`、`ayase_builtin`、`s3` 等），但 Heart 的启动 preflight 只做静态配置检查；请按 `.env.example` 为 OCR/ASR/Caption/Summary/Embedding/Judge 配置真实 endpoint 与凭据，并确保模型注册表引用的 provider 凭据（如 `TENCENT_API_KEY` 或后台凭证引用）有效。
- 质量基础指标默认使用内置 `MEMORY_GATEWAY_QUALITY_BACKEND=ayase_builtin`：由 Heart 进程内根据 `quality_metrics` 计算 visual/temporal/audio/safety 指标组，来源标记为 `builtin_ayase`，`/health.backends.quality_backend` 显示 `requested=ayase_builtin`、`effective=ayase_builtin`、`degraded=false`，无需外部包。可选外部 `MEMORY_GATEWAY_QUALITY_BACKEND=ayase` 仍保留懒加载入口；若外部 `ayase`/`ayase_metrics` 模块缺失或运行失败，会诚实降级为 `effective=rule`、`degraded=true` 并带明确 reason（PyPI 同名 `ayase` 包依赖体量与接口均不适配 Heart 镜像，默认不安装）。
- 生产推荐 `MEMORY_GATEWAY_TASK_ENGINE=durable` 且 `MEMORY_GATEWAY_SCHEDULER_ENABLED=true`。API 进程会启动 in-process durable 引擎；如需额外独立 worker 进程，可设置 `HEART_ENABLE_WORKER=true` 后重启容器。默认关闭，supervisor 中 `heart-worker` 会打印 disabled 并干净退出（不自动重启）。
- TLS 由外层负载均衡/反向代理终止；容器内 Nginx 只监听 HTTP `8080`。

## 本地单容器部署（Docker Compose，项目分组 `heart-single`）

本地部署使用 `docker-compose.local-app.yml`。顶层项目名固定为 `heart-single`，容器名固定为 `heart-single-local`，因此 Docker Desktop 会将其归入 `heart-single` 分组，并带上：

- `com.docker.compose.project=heart-single`
- `com.docker.compose.service=heart`

该 compose 默认：

- 使用本地构建镜像 `heart:${HEART_VERSION:-latest}`
- 绑定 `127.0.0.1:${HEART_HTTP_PORT:-18099}:8080`，避开现有 Heart 8000/8001 开发服务
- 使用独立命名卷 `heart-single-data` 挂载到 `/data`，不复用现有开发 SQLite 文件
- 使用 `local` profile、SQLite、本地对象/向量存储和 mock provider（允许本地运行），开启认证与 durable/scheduler

准备一个本地 env 文件（放在仓库外或受忽略的 `.env.local`，不得提交），示例：

```dotenv
HEART_VERSION=0.1.0-local
HEART_HTTP_PORT=18099
MEMORY_GATEWAY_SERVICE_TOKEN=replace-with-local-service-token
MEMORY_GATEWAY_SERVICE_TOKEN_ALLOWED_TENANTS=right-hand
MEMORY_GATEWAY_DEFAULT_TENANT=right-hand
MEMORY_GATEWAY_TASK_TIMEOUT_MS=1900000
MEMORY_GATEWAY_TOKENHUB_POLL_TIMEOUT_MS=1800000
```

启动：

```bash
docker compose -p heart-single -f deploy/docker-compose.local-app.yml --env-file <path-to-local.env> up -d
```

> `HEART_VERSION` 需与本地构建的镜像 tag 一致（例如构建 tag `heart:0.1.0-local` 时填 `0.1.0-local`）。如果本机已有 `heart-single-local`，先执行 `docker compose -p heart-single -f deploy/docker-compose.local-app.yml down` 再按 compose 重建，不要用裸 `docker run` 创建同名容器。
> compose 文件中的 `MEMORY_GATEWAY_SERVICE_TOKEN` 使用 `:?`，只从运行时的 env 文件/环境变量读取，不写入 compose 文件或镜像。
> 本地 `local-app` compose 不会注入真实 provider key；如确有本地联调需要，可在自己的本地 env 文件中提供 `TENCENT_API_KEY` 等变量（compose 已声明透传，未设置时为空），不要复制到仓库或日志。

验证：

```bash
curl -fsS http://127.0.0.1:18099/health
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18099/
curl -fsS http://127.0.0.1:18099/api/v1/models/registry \
  -H "Authorization: Bearer <MEMORY_GATEWAY_SERVICE_TOKEN>"
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' heart-single-local
```

Nginx 路由：

- `/` 与 `/app/admin`：管理端静态资源与 SPA fallback（`admin/dist` 内资源使用根路径，例如 `/umi.<hash>.js`）。
- `/api/`、`/auth/`、`/logout/`：代理到 `127.0.0.1:8000`；`/api/` 关闭代理缓冲/请求缓冲，适配 SSE/流式响应；`/logout/` 用于 BrainID back-channel logout 通知并显式不缓存。
- `/health`、`/health/ready`、`/metrics`、`/alerts`、`/docs`、`/docs/oauth2-redirect`、`/redoc`、`/openapi.json`：代理到后端。
- `client_max_body_size 64m`；API 代理读超时 `600s`。如业务需要更大上传，请调整 `deploy/nginx/http.conf.template` 后重建镜像。

停止本地单容器（保留数据卷）：

```bash
docker compose -p heart-single -f deploy/docker-compose.local-app.yml --env-file <path-to-local.env> down
```

如需连同独立数据卷清理，仅在确认不再需要本地数据后显式使用 `docker volume rm heart-single-data`。

## 本地 PostgreSQL / Redis 模板（不随单镜像自动启动）

`docker-compose.local.yml` 仅提供本地中间件模板（`pgvector/pgvector:pg17` 和 `redis:7-alpine`），**不会**由单镜像部署自动启动，也不会触碰现有容器。为避免与已有本地 `right-hand-postgres-local`（5432）和 `right-hand-redis-local`（6380）等冲突，默认绑定高位端口：

- PostgreSQL：`127.0.0.1:55432 -> 5432`，库/用户/密码均为 `heart`（仅本地模板默认值，禁止用于生产）
- Redis：`127.0.0.1:56379 -> 6379`

如端口仍被占用，可通过 `HEART_LOCAL_PG_PORT` / `HEART_LOCAL_REDIS_PORT` 覆盖，或直接不启动该模板。确需使用时：

```bash
docker compose -f deploy/docker-compose.local.yml up -d
```

容器化 Heart 要访问它们时，宿主地址使用 `host.docker.internal`，例如 `postgresql://heart:heart@host.docker.internal:55432/heart` 与 `redis://host.docker.internal:56379/0`。如使用生产 profile 指向该本地 PostgreSQL，必须使用带 pgvector 的镜像并配置完整生产凭据；默认的 `production` 严格门禁不适用于 mock/local 配置。

## 健康检查与运行状态

- 镜像 `HEALTHCHECK` 执行 `/usr/local/bin/healthcheck.sh`，通过 Nginx 请求 `/health` 并校验返回包含 `"service":"heart"` 且未出现 `"degraded": true`（`degraded: false` 正常通过），同时覆盖 Nginx 与后端。
- 生产就绪探针应使用 `/health/ready`；`/health` 只表示进程存活及启动期状态。
- 查看容器内进程：

  ```bash
  docker exec heart-single-local supervisorctl -c /etc/supervisor/supervisord.conf status
  ```

  预期：`heart-api` 与 `nginx` 为 `RUNNING`；启用 loopback issuer 时 `oidc-loopback` 为 `RUNNING`，否则为 `EXITED`（正常，不重启）；未启用 worker 时 `heart-worker` 为 `EXITED`（正常，不重启）。
- 日志：supervisord 将 `heart-api`/`heart-worker`/`nginx` 日志转发到容器 stdout/stderr，由 Docker json-file 驱动轮转（单文件 50m，最多 5 个）。
- `/data` 权限：镜像内 `/data` 属 `10001:10001`；使用命名卷时自动继承。若改成宿主机 bind mount，请确保宿主目录对 UID/GID 10001 可写。
