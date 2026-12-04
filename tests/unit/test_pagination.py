import base64
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.pagination import Cursor, decode_cursor, encode_cursor


def b64(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def test_round_trip_keeps_microseconds_and_id() -> None:
    cursor = Cursor(datetime(2026, 1, 15, 12, 30, 0, 123456, tzinfo=UTC), uuid4())

    encoded = encode_cursor(cursor)

    assert "=" not in encoded
    assert decode_cursor(encoded) == cursor


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-a-real-cursor-xyz",
        "!!!!",
        "ñ",
        b64("not json"),
        b64("[1, 2]"),
        b64("7"),
        b64("null"),
        b64("{}"),
        b64('{"t": "2026-01-15T12:30:00+00:00"}'),
        b64('{"t": "yesterday", "i": "6f1c3a7e-0000-4000-8000-000000000000"}'),
        b64('{"t": "2026-01-15T12:30:00+00:00", "i": "nope"}'),
        b64('{"t": "2026-01-15T12:30:00+00:00", "i": 5}'),
        b64('{"t": 5, "i": "6f1c3a7e-0000-4000-8000-000000000000"}'),
        # Without a time zone.
        b64('{"t": "2026-01-15T12:30:00", "i": "6f1c3a7e-0000-4000-8000-000000000000"}'),
        b64("[" * 100_000),
    ],
)
def test_invalid_cursor_raises(value: str) -> None:
    with pytest.raises(ValueError, match="invalid cursor"):
        decode_cursor(value)
