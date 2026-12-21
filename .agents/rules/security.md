# Security Rules

Security is a product requirement. These rules apply to every change, with extra scrutiny for identity, tokens, permissions, keys and external input.

## Baseline

- Deny by default and apply least privilege. Protected endpoints need an explicit authentication and authorization decision.
- Treat all external input as untrusted. Validate type and shape at the boundary and encode output for its destination context: SQL, HTML, shell, URL, logs.
- Use parameterized SQL through the existing database facade. Never concatenate external input into SQL, commands or dynamic code.
- Never trust client-supplied roles, user IDs, tenant IDs, permissions or redirect targets. Verify them server-side through the middleware identity and existing authorization checks.
- Do not disable or weaken CORS, authentication, signature verification, encryption or preflight checks to make tests or workflows pass. Any security relaxation needs an explicit reason and review.
- Never commit credentials, tokens, private keys, captcha answers or sensitive personal data. Do not write them to logs, error responses or artifacts.

## Authentication and Authorization

- Service-to-service authentication uses `MEMORY_GATEWAY_SERVICE_TOKEN` through `Authorization: Bearer <token>` or `X-API-Key`; the middleware compares it in constant time.
- Ordinary sessions use the BrainID OIDC flow in `app/core/brainid_oidc.py`. Do not add a parallel password or local sign-in mechanism.
- `app/api/security_middleware.py` owns authentication and the admin configuration gate. New public paths require explicit security review and registration; do not open access with broad wildcard exceptions.
- Provider callbacks bypass ordinary authentication by design but must verify their callback signature; do not weaken that verification.
- Preserve rate limiting and replay protection where configured.

## Inputs, Files and Integrations

- Use `app/capabilities/governance/compliance/url_guard.py` and its existing validation for outbound URLs. Do not bypass SSRF checks, including redirect validation.
- Validate size, type and path for uploads and downloads. Prevent path traversal and arbitrary file reads. Only content intended to be public belongs in public storage.
- Reuse existing provider adapters for third-party HTTP calls. Set explicit timeouts and bounded retry policies. Do not treat external responses as trusted local data.
- Use the existing KMS and callback-signing facilities for secrets, signatures and encryption. Do not implement weak algorithms yourself.
- Do not add security libraries that duplicate existing facilities.

## Review

- For every change, ask what an attacker controls and what the worst-case impact is.
- Confirm every new endpoint, job and internal call has an explicit authorization decision or a documented reason it cannot be reached by an attacker.
- Confirm no secret, token or sensitive personal data reaches logs, exception messages or responses.
