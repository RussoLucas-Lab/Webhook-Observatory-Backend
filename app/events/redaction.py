"""What is kept of an ingest request's headers and query string. See docs/security.md.

Pure functions: everything sensitive is replaced before it reaches the database.
"""

from collections.abc import Iterable

REDACTED = "[REDACTED]"

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_SENSITIVE_NAMES = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
)
_SENSITIVE_PARTS = ("token", "secret", "password", "passwd", "api-key", "apikey", "session")


def is_sensitive(name: str) -> bool:
    # `_` read as `-`, so `access_token` and `API_KEY` match too.
    normalised = name.lower().replace("_", "-")
    return normalised in _SENSITIVE_NAMES or any(part in normalised for part in _SENSITIVE_PARTS)


def filter_headers(raw: Iterable[tuple[bytes, bytes]]) -> dict[str, str]:
    """Lower-cased names, repeated values joined in order, hop-by-hop headers dropped."""
    values: dict[str, list[str]] = {}
    for raw_name, raw_value in raw:
        # latin-1 maps every byte, and is how Starlette reads headers.
        name = raw_name.decode("latin-1").lower()
        if name not in _HOP_BY_HOP:
            values.setdefault(name, []).append(raw_value.decode("latin-1"))
    return {
        name: REDACTED if is_sensitive(name) else ", ".join(found) for name, found in values.items()
    }


def truncate_header(headers: dict[str, str], name: str) -> None:
    """Cut a stored signature to its first 8 characters, in place. Full redaction wins.

    A whole signature next to the exact body would be a ready-made valid request.
    """
    key = name.lower()
    if key in headers and headers[key] != REDACTED:
        # Enough to tell two signatures apart, useless for forging one.
        headers[key] = headers[key][:8] + "…"


def _without_nul(text: str) -> str:
    # `jsonb` rejects U+0000: keeping it would turn `?x=%00` into a 500.
    return text.replace("\x00", "�")


def filter_query(items: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Every value of each parameter, in order. Names keep their case."""
    params: dict[str, list[str]] = {}
    for raw_name, value in items:
        name = _without_nul(raw_name)
        params.setdefault(name, []).append(REDACTED if is_sensitive(name) else _without_nul(value))
    return params
