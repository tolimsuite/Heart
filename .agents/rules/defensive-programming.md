# Defensive Programming Rules

These rules apply to production and test code.

## Principle

- Validate once at a system boundary: inbound HTTP requests, configuration, external payloads, files, messages, and rows read from storage. Trust validated invariants after that boundary.
- Impossible states should fail explicitly and early. Do not hide defects behind defaults, empty results, or log-only handling.
- Add guards only for inputs or states that can actually occur. Do not add parameters, overloads, flags, or abstractions for hypothetical callers.
- Defensive programming is not swallowing exceptions. If this layer cannot handle an error, let it propagate to the layer that owns error handling.

## Required

- Validate inbound requests with Pydantic models and FastAPI dependency validation. Validate and translate external payloads at integration adapters.
- Enforce invariants in constructors, factories, Pydantic validators, or value objects so callers do not repeat the same checks.
- Raise domain errors from `app.domain.errors` with specific context and cause. Do not return `None` as a failure signal on normal paths.
- Return an empty collection only when empty is a valid answer. Do not mask errors with an empty collection.
- If background work or recovery must isolate failures per item, keep the failed state in the existing task or recovery model. Do not silently continue.

## Prohibited

- Redundant null checks for collaborators guaranteed by dependency injection or types.
- Repeating the same validation in router, service and persistence layers.
- Empty except blocks; catch blocks that only log and continue; arbitrary fallback defaults; unbounded retries.
- Catching overly broad exceptions to turn system failures into client errors.
- Adding abstractions or compatibility branches for future callers that do not exist.

## Review

- For every new condition, try/except, default, or retry, name the concrete input that reaches it. Remove it when you cannot.
- For every new failure path, confirm callers can observe the failure and no partial state is left behind.
