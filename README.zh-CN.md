<h1 align="center">Heart</h1>

<p align="center">
  <strong>让原始 Prompt 经过记忆、增强与质量门禁，再抵达模型。</strong>
</p>

<p align="center">
  Prompt 增强、主动记忆、递归视频拆解与质量门禁，汇聚于一个网关。<br>
  Heart 是自托管、本地优先的 AI 编排后台。
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI 0.115+" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white">
  <img alt="Local-first: SQLite and Mock" src="https://img.shields.io/badge/Local--first-SQLite%20%2B%20Mock-16A34A">
  <img alt="Status: V7-1" src="https://img.shields.io/badge/Status-V7--1-2563EB">
</p>

<p align="center">
  <a href="README.md">English</a> · <a href="README.zh-CN.md"><strong>简体中文</strong></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#架构">架构</a> ·
  <a href="#核心能力">核心能力</a> ·
  <a href="#仓库结构">仓库结构</a> ·
  <a href="#构建与测试">构建与测试</a> ·
  <a href="#文档">文档</a> ·
  <a href="#当前状态与范围">当前状态与范围</a> ·
  <a href="#许可证">许可证</a>
</p>

## Heart 是什么

Heart 是一个记忆增强的 AI 编排后台。它位于创作侧与上游 AI 模型之间，通过统一的 HTTP API 提供 Prompt 增强、主动记忆召回与注入、递归视频拆解、模型路由、多模态质量门禁与治理能力。

默认情况下，Heart 使用 SQLite、本地向量存储与本地对象存储，以及 Mock Provider 在本地运行。可选适配器支持 PostgreSQL + pgvector、Qdrant、Redis、S3 兼容存储、豆包和 Seedance。当前实现是仓库根目录下的单个 FastAPI 服务，遵循 `api → capabilities → domain ← infrastructure` 的依赖方向，并只通过 `app/core/container.py` 这一组合根装配依赖。

## 核心能力

- **Prompt 增强与产品 Harness。** 每次生成都会经过解析、增强、记忆注入、由当前 Harness 渲染、校验，再映射为 Provider 请求。`ProviderRequest` 不包含 `raw_prompt` 字段，并设置 `extra="forbid"`。
- **主动记忆。** 覆盖混合召回与重排、记忆注入、写入评估与准入、隔离与晋升、反馈、版本化更新、遗忘及血缘。Prompt、Harness 与系统内容不能作为用户记忆回写。
- **递归视频拆解。** 可插拔管线覆盖预处理、场景切分、关键帧、OCR、视觉描述、ASR、摘要、Embedding，以及递归或增量重跑，并支持版本树、差异与取消。
- **分层去重与质量门禁。** SHA-256、proven-audit 视频指纹、文本相似度与向量语义共同生成可复核的 `dedup_relation` 记录。FastGate 默认运行，可选的 DeepJudge 提供更深入的评估，失败模式会映射到重试或人工复核动作。
- **路由、任务与治理。** 模型注册表、能力路由、熔断、配额、同步/队列/durable 任务引擎、幂等、回调、事件、签名 Webhook 与 DLQ、限流、策略版本、合规守卫、审计、指标与告警。Heart 不包含 billing / 计费、租户 RBAC 或 API Key 管理，也不提供注册和本地登录。完整 AI 编排 API 面向 RightHand 业务调用方：普通用户只在 RightHand 登录一次，由 RightHand 用 service token 调 Heart；Heart 的 BrainID OIDC 登录只给配置后台管理员，要求 `usertype=admin`。
- **本地优先、可替换。** 默认 local 配置使用 SQLite、本地向量与对象存储以及 Mock 适配器。配置的可选后端不可用时，网关会记录受支持的回退，并在健康检查与指标中标记 `degraded`，不会假装成功。

## 架构

