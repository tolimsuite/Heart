# Logging Rules

These rules apply when adding, modifying or reviewing log statements.

## Levels and Style

- Use the project's structured logging setup in `app/core/observability/logging.py` and the standard `logging` module. Do not use `print` for operational logging.
- ERROR: a failure that prevented the requested outcome and needs operator attention. WARN: a recoverable anomaly or degraded path that still completes. INFO: lifecycle and notable state changes. DEBUG: troubleshooting detail.
- Do not log normal control flow or expected business rejections at WARN or ERROR.
- Match the module's existing logging conventions. New logs should identify the operation, target and outcome without unnecessary concatenation.
- Do not add banners, separators, or multi-line log messages. Use `exc_info` only where the existing logging contract allows it.

## Sensitive Data

- Never log passwords, tokens, cookies, keys, captcha values, session identifiers, full request headers/bodies, personal data or sensitive file contents.
- Do not log sensitive SQL parameter values or include credentials in exception messages.
- Use existing request IDs, trace IDs, task IDs and audit events for correlation. Avoid leaking business data.

## Behavior

- Log a failure once, at the layer that can act on it. Do not repeat the same log in every layer.
- Background jobs, queue consumers and scheduled tasks must leave searchable failure information or state. Do not silently skip failures.
- Do not log without limit in tight loops; aggregate or lower the level when needed.
- Do not change global log levels inside business code.
