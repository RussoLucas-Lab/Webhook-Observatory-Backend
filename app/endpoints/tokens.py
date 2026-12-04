"""Ingest token helpers. See docs/security.md."""

import hashlib
import secrets

TOKEN_BYTES = 32
PREFIX_LENGTH = 8


def generate_token() -> str:
    """256 random bits as 43 URL-safe characters, from the OS CSPRNG."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """Only this is stored.

    A fast, unsalted hash is enough: the token is random, so there is no dictionary to try, and
    being deterministic is what lets an index find the endpoint for a presented token.
    """
    return hashlib.sha256(token.encode()).hexdigest()


def token_prefix(token: str) -> str:
    """The part safe to show, so an operator can recognise a token."""
    return token[:PREFIX_LENGTH]