```text
普通业务调用者（BrainID 用户 / RightHand service token） · 配置后台管理员（BrainID OIDC，usertype=admin）
   │
   ▼ HTTP /api/v1/*, /health, /metrics
┌─────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ Heart：记忆增强 AI 编排网关（中间框架层）                                                              │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ 接入与安全网关          │ │ Prompt 增强 + Harness   │ │ 模型路由 + 上游适配     │ │ 任务 + 事件引擎         │ │
│ │ BrainID OIDC · 管理员   │ │ 解析 → 增强 →           │ │ 注册表 · 配额           │ │ 队列 · Worker           │ │
│ │ 会话 · service token    │ │ 记忆注入 → 校验         │ │ 熔断器                  │ │ 回调 · Webhook          │ │
│ │ 注入检测                │ │ Harness → 映射请求      │ │ 回退 · Mock             │ │ DLQ · 重试              │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
│              └───────────────────────────┴─────────────┬─────────────┴───────────────────────────┘              │
│                                                        ▼                                                        │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ 记忆服务                │ │ 视频拆解管线            │ │ 治理 + 分层去重         │ │ 多模态质量与安全        │ │
│ │ 混合召回 · 重排         │ │ 预处理 → 场景           │ │ 清洗 · 脱敏 · 评分      │ │ FastGate · DeepJudge    │ │
│ │ 写入评估 · 反馈         │ │ 关键帧 → OCR/ASR        │ │ proven-audit · SHA-256  │ │ 跨模态校验              │ │
│ │ 时序 · 隔离候选         │ │ 描述 → 摘要             │ │ 文本 · 语义去重         │ │ 复核 · 重试             │ │
│ │ 防污染守卫              │ │ Embedding → 递归        │ │ 人工复核                │ │ 合规 · 水印             │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
│              └───────────────────────────┴─────────────┬─────────────┴───────────────────────────┘              │
│                                                        ▼                                                        │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ 策略 + 评估             │ │ 冷热分层 · 多模态 KG    │ │ 可观测 + 审计           │ │ 合规 + 扫描             │ │
│ │ 版本 · dry-run          │ │ 热 · 冷 · 归档          │ │ 健康 · 指标             │ │ 删除 · 保留             │ │
│ │ 离线回归                │ │ 实体 · 关系             │ │ 告警 · 追踪             │ │ SSRF · 病毒扫描         │ │
│ │ 影子评估                │ │ 本地图适配器            │ │ 审计 · 成本             │ │ 流式检查                │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
└──────────────┬───────────────────────────┬───────────────────────────┬───────────────────────────┬──────────────┘
               ▼                           ▼                           ▼                           ▼
┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐
│ PostgreSQL + pgvector   │ │ Redis                   │ │ 对象 + 记忆存储         │ │ 上游 AI 供应商          │
│ 元数据 · 血缘           │ │ 缓存 · 限流             │ │ Local · MinIO · S3      │ │ 豆包 LLM · Seedance     │
│ 向量 · 审计             │ │ 幂等 · 队列             │ │ 视频 · 帧 · 音频        │ │ 其他模型 / API          │
│ 默认本地：SQLite        │ │ 工作记忆                │ │ 产物                    │ │ Mock 回退               │
└─────────────────────────┘ └─────────────────────────┘ └─────────────────────────┘ └─────────────────────────┘
```

Heart 是单个 FastAPI 服务；只有可选 durable 队列的 Worker（`python -m app.core.worker`）会作为独立进程运行。Heart 没有注册页和本地登录。普通用户只在 RightHand 登录，不需要登录 Heart；RightHand 通过 service token 调用完整 AI 编排 API。Heart 的 BrainID OIDC 登录只用于配置后台，且要求 `usertype=admin`。PostgreSQL/pgvector、Redis、MinIO/S3 和真实模型适配器都是可选项，而 `local` 配置使用 SQLite、本地向量和对象存储以及 Mock 适配器。可选后端不可用时会显式回退，并以 `degraded` 状态暴露。

依赖方向固定为 `api → capabilities → domain ← infrastructure`。`app/core/container.py` 负责选择并注入适配器。Provider 边界会拒绝原始 Prompt：`ProviderRequest` 不含 `raw_prompt` 字段，并设置 `extra="forbid"`。

## 仓库结构

| 路径 | 用途 |
| --- | --- |
| `app/api/` | FastAPI 路由、依赖与安全中间件 |
| `app/capabilities/` | generation / media / memory / governance 四个能力域 |
| `app/core/` | main、container、worker、config、observability 与组合根 |
| `app/domain/` | 共享领域模型、端口、策略与错误 |
| `app/infrastructure/` | 持久化、Provider 适配器、任务队列、缓存、存储与向量 |
| `configs/` | Harness 配置、模型注册表、版本化策略与失败模式库 |
| `migrations/` | PostgreSQL 迁移 001–013 |
| `scripts/` | Demo 流程、PostgreSQL 迁移、生产 preflight 与容量探针 |
| `tests/` | 单元、契约与集成测试；e2e 目录预留 |
| `deploy/` | Dockerfile 与 Docker Compose |
| `docs/` | 使用指南、架构、契约与工程设计文档 |
| `README.md` | 英文仓库首页 |
| `README.zh-CN.md` | 简体中文仓库首页 |
| `LICENSE` | Apache License 2.0 |

