"""Keep the ingest token out of Uvicorn's access log."""

import logging

from app.ingest_paths import REDACTED_INGEST_PATH, carries_ingest_token

_ACCESS_LOGGER = "uvicorn.access"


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


def install_access_log_redaction() -> None:
    """Idempotent: `create_app` runs more than once in tests."""
    logger = logging.getLogger(_ACCESS_LOGGER)
    if not any(isinstance(existing, RedactIngestPath) for existing in logger.filters):
        logger.addFilter(RedactIngestPath())
