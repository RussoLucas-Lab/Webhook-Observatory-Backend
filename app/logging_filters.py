"""Keep the ingest token and provider event ids out of Uvicorn's access log."""

import logging
from urllib.parse import unquote_plus

from app.ingest_paths import REDACTED_INGEST_PATH, carries_ingest_token

_ACCESS_LOGGER = "uvicorn.access"
# Query parameters whose value must not be logged. The admin API filters events by this one.
_SENSITIVE_PARAMS = frozenset({"external_event_id"})


class RedactIngestPath(logging.Filter):
    """Rewrite the path of ingest requests, query string included.

    Uvicorn logs `'%s - "%s %s HTTP/%s" %d'`: the third argument is the path with its query.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(args, tuple)
            and len(args) >= 3
            and isinstance(args[2], str)
            and carries_ingest_token(args[2])
        ):
            record.args = (*args[:2], REDACTED_INGEST_PATH, *args[3:])
        # Never drop the line: it is only rewritten.
        return True


def _redact_pair(pair: str) -> str:
    name, equals, _ = pair.partition("=")
    # Decoded before comparing: `external%5Fevent_id` reaches the application as the same
    # parameter. The access log has the query as the client sent it.
    if equals and unquote_plus(name).casefold() in _SENSITIVE_PARAMS:
        return f"{name}=[REDACTED]"
    return pair


class RedactSensitiveQuery(logging.Filter):
    """Hide the value of sensitive query parameters, each time they appear, on any path."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path, separator, query = args[2].partition("?")
            if separator:
                query = "&".join(_redact_pair(pair) for pair in query.split("&"))
                record.args = (*args[:2], f"{path}?{query}", *args[3:])
        return True


def install_access_log_redaction() -> None:
    """Idempotent: `create_app` runs more than once in tests."""
    logger = logging.getLogger(_ACCESS_LOGGER)
    for redaction in (RedactIngestPath, RedactSensitiveQuery):
        if not any(isinstance(existing, redaction) for existing in logger.filters):
            logger.addFilter(redaction())
