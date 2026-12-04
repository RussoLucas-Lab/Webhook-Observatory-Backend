import logging

import pytest

from app.logging_filters import RedactIngestPath, install_access_log_redaction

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


def test_installing_twice_adds_one_filter() -> None:
    install_access_log_redaction()
    install_access_log_redaction()

    filters = logging.getLogger("uvicorn.access").filters
    assert sum(isinstance(item, RedactIngestPath) for item in filters) == 1
