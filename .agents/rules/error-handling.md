# Error Handling Rules

These rules define how failures are exposed to callers across routers, capabilities, and integration adapters.

## Error Types

- Use the existing `GatewayError` hierarchy in `app/domain/errors/` (including its validation/provider failure variants) for expected business failures. Do not invent a competing error-code system.
- Do not use `None`, an empty collection, a boolean `False`, or an error field in an otherwise successful response to signal failure, unless the existing endpoint contract explicitly works that way.
- Preserve existing error codes, status codes and the `{"error": {"code": "...", "message": "...", "details": ...}}` response shape.

## Boundaries

- Let the global exception handler in `app/core/main.py` map `GatewayError` subclasses to error responses. Do not add try/except to every route and hand-build envelopes.
- Services and capabilities raise domain errors. Integration adapters translate external failures (for example `ProviderFailure`) with useful context. Do not expose infrastructure exception details directly to clients.
- Error responses must not expose stack traces, SQL, class names, keys, tokens or sensitive local paths. Return only caller-relevant information and keep request/trace identifiers where the existing convention provides them.
- Asynchronous, queue and scheduled work has no HTTP boundary. Record failed state, retry count or recovery information in the existing task model. Do not silently swallow failures.

## Logging and Validation

- Let Pydantic model validation and the global handler handle request validation failures. Do not repeat presence or length checks in routes.
- Do not log expected business rejections repeatedly in every except block. Handle the error once at the layer that can act on it.
- Follow .agents/rules/logging.md. Never log request bodies, tokens, passwords, keys or full external responses.
