<h1 align="center">Heart</h1>

<p align="center">
  <strong>Memory in every prompt. Guardrails on every result.</strong>
</p>

<p align="center">
  Prompt enrichment, active memory, recursive video decomposition, and quality gates in one gateway.<br>
  Heart is a self-hosted, local-first AI orchestration backoffice.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI 0.115+" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white">
  <img alt="Local-first: SQLite and Mock" src="https://img.shields.io/badge/Local--first-SQLite%20%2B%20Mock-16A34A">
  <img alt="Status: V7-1" src="https://img.shields.io/badge/Status-V7--1-2563EB">
</p>

<p align="center">
  <a href="README.md"><strong>English</strong></a> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#capabilities">Capabilities</a> ·
  <a href="#repository-layout">Repository layout</a> ·
  <a href="#build-and-test">Build and test</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#status-and-scope">Status and scope</a> ·
  <a href="#license">License</a>
</p>

## What is Heart

Heart is a memory-enhanced AI orchestration backoffice. It sits between creation clients and upstream AI models and handles prompt enrichment, active memory recall and injection, recursive video decomposition, provider routing, multimodal quality gates, and governance behind one HTTP API.

By default, Heart runs locally with SQLite, local vector and object storage, and the Mock provider. Optional adapters support PostgreSQL + pgvector, Qdrant, Redis, S3-compatible storage, Doubao, and Seedance. The implementation is a single FastAPI service at the repository root; it follows `api → capabilities → domain ← infrastructure`, with `app/core/container.py` as the only composition root.

## Capabilities

- **Prompt enhancement and product Harness.** Every generation is parsed, enhanced, memory-injected, rendered through the active Harness, validated, and mapped to a provider request. `ProviderRequest` has no `raw_prompt` field and uses `extra="forbid"`.
- **Active memory.** Hybrid recall and reranking, injection, write evaluation and admission, quarantine and promotion, feedback, versioned updates, forgetting, and lineage. Prompt, Harness, and system content cannot be written back as user memory.
- **Recursive video decomposition.** A pluggable pipeline goes from preprocessing and scene detection through keyframes, OCR, vision captioning, ASR, summarization, embedding, and recursive or incremental reruns, with version trees, diffs, and cancellation.
- **Layered deduplication and quality gates.** SHA-256, proven-audit video fingerprints, text similarity, and vector semantics produce reviewable `dedup_relation` records. FastGate runs by default, optional DeepJudge adds deeper evaluation, and failure modes map to retry or review actions.
- **Routing, tasks, and governance.** Model registry, capability routing, circuit breakers, quotas, sync/queue/durable task engines, idempotency, callbacks, events, signed webhooks and DLQ, rate limits, policy versions, compliance guards, audit, metrics, and alerts. Heart has no billing, tenant RBAC, API-key management, registration, or local login. The full AI orchestration API is for RightHand business callers: ordinary users sign in to RightHand only, and RightHand calls Heart with a service token. Heart’s BrainID OIDC login is only for the configuration backoffice and requires `usertype=admin`.
- **Local-first and replaceable.** The default local profile uses SQLite, local vector and object stores, and Mock adapters. When a configured optional backend is unavailable, the gateway records a supported fallback and reports `degraded` in health and metrics rather than pretending to succeed.

## Architecture