## 快速开始

### 本地运行（默认 local 配置）

环境要求：Python 3.11+。默认配置无需 PostgreSQL、Redis 或上游凭据。本地默认关闭鉴权（使用本地管理员身份）；对外提供服务时开启 BrainID OIDC。

```bash
python -m venv .venv
source .venv/bin/activate    # Windows（PowerShell）：.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.core.main:app --reload --port 8000
```

打开 <http://127.0.0.1:8000/docs> 查看 Swagger UI，或使用以下入口：

| 入口 | 地址 |
| --- | --- |
| API 文档 / OpenAPI | <http://127.0.0.1:8000/docs> |
| 健康检查 | <http://127.0.0.1:8000/health> |
| 指标（JSON） | <http://127.0.0.1:8000/metrics> |
| Prometheus 文本指标 | <http://127.0.0.1:8000/metrics?format=prometheus> |
| 告警快照 | <http://127.0.0.1:8000/alerts> |

本地数据写入 `data/`，该目录已被 Git 忽略。

### 使用 Docker Compose 运行

```bash
docker compose -f deploy/docker-compose.yml up --build
```

Compose 会在 <http://127.0.0.1:18080> 发布网关，并将本地 SQLite、向量与对象数据保存在命名卷中。访问上面的入口时请使用 `18080` 端口。

## 配置

配置项从 `MEMORY_GATEWAY_*`、`BRAINID_OIDC_*` 与 `HEART_*` 环境变量读取。完整列表和默认值见 [.env.example](.env.example) 与 `app/core/config/settings.py`。

### BrainID OIDC 登录与配置后台权限

Heart 没有注册、登录页或本地账号。设置 `MEMORY_GATEWAY_AUTH_ENABLED=true` 后：

- `GET /auth/brainid/login` 跳转到 BrainID OIDC 登录页；回调地址为 `GET /auth/brainid/callback`；
- 回调读取 userinfo 的 `usertype`（兼容 `user_type`），只有 `admin` 会被允许登录配置后台；
- 成功后写入签名会话（HttpOnly Cookie：`heart_admin_session`）；
- **完整 AI 编排 API**（生成、视频拆解、记忆、任务、质量复核、知识图谱、上游转接等）由 RightHand 的 service token 调用，不需要 Heart 的管理员登录；普通用户不需要再登录一次 Heart；
- **配置后台 API**（Harness、策略、评估/校准、合规、存储治理、事件/Webhook、provider/quota 管理等）要求会话的 `usertype=admin`，否则返回 `403 admin_required`；
- RightHand 的普通用户由 RightHand 完成 BrainID 登录和业务鉴权，然后由 RightHand 用 `MEMORY_GATEWAY_SERVICE_TOKEN` 调 Heart。service token 是业务调用凭据，不是管理员身份，不能访问配置后台。

配置 `BRAINID_OIDC_ISSUER`、`BRAINID_OIDC_CLIENT_ID`、`BRAINID_OIDC_CLIENT_SECRET`、`BRAINID_OIDC_REDIRECT_URI`，并设置 `HEART_ADMIN_SESSION_SECRET`。

