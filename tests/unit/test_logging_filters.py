import logging

import pytest

from app.logging_filters import (
    RedactIngestPath,
    RedactSensitiveQuery,
    install_access_log_redaction,
)

ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'


def access_record(path: str) -> logging.LogRecord:
    args = ("203.0.113.7:5000", "POST", path, "1.1", 202)
    return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, ACCESS_FORMAT, args, None)


@pytest.mark.parametrize("prefix", ["/", "//", "///"])
def test_ingest_path_and_query_are_redacted(prefix: str) -> None:
    record = access_record(f"{prefix}ingest/s3cr3t-token?api_key=x")

    assert RedactIngestPath().filter(record)

    assert record.getMessage() == ('203.0.113.7:5000 - "POST /ingest/[REDACTED] HTTP/1.1" 202')


@pytest.mark.parametrize("path", ["/api/v1/events?limit=2", "/health", "/ingestion"])
def test_other_paths_are_untouched(path: str) -> None:
    record = access_record(path)

    assert RedactIngestPath().filter(record)

    assert path in record.getMessage()


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("external_event_id=evt_1", "external_event_id=[REDACTED]"),
        ("external%5Fevent%5Fid=evt_1", "external%5Fevent%5Fid=[REDACTED]"),
        ("%65xternal_event_id=evt_1", "%65xternal_event_id=[REDACTED]"),
        ("EXTERNAL_EVENT_ID=evt_1", "EXTERNAL_EVENT_ID=[REDACTED]"),
        (
            "external_event_id=evt_1&limit=2&external_event_id=evt_2",
            "external_event_id=[REDACTED]&limit=2&external_event_id=[REDACTED]",
        ),
        ("limit=2&external_event_id=evt%26_1=x", "limit=2&external_event_id=[REDACTED]"),
        ("external_event_id=", "external_event_id=[REDACTED]"),
        # Nothing to hide: left exactly as sent.
        ("limit=2&cursor=abc%3D", "limit=2&cursor=abc%3D"),
        ("external_event_id", "external_event_id"),
        ("", ""),
    ],
)
@pytest.mark.parametrize("path", ["/api/v1/events", "/api/v1/events/", "/anything"])
def test_sensitive_query_values_are_redacted(path: str, query: str, expected: str) -> None:
    record = access_record(f"{path}?{query}")

    assert RedactSensitiveQuery().filter(record)

    assert record.getMessage() == f'203.0.113.7:5000 - "POST {path}?{expected} HTTP/1.1" 202'


@pytest.mark.parametrize("args", [None, (), ("only", "two")])
def test_other_records_are_untouched(args: tuple[str, ...] | None) -> None:
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "plain", None, None)
    record.args = args

    assert RedactSensitiveQuery().filter(record)

    assert record.args == args


def test_installing_twice_adds_one_filter_of_each() -> None:
    install_access_log_redaction()
    install_access_log_redaction()

    filters = logging.getLogger("uvicorn.access").filters
    for redaction in (RedactIngestPath, RedactSensitiveQuery):
        assert sum(isinstance(item, redaction) for item in filters) == 1