```text
Business caller (BrainID user / RightHand service token) · configuration admin (BrainID OIDC, usertype=admin)
   │
   ▼ HTTP /api/v1/*, /health, /metrics
┌─────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ Heart: memory-enhanced AI orchestration gateway                                                        │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ Access + security       │ │ Prompt + Harness        │ │ Routing + providers     │ │ Tasks + events          │ │
│ │ BrainID OIDC · admin    │ │ parse → enhance →       │ │ registry · quota        │ │ queue · worker          │ │
│ │ session · service token │ │ inject → validate →     │ │ circuit breaker         │ │ callbacks · webhooks    │ │
│ │ injection guards        │ │ Harness → map request   │ │ fallback · mock         │ │ DLQ · retries           │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
│              └───────────────────────────┴─────────────┬─────────────┴───────────────────────────┘              │
│                                                        ▼                                                        │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ Memory service          │ │ Video decomposition     │ │ Governance + dedup      │ │ Quality + safety        │ │
│ │ hybrid recall · rerank  │ │ preprocess → scenes     │ │ clean · redact · score  │ │ FastGate · DeepJudge    │ │
│ │ admission · feedback    │ │ keyframes → OCR/ASR     │ │ proven-audit · SHA-256  │ │ cross-modal checks      │ │
│ │ temporal · quarantine   │ │ caption → summary       │ │ text · semantic dedup   │ │ review · retry          │ │
│ │ anti-poison guard       │ │ embedding → recursive   │ │ review queue            │ │ compliance · watermark  │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
│              └───────────────────────────┴─────────────┬─────────────┴───────────────────────────┘              │
│                                                        ▼                                                        │
│                                                                                                                 │
│ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ │
│ │ Policy + evaluation     │ │ Tiering · multimodal KG │ │ Observability + audit   │ │ Compliance + scanning   │ │
│ │ versions · dry-run      │ │ hot · cold · archive    │ │ health · metrics        │ │ deletion · retention    │ │
│ │ offline regression      │ │ entities · relations    │ │ alerts · traces         │ │ SSRF · virus scan       │ │
│ │ shadow evaluation       │ │ graph adapter (local)   │ │ audit · cost            │ │ streaming checks        │ │
│ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ └────────────┬────────────┘ │
└──────────────┬───────────────────────────┬───────────────────────────┬───────────────────────────┬──────────────┘
               ▼                           ▼                           ▼                           ▼
┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐ ┌─────────────────────────┐
│ PostgreSQL + pgvector   │ │ Redis                   │ │ Object + memory store   │ │ Upstream AI providers   │
│ metadata · lineage      │ │ cache · rate limits     │ │ Local · MinIO · S3      │ │ Doubao LLM · Seedance   │
│ vectors · audit         │ │ idempotency · queue     │ │ video · frames · audio  │ │ other models / APIs     │
│ local default: SQLite   │ │ working memory          │ │ artifacts               │ │ mock fallback           │
└─────────────────────────┘ └─────────────────────────┘ └─────────────────────────┘ └─────────────────────────┘
```

Heart is a single FastAPI service; only the optional durable-queue worker (`python -m app.core.worker`) runs in a separate process. Heart has no registration page or local login; identity comes from BrainID OIDC. Ordinary users sign in to RightHand only; RightHand calls the full AI orchestration API with a service token. BrainID OIDC login at Heart is only for the configuration backoffice and requires `usertype=admin`. PostgreSQL/pgvector, Redis, MinIO/S3, and real model adapters are opt-in, while the `local` profile uses SQLite, local vector and object storage, and Mock adapters. Optional backends that are unavailable fall back explicitly and surface as `degraded`.

The dependency direction is fixed at `api → capabilities → domain ← infrastructure`. `app/core/container.py` selects and injects adapters. The provider boundary rejects raw prompts: `ProviderRequest` has no `raw_prompt` field and sets `extra="forbid"`.

## Repository layout

| Path | Purpose |
| --- | --- |
| `app/api/` | FastAPI routes, dependencies, and security middleware |
| `app/capabilities/` | generation / media / memory / governance capabilities |
| `app/core/` | main, container, worker, config, observability, and the composition root |
| `app/domain/` | Shared domain models, ports, policies, and errors |
| `app/infrastructure/` | Persistence, provider adapters, task queues, cache, storage, and vector |
| `configs/` | Harness profiles, model registry, versioned policies, and the failure-mode library |
| `migrations/` | PostgreSQL migrations 001–013 |
| `scripts/` | Demo flows, PostgreSQL migration, production preflight, and capacity probe |
| `tests/` | Unit, contract, and integration tests; the e2e directory is reserved |
| `deploy/` | Dockerfile and Docker Compose |
| `docs/` | Guides, architecture, contracts, and engineering documentation |
| `README.md` | Repository homepage |
| `README.zh-CN.md` | Simplified Chinese homepage |
| `LICENSE` | Apache License 2.0 |

