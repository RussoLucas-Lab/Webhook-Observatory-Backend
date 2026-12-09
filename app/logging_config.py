"""Log output of both processes: one JSON object per line on stdout. See ADR-0012."""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TextIO

from app.config import Settings
from app.log_context import current_context
from app.logging_filters import install_access_log_redaction

# The only members a line may carry besides the base fields and `exception`. An allowlist, so that
# a careless `extra={"body": ...}` is not written. It checks names, not values: pass ids, numbers
# and codes only. A new name also goes into `docs/observability.md`.
CONTEXT_FIELDS = ("request_id", "endpoint_id", "event_id", "delivery_id", "attempt_number")
DETAIL_FIELDS = (
    "destination_id",
    "status",
    "http_status",
    "duration_ms",
    "error_code",
    "reason",
    "error_type",
    "delay_seconds",
    "method",
    "route",
    "poll_interval_seconds",
    "batch_size",
    "deleted_count",
)

_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
# At DEBUG and INFO they log request lines, URL included.
_QUIET_LOGGERS = ("httpx", "httpcore")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created, UTC)
        entry: dict[str, object] = {
            "timestamp": created.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self._service,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Read now: the handler is synchronous, so we are still in the context of the caller.
        bound = current_context()
        for name in (*CONTEXT_FIELDS, *DETAIL_FIELDS):
            # A value passed in `extra=` wins over the bound one.
            value = getattr(record, name, None)
            if value is None:
                value = bound.get(name)
            if value is not None:
                entry[name] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        # `json.dumps` escapes line breaks, so no value can start a second, forged line.
        # `default=str`: a UUID (or anything else) must not make a log call raise.
        return json.dumps(entry, default=str)


class _AppHandler(logging.StreamHandler[TextIO]):
    """Our handler, as a type, so that reconfiguring removes it and nobody else's."""


def configure_logging(settings: Settings, service: str) -> None:
    """Idempotent. `service` says which program is running: `api` or `worker`."""
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    # Only our own: pytest's capture handlers are on the root logger too.
    for existing in [h for h in root.handlers if isinstance(h, _AppHandler)]:
        root.removeHandler(existing)
    handler = _AppHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root.addHandler(handler)

    # Uvicorn configures its loggers before it imports the application. Undo that, so that its
    # records travel up to our handler: one format, one stream, each record once.
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        # Uvicorn also pins them to INFO, which would ignore `LOG_LEVEL`: a record propagated
        # from a child is not checked against the root logger's level.
        uvicorn_logger.setLevel(logging.NOTSET)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    # A filter on the logger itself runs before propagation, so the path arrives already redacted.
    install_access_log_redaction()
