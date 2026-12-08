"""The generic `hmac-sha256` webhook signature. See docs/security.md.

Pure functions, no I/O. HMAC rather than `sha256(secret + body)`: a plain hash of that form can be
extended by someone who does not know the secret (length extension).
"""

import hashlib
import hmac

_PREFIX = b"sha256="


def expected_signature(secret: str, body: bytes) -> bytes:
    """Lower-case hex HMAC-SHA256 of the raw body, as ASCII bytes."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()


def is_valid_signature(secret: str, body: bytes, provided: bytes) -> bool:
    """Whether `provided` (a raw header value) signs `body`. The `sha256=` prefix is optional."""
    candidate = provided.strip().removeprefix(_PREFIX).lower()
    # Constant time, so timing does not reveal how many leading digits were right. On bytes:
    # with `str`, a non-ASCII header value would raise `TypeError`.
    return hmac.compare_digest(expected_signature(secret, body), candidate)
