"""Recognise request paths that carry an ingest token, so that it is never echoed or logged."""

REDACTED_INGEST_PATH = "/ingest/[REDACTED]"


def carries_ingest_token(path: str) -> bool:
    # Repeated leading slashes included: `//ingest/<token>` matches no route, but is still logged.
    return path.startswith("/") and path.lstrip("/").startswith("ingest/")
