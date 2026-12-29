# Repository Instructions

## Scope

These instructions apply to the entire Heart repository. A more specific AGENTS.md in a nested directory takes precedence for that part of the tree.

## Project

- Project name and service identifier: Heart (`heart`).
- Stack: Python >=3.11, FastAPI, Uvicorn, Pydantic v2, httpx, and pytest. Optional backends use PostgreSQL/psycopg, Redis, S3 via boto3, the OpenAI SDK, and PyAV/numpy/Pillow/pdqhash.
- Admin console stack: UmiJS 4, React 18, Ant Design 5, and TypeScript under `admin/`.
- Version: `0.1.0`, declared in `pyproject.toml`. Do not hardcode a separate version in an individual module.
- Heart is the single FastAPI orchestration gateway at the repository root. It owns prompt parsing/enhancement, memory, harness rendering, model routing, provider adaptation, quality gates, governance, media flows and response post-processing. RightHand is the business layer and calls Heart over HTTP.
- The repository contains the FastAPI backend at the repository root and the UmiJS admin console in `admin/`. Do not add additional frontend applications, deployment directories, or a root README/changelog/LICENSE without explicit user approval.

### Layout and dependency direction

| Path | Responsibility |
| --- | --- |
| `app/api` | FastAPI routes, request binding, authentication middleware and HTTP error boundary |
| `app/capabilities` | Application use cases: generation, governance, media, memory, evaluation, security |
| `app/core` | `create_app`, the single composition root in `container.py`, settings, observability, worker entry points |
| `app/domain` | Pydantic domain models, enums, errors, policies and ports; framework-independent |
| `app/infrastructure` | Persistence, storage, vector, cache, provider adapters, media and quality adapters |
| `configs/models`, `configs/harness`, `configs/policies`, `configs/quality` | Runtime JSON configuration |
| `migrations` | PostgreSQL SQL migrations; SQLite schema lives in `app/infrastructure/persistence/database.py` |
| `scripts` | Operational, migration, preflight and demo scripts |
| `tests` | pytest contract, unit, integration and end-to-end tests |
| `admin` | UmiJS admin console; independent Node.js project, not part of the Python package |

The executable architecture tests in `tests/unit/test_architecture.py` enforce these rules:

- `app.domain` must not import FastAPI, SQLAlchemy, httpx, mem0, PyAV, `app.capabilities`, `app.infrastructure` or `app.api`.
- `app.capabilities` must not import `app.infrastructure` or `app.api`.
- `app.infrastructure` must not import `app.capabilities` or `app.api`.
- `app.api` must not import `app.infrastructure`.

Dependencies point inward through the ports in `app/domain/ports`. `app/core/container.py` is the only composition root and the only place that wires concrete infrastructure. Put business branches in capabilities services, not in routers or infrastructure adapters.

### Startup and runtime

- App factory: `create_app(settings)` in `app/core/main.py`. The default ASGI entrypoint is `app.core.main:app`.
- Composition root: `build_container(settings)` in `app/core/container.py`.
- Settings: `Settings.from_env()` in `app/core/config/settings.py`. Environment names use the `MEMORY_GATEWAY_` prefix (examples: `MEMORY_GATEWAY_PROFILE`, `MEMORY_GATEWAY_DB_PATH`, `MEMORY_GATEWAY_DB_URL`, `MEMORY_GATEWAY_SERVICE_TOKEN`). Use `.env.example` as the template; never commit real secrets.
- Local defaults: profile `local`, SQLite, local vector/object storage, mock providers and the synchronous task engine. Production profile runs the preflight in `app/core/config/preflight.py`; do not bypass or weaken it.
- Service-to-service authentication uses `MEMORY_GATEWAY_SERVICE_TOKEN` via `Authorization: Bearer <token>` or `X-API-Key`. RightHand's `RIGHT_HAND_HEART_SERVICE_TOKEN` must equal it. The token has the service role and cannot access admin configuration routes.
- Ordinary sessions use the BrainID OIDC flow in `app/core/brainid_oidc.py`; do not add a local password login.
- `app/api/security_middleware.py` owns authentication and the admin configuration gate. Protected routes must keep explicit authorization.
- Task engines include the synchronous default and durable/queue worker modes (`app/core/worker.py`). Background work must persist terminal state or failure details in the existing task model.

### Model registry and provider execution