<details>
<summary>核心环境变量</summary>

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MEMORY_GATEWAY_PROFILE` | `local` | 本地 / Mock 默认值；`production` 或 `prod` 会在启动前运行 fail-closed preflight。 |
| `MEMORY_GATEWAY_VECTOR_BACKEND` | `sqlite` | `sqlite`、`json`、`pgvector` 或 `qdrant`。 |
| `MEMORY_GATEWAY_DB_URL` | 空 | 启用数据库后端时使用的 PostgreSQL 连接串。 |
| `MEMORY_GATEWAY_MEMORY_BACKEND` | `local` | `local` 或可选的 `mem0`。 |
| `MEMORY_GATEWAY_OBJECT_STORE` | `local` | `local`、`minio` 或 `s3`。 |
| `MEMORY_GATEWAY_TASK_ENGINE` | `synchronous` | `synchronous`、`queue`（进程内）或 `durable`（数据库租约队列，可选择独立 Worker）。 |
| `MEMORY_GATEWAY_PROVIDER` | `mock` | 生成时使用的 Provider；真实适配器需要显式配置。 |

</details>

`local` 配置不需要任何外部服务。使用 `MEMORY_GATEWAY_PROFILE=production`（或 `prod`）对外提供服务前，请配置所需的后端、密钥和安全开关，然后运行：

```bash
python scripts/production_preflight.py
```

preflight 采用 fail-closed 语义：只要存在阻塞项，网关会在初始化数据库之前拒绝启动。PostgreSQL 场景请用 `pip install -e ".[v2_3]"` 安装可选依赖，设置 `MEMORY_GATEWAY_DB_URL`，再通过 `python scripts/migrate_postgres.py` 应用编号迁移。durable 队列请设置 `MEMORY_GATEWAY_TASK_ENGINE=durable`，并在需要独立 Worker 时与 API 一起运行 `python -m app.core.worker`。

凭据只应放在环境变量或密钥管理器中，不要提交到仓库。

### RightHand 集成（Heart 完整 AI 编排）

RightHand 保留业务鉴权、模型 SKU、业务任务、资产与计费；`invocationMode=HEART` 的模型提交现在走 Heart 的 `POST /api/v1/generation/tasks`，由 Heart 执行 Prompt 解析/增强、记忆召回与注入、Harness、Prompt 校验、模型路由、Provider 调用、质量门禁与响应后处理。服务间调用设置 `MEMORY_GATEWAY_SERVICE_TOKEN`（`Authorization: Bearer <token>` 或 `X-API-Key: <token>`）；service token 是业务调用凭据，不能访问配置后台。旧的 `/api/v1/upstream/{route_key}` 仅保留为兼容转接能力，不再是 RightHand 模型调用的主路径。

模型注册表按厂商拆分为 `configs/models/registry.<vendor>.json`（例如 `registry.qwen.json`、`registry.minimax.json`），加载器合并全部 `registry*.json`。条目使用 `modality`、`task` 与 `availability`（`always_on` / `on_demand`）标记用途；首批覆盖 Qwen/Wan/HappyWan、MiniMax、Kling、字节跳动/火山引擎（Seedance 2.5/2.0 视频与 Seedream 图片统一标记 `vendor: "volcengine"`）、Tencent（Hy/WAND）、DeepSeek 与 Zhipu GLM。`provider` 只是技术适配器键（例如 `doubao`、`seedance`、`seedream`），模型归属由 `vendor` 表示。Harness 同样按厂商拆分为 `configs/harness/harness.<vendor>.json`，用 `profiles[].product` 选择；显式模型路由优先使用该条目的 `harness_product`（例如火山引擎视频路由使用 `seedance.video`）。`seedance_mock` 只保留为本地/测试兼容兜底，不再注册任何 mock 模型。 2026-12-20 通过 `thcli` 导入腾讯 TokenHub 全部 171 个模型（22 个厂商），按厂商拆分为 `configs/models/registry.tokenhub.<vendor>.json`，原聚合的 `registry.tencent.json` 已移除。156 个为 active，15 个 TokenHub discontinued 模型为 disabled。每个模型都有英文 `capability_definitions` 与参数：71 个使用 `thcli +gen apis` 的真实接口参数，其余使用按 ModelType/Tags 生成的模板。原厂商路由全部继续保留。TokenHub 的 base_url 默认使用官方地址，可自行覆盖。详见 `docs/tokenhub-model-selection.md`。

模型条目还可携带 `capability_definitions`（camelCase，完整字段见 `docs/gateway-guide.md`）。它是 RightHand 模型能力、参数表单、协议绑定和参数映射的唯一权威来源；Heart 路由也从同一份注册表读取约束。余额、报价和计费执行仍归 RightHand，随能力绑定保存的计费元数据只是配置透传，Heart 不执行计费。从 RightHand 原 `model/audio` 目录迁移来的音频模型能力模板按厂商拆入现有的 `configs/models/registry.<vendor>.json` 体系（例如 `registry.mureka.json`、`registry.elevenlabs.json`、`registry.minimax.json`、`registry.seed.json`、 `registry.sonilo.json`），以 `status: disabled` 的注册表条目存在，不再有合并的 `registry.audio.json`；RightHand 运行时从 Heart 读取这些模板，只保留供应商协议 Schema、错误映射和厂商元数据。

迁移存量 RightHand 数据时，安装可选 PostgreSQL 依赖并运行目录转换脚本：

```bash
pip install -e ".[v2_3]"
python scripts/migrate_right_hand_model_catalog.py --dsn "$RIGHT_HAND_DATABASE_DSN" --dry-run
python scripts/migrate_right_hand_model_catalog.py --dsn "$RIGHT_HAND_DATABASE_DSN"
```

脚本读取旧模型、能力定义、协议绑定表，把 `capability_definitions` 合并写入对应的 `configs/models/registry*.json`。它按 `route_key` 合并，保留已有注册表条目的 `upstream`、`priority` 等字段；已有非空定义默认拒绝覆盖，确认后传 `--replace-definitions`。没有结构化能力行时，会把旧 `capability_json` 转成一条定义。检查生成结果并重启 Heart 生效；新路由若缺少 `upstream`，还需要单独配置上游。

模型条目的 `upstream` 可配置 `base_url` 或 `base_url_env`（指向环境变量）、`api_key_env`，以及可选的 `auth_header`（默认 `Authorization`）、`auth_prefix`（默认 `Bearer `）、`auth_query_param`、`extra_headers` 与 `timeout_seconds`。只保存环境变量名，不把密钥写进 JSON：

```json
{
  "provider": "seedance",
  "vendor": "volcengine",
  "model_name": "doubao-seedance-2-5-260628",
  "route_key": "volcengine:doubao-seedance-2-5-260628",
  "harness_product": "seedance.video",
  "upstream": {
    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
    "api_key_env": "SEEDANCE_API_KEY",
    "auth_header": "Authorization",
    "auth_prefix": "Bearer "
  }
}
```

Heart 提供 `/api/v1/upstream/{route_key}` 与 `/api/v1/upstream/{route_key}/{upstream_path}` 两个转发入口（GET/POST/PUT/PATCH/DELETE）。它保留方法、上游路径、查询串、请求体和普通请求头，使用对应 `route_key` 的上游凭据覆盖认证头，并丢弃服务身份头与 middleware 添加的 tenant/user 查询参数；上游状态码、响应头与流式响应体会原样返回。`route_key` 取优先级最高的 active 且配置了 `upstream` 的模型条目；未知 route_key 返回 404，无 upstream 配置或缺少上游密钥环境变量返回 503。RightHand 的主路径是 `/api/v1/generation/tasks`；`/api/v1/upstream/{route_key}` 仅保留为显式兼容转接。

## 构建与测试

```bash
python -m pytest -q
python scripts/demo_flows.py
```

`pytest` 覆盖单元、契约和集成测试。`tests/unit/test_architecture.py` 会强制校验 Python 分层边界，`scripts/demo_flows.py` 会跑通本地 / Mock 的生成、记忆、视频与治理流程。最新 V7-1 验收记录见 [v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md)。

## 文档

| 想了解什么 | 入口 |
| --- | --- |
| 启动、Demo、API 示例与完整使用说明 | [docs/gateway-guide.md](docs/gateway-guide.md) |
| 总体架构、模块职责与设计选型 | [architecture-overview.md](docs/architecture-overview.md) |
| API、字段与组件契约 | [v1-contracts.md](docs/v1-contracts.md) |
| 工程标准与质量门禁 | [docs/engineering-standards.md](docs/engineering-standards.md) |
| 配置项默认值 | [.env.example](.env.example) |
| V7-1 真实 AI 节点适配器 | [v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md) |

## 当前状态与范围

- 实现已从 V1 基线演进到 **V7-1**：durable 任务队列、告警、数据治理，以及豆包视觉描述、摘要与向量等真实适配器均已落地，默认仍使用 Mock。
- 真实模型适配器目前由 `httpx.MockTransport` 契约测试覆盖，尚未使用真实 Key 对线上 API 做联网验收；配置只通过环境变量或密钥管理器注入。
- 合并前请在仓库根目录运行 `python -m pytest -q` 与 `python scripts/demo_flows.py`。

## 参与贡献

修改行为前，请先阅读[工程标准](docs/engineering-standards.md)。行为变更需要同步契约、总体架构、两种语言的 README 与 `.env.example`，并运行上面的测试与 Demo 门禁。

## 安全

请私下联系仓库所有者报告安全问题，不要在公开 Issue 中披露利用细节。切勿提交凭据、Token、私钥或生产数据。

## 许可证

Copyright 2026 ParsonByte.

Heart 依据 [Apache License, Version 2.0](LICENSE) 授权。除非遵守许可证条款，否则不得使用本项目；完整许可证文本见 [LICENSE](LICENSE)。