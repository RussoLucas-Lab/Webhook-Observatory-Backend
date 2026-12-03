# ADR-0005: Encrypt stored secrets with Fernet

- **Status:** accepted
- **Date:** 2026-12-03

## Context

Two kinds of secrets must be readable by the application: endpoint HMAC secrets (to verify signatures)
and destination auth header values (to send them). They can't be hashed like ingest tokens.

## Options considered

1. Plaintext columns — simplest, but a DB dump leaks every credential.
2. External secret manager — right for production, overkill locally.
3. Application-level encryption with `cryptography.fernet` and a key from the environment.

## Decision

Option 3. Columns `*_encrypted` (`bytea`) hold Fernet tokens; the key is `SECRETS_ENCRYPTION_KEY`.
Secrets are write-only in the API.

## Consequences

- ➕ A DB dump alone doesn't expose secrets; tiny amount of code.
- ➖ Losing the key means re-entering secrets. Key rotation (`MultiFernet`) is a possible future change.
