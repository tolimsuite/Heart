# Web Rules

These rules apply to FastAPI HTTP routes, request/response models, and the dependency wiring around them.

## Handler Role

- HTTP routes live under `app/api/v1/`; register them in the router setup used by `app/core/main.py`.
- A route function binds request inputs, obtains dependencies through `Depends` (for example `get_container`, `get_identity`), calls a capabilities service, and returns the existing response shape. Do not put business branches, persistence calls, provider calls or complex data assembly in route functions.
- Put reusable business logic in `app/capabilities` services. Respect the dependency direction in AGENTS.md.
- Do not import `app.infrastructure` from `app/api`.

## Request and Response Types

- Use dedicated Pydantic request/response models (for example in `app/core/contracts.py` or a capabilities-local models module). Do not use untyped dictionaries as new public API models unless the existing endpoint contract requires it.
- Follow the existing JSON naming convention. Top-level generation contract fields use snake_case (for example `raw_prompt`, `route_key`, `capability_code`, `parameters`); nested capability-definition fields use camelCase through the existing serializer.
- Let Pydantic validate required fields, lengths and types. Do not repeat the same checks in the route.
- Preserve existing response envelopes and error shapes. Expected failures use `GatewayError` and the global handler in `app/core/main.py`; do not hand-build a competing envelope in each route.

## Status Codes and Content Types

- Success responses use the existing JSON shapes. Validation failures use the existing error handler; do not replace a proper error response with HTTP 200 and a boolean.
- Streaming or SSE endpoints must set the correct media type and release resources on cancel or close.
- Document an explicit reason when a non-standard status code or content type is required.

## API Documentation and Contract

- FastAPI generates the OpenAPI schema from the route functions and Pydantic models (`app.openapi()`). There is no checked-in OpenAPI JSON to hand-edit.
- After changing paths, parameters, request models, response models or validation, run the contract and integration tests that inspect the schema and endpoint behavior.
- Use the existing `/api/v1` conventions; do not add a new global prefix or mass-rewrite existing paths.

## Review

Confirm route functions contain no business branches, direct persistence, or provider calls. Confirm boundary validation and response shapes match the module's existing conventions. Confirm authorization and public paths follow the security rules.
