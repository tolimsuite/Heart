# Authentication and Session Rules

These rules apply to sign-in, identity, permissions and public endpoint changes.

## Identity Sources

- Heart authenticates callers through `app/api/security_middleware.py`. Ordinary users use the BrainID OIDC session in `app/core/brainid_oidc.py`; trusted internal callers use the shared service token (`MEMORY_GATEWAY_SERVICE_TOKEN`) via `Authorization: Bearer <token>` or `X-API-Key`.
- The service token has role `service` and must not access admin configuration routes. Preserve the admin gate and the ordinary-authenticated read access to `/api/v1/models/registry`.
- Local development may run with auth disabled; in that mode the middleware uses the default local admin identity. Do not present this as production authentication.
- Do not add local registration, password login, WeChat QR login, real-name verification, an account-security center or a parallel administrator classification.

## Callback and Session Safety

- Preserve OIDC state/nonce validation, signature verification, redirect URI checks and open-redirect protection. Never accept an arbitrary post-login target.
- Do not log authorization codes, tickets, tokens, cookies or secrets.
- Keep CSRF, CORS, TLS and session/token protections intact; do not weaken them to make a flow pass.
- Use `RequestIdentity` from `app/capabilities/governance/security/context.py` and the existing dependency helpers. Do not trust a client-provided role or user ID without the middleware decision.
- Adding or changing a public endpoint is a security change. Explain it explicitly and update the middleware configuration and relevant tests.

## Review

- Confirm no local password login, registration or parallel session mechanism was added or restored.
- Confirm OIDC callback state, signature and redirect checks remain intact and no secrets are logged.
- Confirm protected routes have explicit authorization decisions and public routes are registered with a reason.
