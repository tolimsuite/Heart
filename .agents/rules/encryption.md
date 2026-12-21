# Encryption and Secret Handling Rules

These rules apply to encryption, decryption, hashing, signatures, randomness, key management and related configuration.

## Approved Facilities

- Use the existing KMS facade in `app/capabilities/governance/security/kms.py` and its settings (`MEMORY_GATEWAY_KMS_BACKEND`, vault URL/token settings). Do not implement a new KMS client in business code.
- Read secrets only through the existing configuration/environment/KMS flow. Never hardcode keys, passwords, tokens, private keys or long-lived credentials in source or committed configuration.
- Follow the existing callback-signing and OIDC signature verification code paths. Do not replace them with ad hoc parsing.
- Use `hmac.compare_digest` for secret comparisons, tags and signatures. Do not compare secrets with ordinary equality.

## Prohibited

- Do not use MD5 or SHA-1 for new security purposes, and do not use deprecated algorithms such as DES, 3DES or RC4.
- Do not catch cryptographic failures and fall back to plaintext, null, or a weaker algorithm.
- Do not log or return plaintext, keys, tokens, authentication tags or other sensitive material.
- Do not change an established envelope format or signature protocol without separate review and a migration plan.

## Required

- Load keys via the existing configuration, environment or KMS flow. In production, do not run with the local KMS backend when preflight forbids it.
- Use a unique nonce or IV for every encryption operation. Do not reuse IVs.
- Follow existing field names and error handling for cryptographic operations.

## Review

Confirm the change uses an approved facility; no new algorithm or mode was introduced; no secrets were hardcoded; and failure paths do not downgrade security or leak sensitive data.
