import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from app.config import Settings
from app.log_context import bind_context
from app.logging_config import JsonFormatter, configure_logging
from app.logging_filters import RedactIngestPath

BASE_FIELDS = {"timestamp", "level", "service", "logger", "message"}
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def make_record(
    message: str = "test.event",
    args: tuple[object, ...] = (),
    exc_info: Any = None,
    **extra: object,
) -> logging.LogRecord:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, message, args, exc_info)
    record.__dict__.update(extra)
    return record


def written(record: logging.LogRecord, service: str = "api") -> tuple[str, dict[str, Any]]:
    line = JsonFormatter(service).format(record)
    return line, json.loads(line)


def settings(level: str = "INFO") -> Settings:
    return Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db", log_level=level)


# One JSON object per line, with the base fields


@pytest.mark.parametrize("service", ["api", "worker"])
def test_one_line_with_the_base_fields(service: str) -> None:
    line, entry = written(make_record(), service)

    assert "\n" not in line
    assert set(entry) == BASE_FIELDS
    assert entry["level"] == "INFO"
    assert entry["service"] == service
    assert entry["logger"] == "app.test"
    assert entry["message"] == "test.event"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", entry["timestamp"])


@pytest.fixture
def non_utc_time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # A POSIX rule, so no time zone database is needed.
    monkeypatch.setenv("TZ", "XXX-05:30")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("non_utc_time_zone")
def test_timestamp_is_utc_whatever_the_local_time_zone() -> None:
    record = make_record()
    record.created = datetime(2026, 1, 15, 12, 30, 0, 123000, tzinfo=UTC).timestamp()

    assert time.timezone != 0
    assert written(record)[1]["timestamp"] == "2026-01-15T12:30:00.123Z"


def test_line_breaks_and_quotes_stay_inside_one_line() -> None:
    message = 'first\nsecond "quoted"\r\n{"level": "ERROR"}'

    line, entry = written(make_record("%s", (message,)))

    assert len(line.splitlines()) == 1
    assert entry["message"] == message
    assert entry["level"] == "INFO"


def test_exception_is_one_member_of_the_same_line() -> None:
    try:
        raise LookupError("detail\non two lines")
    except LookupError:
        record = make_record(exc_info=sys.exc_info())

    line, entry = written(record)

    assert len(line.splitlines()) == 1
    assert "LookupError" in entry["exception"]
    assert "Traceback" in entry["exception"]


# Values are members from a fixed set


def test_known_values_are_members_with_their_json_types() -> None:
    _, entry = written(
        make_record(delivery_id="d-1", attempt_number=2, http_status=503, duration_ms=12)
    )

    assert entry["message"] == "test.event"
    assert entry["delivery_id"] == "d-1"
    assert (entry["attempt_number"], entry["http_status"], entry["duration_ms"]) == (2, 503, 12)


def test_unknown_members_are_dropped() -> None:
    line, entry = written(
        make_record(
            event_id="V",
            body="payload-marker-555",
            headers={"authorization": "header-marker"},
            color_message="colour-marker",
        )
    )

    assert set(entry) == BASE_FIELDS | {"event_id"}
    for marker in ("payload-marker-555", "header-marker", "colour-marker"):
        assert marker not in line


def test_missing_values_are_omitted() -> None:
    line, entry = written(make_record(http_status=None, error_code=None))

    assert set(entry) == BASE_FIELDS
    assert "null" not in line


def test_zero_is_a_value() -> None:
    assert written(make_record(duration_ms=0, delay_seconds=0.0))[1]["duration_ms"] == 0


def test_a_value_that_is_not_a_json_type_is_written_as_text() -> None:
    value = uuid.uuid4()

    assert written(make_record(endpoint_id=value))[1]["endpoint_id"] == str(value)


def test_bound_context_appears_without_extra() -> None:
    value = uuid.uuid4()

    with bind_context(delivery_id=value, attempt_number=3):
        _, entry = written(make_record())

    assert (entry["delivery_id"], entry["attempt_number"]) == (str(value), 3)


def test_extra_wins_over_the_bound_context() -> None:
    with bind_context(delivery_id="bound", event_id="bound"):
        _, entry = written(make_record(delivery_id="explicit"))

    assert (entry["delivery_id"], entry["event_id"]) == ("explicit", "bound")


def test_bound_context_cannot_add_an_unknown_member() -> None:
    with bind_context(body="payload-marker-555"):
        line, _ = written(make_record())

    assert "payload-marker-555" not in line


# Process configuration


def own_handlers() -> list[logging.Handler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler.formatter, JsonFormatter)
    ]


def test_configuring_twice_leaves_one_handler_and_keeps_the_others() -> None:
    root = logging.getLogger()
    foreign = logging.NullHandler()
    root.addHandler(foreign)
    try:
        configure_logging(settings(), "api")
        configure_logging(settings(), "api")

        assert len(own_handlers()) == 1
        assert foreign in root.handlers
    finally:
        root.removeHandler(foreign)


def test_uvicorn_loggers_propagate_without_handlers_or_levels_of_their_own() -> None:
    # What Uvicorn does before it imports the application.
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        logger.setLevel(logging.INFO)

    configure_logging(settings(), "api")

    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        assert (logger.handlers, logger.propagate, logger.level) == ([], True, logging.NOTSET)


def test_ingest_redaction_is_installed_once() -> None:
    configure_logging(settings(), "api")
    configure_logging(settings(), "api")

    filters = logging.getLogger("uvicorn.access").filters
    assert len([f for f in filters if isinstance(f, RedactIngestPath)]) == 1


def test_http_client_loggers_stay_quiet_at_debug() -> None:
    configure_logging(settings("DEBUG"), "worker")

    assert logging.getLogger().level == logging.DEBUG
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).level == logging.WARNING


def test_lines_go_to_stdout_not_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(settings(), "worker")

    logging.getLogger("app.test").info("test.event")

    output = capsys.readouterr()
    assert json.loads(output.out)["service"] == "worker"
    assert output.err == ""


@pytest.mark.parametrize("name", ["app.test", "uvicorn.error", "uvicorn.access"])
def test_records_below_the_level_are_not_written(
    capsys: pytest.CaptureFixture[str], name: str
) -> None:
    logging.getLogger(name).setLevel(logging.INFO)
    # `app.test` has no level of its own in a real process.
    logging.getLogger("app.test").setLevel(logging.NOTSET)
    configure_logging(settings("WARNING"), "api")

    logging.getLogger(name).info("test.below")
    logging.getLogger(name).warning("test.at_threshold")

    [line] = capsys.readouterr().out.splitlines()
    assert json.loads(line)["message"] == "test.at_threshold"


def test_deleted_count_is_written_as_a_number() -> None:
    _, entry = written(make_record("retention.completed", deleted_count=3), "worker")

    assert entry["deleted_count"] == 3