- Heart is the single authority for model capabilities, parameter schemas, protocol bindings and harness profiles. RightHand reads `GET /api/v1/models/registry`; do not reintroduce model capability storage in RightHand.
- The model catalog is TokenHub-only: public models live in `configs/models/registry.tokenhub.<vendor>.json`, and whitelist custom models live in `configs/models/registry.tokenhub.custom-model.json`. Do not reintroduce legacy vendor registries.
- The loader merges every `configs/models/registry*.json`. Entries expose `capability_definitions` with camelCase nested fields. Each enabled capability needs exactly one enabled default capability and each enabled capability needs exactly one default binding.
- Harness profiles live in `configs/harness/harness.tokenhub.json`; every active model references a valid `harness_product`.
- `app/infrastructure/providers/tokenhub_adapter.py` builds API bodies from the selected capability definition and binding. Async bindings carry `taskQuerySuffix`, `taskQueryMethod` and (when needed) `taskQueryBodyTemplate`; polling uses the `MEMORY_GATEWAY_TOKENHUB_POLL_*` settings.
- Related cross-service contract: `GenerationTaskRequest` carries `capability_code`, `binding_code` and `parameters`. Keep this contract in sync with RightHand's `HeartOrchestrationService`.
- If you change a route, request model, definition field or response shape, update affected contract tests under `tests/contract` and `tests/integration`.

### Data and storage

- Use the existing persistence factories and `DatabasePort`. SQLite is the local default; PostgreSQL is the production backend. Do not add a second ORM or database client.
- Use parameterized SQL only. Do not concatenate request input into SQL, URLs, commands or dynamic code.
- PostgreSQL migrations live in `migrations/*.sql` and are run by `scripts/migrate_postgres.py`. SQLite uses `Database.init_schema()` in `app/infrastructure/persistence/database.py`; keep both paths compatible when changing schema.
- Reuse the existing cache, vector, object-store and task queue adapters. Keep cache keys explicit and set a TTL; never treat a cache as the only durable copy.
- Policy/config JSON is loaded from `configs/`; do not silently bypass policy or moderation gates.
- Never commit local data (`data/`), temporary databases, `__pycache__`, `.pytest_cache`, virtual environments or credentials.

## Build and verification

- Python requirement: 3.11 or newer.
- Install the project with the relevant optional extras and test dependency when needed, for example:

    python -m pip install -e ".[v2_3,v2_4,media]" pytest

- Full verification command from the repository root:

    python -m pytest -q

- Admin console verification, from `admin/`:

    npm install
    npm run typecheck
    npm run build

  `npm run dev` serves `http://127.0.0.1:8001` and proxies `/api` and `/auth` to `http://127.0.0.1:8000`.
- Frontend changes are not covered by pytest; run the admin `typecheck` and `build` commands above.
- Focused test runs (for example `python -m pytest -q tests/unit/test_tokenhub_provider_adapter.py`) are useful during development but do not replace the full suite before handoff.
- Optional backend tests may be skipped when their optional dependencies or credentials are absent. Report skips accurately; never report an unexecuted check as passing.
- There is no configured repository-wide formatter or linter. Match the surrounding Python style and do not reformat unrelated files.
- Do not commit generated caches, data files, logs, build artifacts, local configuration or secrets.

## Rule loading

Read the applicable rule files before changing files:

- `.agents/rules/code-style.md` before writing or changing source code.
- `.agents/rules/dependencies.md` before adding, replacing or removing dependencies.
- `.agents/rules/defensive-programming.md` before writing or changing production or test code.
- `.agents/rules/security.md` before any security-related change.
- `.agents/rules/authentication-session.md` before changing authentication, sessions, permissions or public routes.
- `.agents/rules/encryption.md` before changing KMS, encryption, signing, digests, keys or certificates.
- `.agents/rules/web.md` before changing HTTP endpoints, request types or response types.
- `.agents/rules/api-routing.md` before changing API paths, callback URLs or generated URLs.
- `.agents/rules/database.md` before changing tables, columns, persistence, transactions, caches or data contracts.
- `.agents/rules/error-handling.md` before changing exception handling or error responses.
- `.agents/rules/testing.md` before adding or modifying tests or handing off a change.
- `.agents/rules/comment.md` before adding, modifying or reviewing comments.
- `.agents/rules/logging.md` before adding or modifying logging.
- `.agents/rules/commit.md` before staging or committing.
- `.agents/rules/pull-request.md` before preparing a pull request.

These rules are mandatory for the relevant changes. Follow both this file and the rules; actual repository conventions take precedence over generic style preferences.

## Workflow

- Inspect existing code, configuration, callers and tests before adding abstractions or dependencies. Keep changes scoped; do not reformat or refactor unrelated code.
- Follow the layering and dependency direction above. Do not put persistence or provider calls in routers or in `app.domain`.
- When changing endpoints, authentication, databases or runtime configuration, state the impact on callers, stored data and deployment.
- After changing code or resources, run the full verification command and report completion only when it passes. If verification cannot run, explain why; do not report unverified work as passing.
- Use `.agents/skills/review/SKILL.md` for code reviews. Use `.agents/skills/commit/SKILL.md` only when the user explicitly asks to commit.
- Make one coherent change per commit using Conventional Commits. Do not push, create a PR, rewrite history, or commit unless the user explicitly requests it.