## Quick start

### Run locally with the default local profile

Requirements: Python 3.11+. The default profile needs no PostgreSQL, Redis, or upstream credential. Local disables auth (one local admin identity); enable BrainID OIDC when exposing the service.

```bash
python -m venv .venv
source .venv/bin/activate    # Windows (PowerShell): .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.core.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000/docs> for Swagger UI, or use these endpoints:

| Endpoint | Address |
| --- | --- |
| API docs / OpenAPI | <http://127.0.0.1:8000/docs> |
| Health | <http://127.0.0.1:8000/health> |
| Metrics (JSON) | <http://127.0.0.1:8000/metrics> |
| Prometheus text metrics | <http://127.0.0.1:8000/metrics?format=prometheus> |
| Alert snapshot | <http://127.0.0.1:8000/alerts> |

Local data is written under `data/`, which is ignored by Git.

### Run with Docker Compose

```bash
docker compose -f deploy/docker-compose.yml up --build
```

The Compose stack publishes the gateway at <http://127.0.0.1:18080> and keeps its local SQLite, vector, and object data in a named volume. Use the same paths shown above on port `18080`.

## Configuration

Settings are read from `MEMORY_GATEWAY_*`, `BRAINID_OIDC_*`, and `HEART_*` environment variables. See [.env.example](.env.example) and `app/core/config/settings.py` for the full list and defaults.

### BrainID OIDC sign-in and configuration-backoffice access

Heart has no registration, sign-in page, or local accounts. With `MEMORY_GATEWAY_AUTH_ENABLED=true`:

- `GET /auth/brainid/login` redirects to the BrainID OIDC authorization endpoint; the callback is `GET /auth/brainid/callback`;
- the callback reads userinfo `usertype` (or `user_type`) and allows only `admin` to sign in to the configuration backoffice;
- on success it sets the signed HttpOnly `heart_admin_session` cookie;
- the **full AI orchestration API** (generation, video decomposition, memory, tasks, quality review, knowledge graph, upstream relay, etc.) is called with RightHand’s service token; ordinary users do not sign in to Heart separately;
- **configuration backoffice APIs** (Harness, policies, evaluation/calibration, compliance, storage tiering, events/webhooks, provider/quota management, etc.) require `usertype=admin`, otherwise the response is `403 admin_required`;
- RightHand normal users authenticate at RightHand; RightHand then calls Heart with `MEMORY_GATEWAY_SERVICE_TOKEN`. The service token is a business caller credential, not an administrator identity, and cannot access the configuration backoffice.

Configure `BRAINID_OIDC_ISSUER`, `BRAINID_OIDC_CLIENT_ID`, `BRAINID_OIDC_CLIENT_SECRET`, `BRAINID_OIDC_REDIRECT_URI`, and `HEART_ADMIN_SESSION_SECRET`.

<details>
<summary>Core environment variables</summary>

| Variable | Default | Purpose |
| --- | --- | --- |
| `MEMORY_GATEWAY_PROFILE` | `local` | Local/mock defaults; `production` or `prod` runs the fail-closed preflight before startup. |
| `MEMORY_GATEWAY_VECTOR_BACKEND` | `sqlite` | `sqlite`, `json`, `pgvector`, or `qdrant`. |
| `MEMORY_GATEWAY_DB_URL` | empty | PostgreSQL connection URL when a database-backed backend is enabled. |
| `MEMORY_GATEWAY_MEMORY_BACKEND` | `local` | `local` or optional `mem0`. |
| `MEMORY_GATEWAY_OBJECT_STORE` | `local` | `local`, `minio`, or `s3`. |
| `MEMORY_GATEWAY_TASK_ENGINE` | `synchronous` | `synchronous`, `queue` (in-process), or `durable` (database lease queue with an optional separate worker). |
| `MEMORY_GATEWAY_PROVIDER` | `mock` | Provider selected for generation; real adapters require explicit configuration. |

</details>

The `local` profile requires no external service. Before serving with `MEMORY_GATEWAY_PROFILE=production` (or `prod`), configure the required backends, secrets, and security switches, then run:

```bash
python scripts/production_preflight.py
```

The preflight is fail-closed: when blocking checks fail, the gateway refuses to start before the database is initialized. For PostgreSQL, install the optional dependencies with `pip install -e ".[v2_3]"`, set `MEMORY_GATEWAY_DB_URL`, and apply the numbered migrations with `python scripts/migrate_postgres.py`. For the durable queue, set `MEMORY_GATEWAY_TASK_ENGINE=durable` and run `python -m app.core.worker` alongside the API when a separate worker process is needed.

Keep credentials in environment variables or a secret manager, never in the repository.

### RightHand integration (Heart full AI orchestration)

RightHand keeps business authentication, model SKUs, business tasks, assets, and billing; models with `invocationMode=HEART` now submit to Heart `POST /api/v1/generation/tasks`. Heart executes prompt parsing/enhancement, memory recall and injection, Harness rendering, prompt validation, model routing, provider invocation, quality gates, and response post-processing. Service calls use `MEMORY_GATEWAY_SERVICE_TOKEN` (`Authorization: Bearer <token>` or `X-API-Key: <token>`); it is a business caller credential and cannot access the configuration backoffice. The old `/api/v1/upstream/{route_key}` remains only as a compatibility relay and is no longer RightHand’s main model path.

The model registry is split by vendor into `configs/models/registry.<vendor>.json` files (for example `registry.qwen.json` and `registry.minimax.json`); the loader merges every `registry*.json`. Entries use `modality`, `task`, and `availability` (`always_on` / `on_demand`) to describe their purpose. The initial set covers Qwen/Wan/HappyWan, MiniMax, Kling, Volcengine (Seedance 2.5/2.0 video and Seedream image, all with `vendor: "volcengine"`), Tencent (Hy/WAND), DeepSeek, and Zhipu GLM. `provider` is the technical adapter key (for example `doubao`, `seedance` or `seedream`); model ownership is carried by `vendor`. Harness configs are also split into `configs/harness/harness.<vendor>.json` files and selected by `profiles[].product`; an explicit model route uses that entry's `harness_product` (for example `volcengine` video routes use `seedance.video`). The legacy `seedance_mock` profile remains only as a local/test compatibility fallback and no mock model is registered. On 2026-12-20 the complete Tencent TokenHub catalog (171 models, 22 brands) was imported with `thcli` and split by vendor into `configs/models/registry.tokenhub.<vendor>.json`; the old aggregate `registry.tencent.json` is gone. 156 entries are active and 15 discontinued entries are disabled. Every model carries English capability definitions and parameters: 71 use the real parameter schemas from `thcli +gen apis`, and the rest use type/tag-derived templates. All remaining original vendor routes remain active. The TokenHub base_url defaults to the official endpoint and can be overridden. See `docs/tokenhub-model-selection.md`.

Each model entry may also carry `capability_definitions` (camelCase, see the contract in `docs/gateway-guide.md`). This is the authoritative capability, parameter-schema, protocol-binding and parameter-mapping source for RightHand; Heart routing also derives its limits from the same registry. Billing execution, balances, quotes and invoices remain in RightHand, while pricing metadata attached to a capability binding is carried through the definition. Audio model capability templates migrated from RightHand's former `model/audio` catalog are split by vendor into the normal `configs/models/registry.<vendor>.json` files (for example `registry.mureka.json`, `registry.elevenlabs.json`, `registry.minimax.json`, `registry.seed.json`, `registry.sonilo.json`) as disabled registry entries (`status: disabled`); there is no combined `registry.audio.json`. RightHand reads them from Heart and keeps only provider protocol schemas, error mappings and vendor metadata.

To migrate an existing RightHand database, install the optional PostgreSQL extra and run the catalog converter:

```bash
pip install -e ".[v2_3]"
python scripts/migrate_right_hand_model_catalog.py --dsn "$RIGHT_HAND_DATABASE_DSN" --dry-run
python scripts/migrate_right_hand_model_catalog.py --dsn "$RIGHT_HAND_DATABASE_DSN"
```

The converter reads the legacy model, capability and protocol-binding tables and writes `capability_definitions` into the matching `configs/models/registry*.json` files. It merges by `route_key`, preserves existing registry fields such as `upstream` and `priority`, and refuses to overwrite non-empty definitions unless `--replace-definitions` is supplied. It also converts the legacy `capability_json` into one definition when no structured capability rows exist. Restart Heart after reviewing the generated files; configure `upstream` separately when a newly created route does not have it yet.

A model entry's `upstream` can set `base_url` or `base_url_env` (an environment variable holding the base URL), `api_key_env`, and optional `auth_header` (default `Authorization`), `auth_prefix` (default `Bearer `), `auth_query_param`, `extra_headers`, and `timeout_seconds`. Store only environment variable names, never secrets:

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

Heart exposes `/api/v1/upstream/{route_key}` and `/api/v1/upstream/{route_key}/{upstream_path}` for GET/POST/PUT/PATCH/DELETE. It preserves the method, upstream path, query string, request body, and ordinary headers; replaces the authentication header with the route's upstream credential; strips internal service identity headers and middleware-added tenant/user query parameters; and returns the upstream status, headers, and streamed body. `route_key` resolves to the highest-priority active entry with an `upstream`; unknown route keys return 404, while an unconfigured upstream or missing credential environment variable returns 503. RightHand's primary model path is `/api/v1/generation/tasks`; `/api/v1/upstream/{route_key}` is retained only as an explicit compatibility relay.

## Build and test

```bash
python -m pytest -q
python scripts/demo_flows.py
```

`pytest` covers unit, contract, and integration tests. `tests/unit/test_architecture.py` enforces the Python layer boundaries, and `scripts/demo_flows.py` exercises the local/mock generation, memory, video, and governance flows. The latest V7-1 acceptance record is [v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md).

## Documentation

| What you need | Where to look |
| --- | --- |
| Startup, demos, API examples, and full usage | [docs/gateway-guide.md](docs/gateway-guide.md) |
| Overall architecture, modules, and design choices | [architecture-overview.md](docs/architecture-overview.md) |
| API, field, and component contracts | [v1-contracts.md](docs/v1-contracts.md) |
| Engineering standards and quality gates | [docs/engineering-standards.md](docs/engineering-standards.md) |
| Configuration defaults | [.env.example](.env.example) |
| V7-1 real AI node adapters | [v7-real-ai-adapters.md](docs/v7-real-ai-adapters.md) |

## Status and scope

- The implementation has evolved from the V1 baseline to **V7-1**: a durable task queue, alerting, data governance, and real Doubao vision-caption, summary, and embedding adapters are in place, with Mock still the default.
- The real model adapters are covered by `httpx.MockTransport` contract tests. They have not yet been verified against the live API with a real key; configuration is injected only through environment variables or a secret manager.
- Run `python -m pytest -q` and `python scripts/demo_flows.py` from the repository root before merging.

## Contributing

Read the [engineering standards](docs/engineering-standards.md) before changing behavior. Keep contracts, the architecture overview, both README files, and `.env.example` in sync with behavior changes, and run the test and demo gates above.

## Security

Report vulnerabilities privately to the repository owners; do not open a public issue with exploit details. Never commit credentials, tokens, private keys, or production data.

## License

Copyright 2026 ParsonByte.

Heart is licensed under the [Apache License, Version 2.0](LICENSE). You may not use this project except in compliance with the License. See [LICENSE](LICENSE) for the full text.