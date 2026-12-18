<div align="center">

# Heart

### 记忆增强 AI 编排网关

**让原始 Prompt 经过记忆、增强与质量门禁，再抵达模型。**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![Local-first](https://img.shields.io/badge/Local--first-SQLite%20%2B%20Mock-16A34A)
![Status](https://img.shields.io/badge/Status-V7--1-2563EB)

[快速开始](#快速开始) · [能力地图](#能力地图) · [仓库结构](#仓库结构) · [文档导航](#文档导航)

</div>

---

**Heart** 位于创作端与上游模型之间：向上承接生成与视频拆解请求，向内完成记忆召回、Prompt 增强、产品 Harness、质量与安全门禁，向下通过可替换的 Provider 适配模型能力。

- **Local-first**：默认 `local` 配置使用 SQLite + Mock Provider + 本地向量/对象存储，不配置密钥、不访问外网也能一键运行。
- **Memory-native**：记忆不是被动存档，而是贯穿召回、注入、写入准入、隔离候选、反馈、版本更新与遗忘的主动服务。
- **Spec-driven**：行为以 OpenSpec 为真相源，接口以合约为边界；每次变更都有测试与验收记录。

## 架构一览

```mermaid
flowchart LR
  C["创作端 / 调用方"] -->|"/api/v1/*"| GW["memory-gateway<br/>FastAPI"]

  subgraph CORE["记忆增强编排核心"]
    ORCH["生成编排 / 任务引擎"]
    PE["Prompt 解析 → 增强 → 记忆注入<br/>→ Harness → 校验"]
    MEM["记忆服务"]
    VD["视频反复拆解"]
    QG["质量门禁 / 去重"]
    RT["模型路由 / Provider Adapter"]
    EV["事件 / Webhook / 审计"]
    ORCH --> PE
    ORCH --> MEM
    ORCH --> VD
    ORCH --> QG
    ORCH --> EV
    PE --> RT
    QG --> RT
    MEM --> QG
    VD --> MEM
  end

  GW --> ORCH
  RT --> UP["上游 AI 供应商<br/>豆包 · Seedance · Mock"]
  MEM --> STORE[("SQLite / PostgreSQL + pgvector<br/>本地对象存储 / S3")]
  VD --> STORE
```

> 依赖方向固定为 `api → application → domain ← infrastructure`，`memory-gateway/app/container.py` 是唯一组合根。`ProviderRequest` 不包含 `raw_prompt` 且 `extra="forbid"`，原始 Prompt 不能绕过增强、Harness 与校验直达上游。

## 能力地图

| 能力域 | 核心能力 |
|:--|:--|
| **generation** | 生成主入口；强制 Prompt 增强与 Harness；质量门禁；幂等、重试与取消 |
| **prompt-harness** | Prompt 解析、增强、Harness 渲染与校验；版本化、灰度与回滚 |
| **memory-service** | 召回/注入、写入评估与准入、隔离候选、反馈、遗忘与血缘；时序与混合召回 |
| **video-decompose** | 可插拔拆解管线，递归/重跑，版本树与差异，取消竞态 |
| **dedup** | 文件、文本、片段与语义分层去重，人工复核与策略降级 |
| **quality-gate** | 多模态与跨模态质量门禁、FastGate/DeepJudge、失败模式、校准与影子评估 |
| **routing-provider** | 模型注册与路由、能力过滤、熔断、配额；Mock/豆包/Seedance 适配器 |
| **events-webhooks** | 事件总线、Webhook 签名投递、DLQ/replay、画布节点状态同步 |
| **security-compliance** | 租户隔离、RBAC、API Key、限流、KMS、注入/投毒守卫与合规检查 |
| **platform-governance** | 配置默认值、迁移、durable 任务队列、策略引擎，以及 `/health` `/metrics` `/alerts` |

## 快速开始

### 本地运行（默认 local/mock）

需要 **Python 3.11+**，无需数据库、API Key 或外网。

```powershell
cd memory-gateway
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

打开 <http://127.0.0.1:8000/docs> 查看 Swagger，或访问：

| 入口 | 地址 |
|---|---|
| Swagger / OpenAPI | <http://127.0.0.1:8000/docs> |
| 健康检查 | <http://127.0.0.1:8000/health> |
| 指标 | <http://127.0.0.1:8000/metrics> |
| Prometheus 文本指标 | <http://127.0.0.1:8000/metrics?format=prometheus> |
| 告警快照 | <http://127.0.0.1:8000/alerts> |

> 默认 `MEMORY_GATEWAY_PROFILE=local`：SQLite + Mock Provider + 本地向量/对象存储。切换生产前先运行 `scripts/production_preflight.py`；真实后端缺失或失败时显式标记 `degraded`，不会伪造成功。

### Docker（可选）

```powershell
cd memory-gateway
docker compose up --build
# 打开 http://127.0.0.1:18080/docs
```

### 验证门禁

```powershell
cd memory-gateway
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\demo_flows.py
```

最新 V7-1 验收记录见 [v7-real-ai-adapters.md](memory-gateway/docs/v7-real-ai-adapters.md)。

## 仓库结构

```text
.
├── memory-gateway/     # FastAPI 网关、配置、迁移与测试（当前实现主体）
│   ├── app/            # api / application / domain / infrastructure 四层边界
│   ├── configs/        # Harness、模型注册、版本化策略、失败模式
│   ├── docs/           # 架构、契约、设计与验收记录
│   ├── migrations/     # PostgreSQL 001–012 增量迁移
│   ├── scripts/        # demo、迁移、preflight、容量探针
│   └── tests/          # unit / contract / integration / e2e
├── openspec/           # 行为规范（真相源）与变更记录
├── docs/               # 工程标准
└── README.md           # 仓库首页
```

## 文档导航

| 想了解什么 | 入口 |
|---|---|
| 启动、Demo、API 示例与完整使用说明 | [memory-gateway/README.md](memory-gateway/README.md) |
| 总体架构、模块职责与选型 | [architecture-overview.md](memory-gateway/docs/architecture-overview.md) |
| API、字段与组件契约 | [v1-contracts.md](memory-gateway/docs/v1-contracts.md) |
| 行为真相源与规格索引 | [openspec/specs/README.md](openspec/specs/README.md) |
| 工程标准与验收门禁 | [docs/engineering-standards.md](docs/engineering-standards.md) |
| 配置项默认值 | [.env.example](memory-gateway/.env.example) |
| 变更记录 | [openspec/changes/README.md](openspec/changes/README.md) |
| V7-1 真实 AI 节点适配器 | [v7-real-ai-adapters.md](memory-gateway/docs/v7-real-ai-adapters.md) |

## 当前状态与边界

- 当前实现已从 V1 最小闭环演进至 **V7-1**：包含可观测告警、durable 持久任务队列、数据治理，以及豆包视觉描述/摘要/向量等真实适配器（默认仍为 mock）。
- 真实模型适配器已通过 `httpx.MockTransport` 契约测试；尚未使用真实 API Key 做联网验收。真实配置只通过环境变量或 Secret Manager 注入。
- `aid-studio` 的最小接入目前是规范中的规划占位，**尚未接线**，不属于本仓库的现有实现。
- 开发新行为时先走 OpenSpec 变更流程：`explore → propose → review → apply → verify → archive`，并运行 `pytest -q` 与 `scripts/demo_flows.py` 门禁。

---

<p align="center"><sub>Heart · Memory-enhanced AI orchestration gateway</sub></p>
