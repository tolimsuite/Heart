# API Routing Rules

These rules apply to HTTP paths, WebSocket/SSE addresses, callback URLs and generated URLs.

## Existing Contracts

- Public HTTP routes use the `/api/v1` prefix; service endpoints `/health`, `/metrics` and `/alerts` are direct paths. Do not invent a new version prefix, gateway rewrite, or unrequested alias.
- Paths, callback URLs and route identifiers are contracts. Before renaming or moving one, search route definitions, callers, middleware checks and contract tests, and describe the migration impact in the change notes.
- Keep existing provider callback paths (for example `/api/v1/provider-callbacks/*`) stable. They use their own signature verification path in the security middleware; do not make them anonymous without review.

## Path Design

- Use lowercase, short, resource-oriented path segments for new routes. Prefer nouns for resources and HTTP methods for operations. Do not mass-rewrite existing paths.
- Use query parameters for filtering, sorting and pagination. Do not encode filter state in path segments.
- Keep identifiers opaque. Do not expose local storage paths or secrets in URLs.
- Do not expose scheduled jobs, queue consumers, worker entry points, or operational scripts as anonymous HTTP endpoints.

## Ownership and Authentication

- Router definitions live under `app/api/v1/`; business logic belongs in `app/capabilities`.
- Authentication and the administrator configuration gate are implemented by `app/api/security_middleware.py`. Do not bypass them with a broad wildcard exception.
- The `/api/v1/models/registry` read endpoint is available to ordinary authenticated users; configuration/admin endpoints need the admin role. Preserve that distinction.

## Documentation and Verification

- After changing a path, parameter or HTTP method, update affected contract tests and run the full suite.
- Do not add route aliases solely for backwards compatibility without explicit approval and a retirement plan.
