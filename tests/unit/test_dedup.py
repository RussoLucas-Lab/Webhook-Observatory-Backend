import pytest

from app.events.dedup import MAX_EVENT_ID_LENGTH, external_event_id, unusable_reason

HEADER = "X-Event-Id"


def raw(*values: bytes, name: bytes = b"x-event-id") -> list[tuple[bytes, bytes]]:
    return [(name, value) for value in values]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (raw(b"evt_123"), "evt_123"),
        (raw(b"evt_123", name=b"X-EVENT-ID"), "evt_123"),
        (raw(b" \tevt_123\t "), "evt_123"),
        (raw(b"evt 1\t2"), "evt 1\t2"),
        (raw(b"EVT_Abc"), "EVT_Abc"),
        (raw(b"evt-\xe9"), "evt-é"),
        (raw(b"x" * MAX_EVENT_ID_LENGTH), "x" * MAX_EVENT_ID_LENGTH),
        ([(b"host", b"a"), *raw(b"evt_1"), (b"x-other", b"b")], "evt_1"),
    ],
    ids=[
        "as-sent",
        "name-case",
        "trimmed",
        "inner-spaces",
        "value-case",
        "latin-1",
        "max",
        "among",
    ],
)
def test_usable_id(headers: list[tuple[bytes, bytes]], expected: str) -> None:
    assert external_event_id(HEADER, headers) == expected
    assert unusable_reason(HEADER, headers) is None


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ([], None),
        (raw(b"evt_1", name=b"webhook-id"), None),
        (raw(b""), None),
        (raw(b" \t "), None),
        (raw(b"evt_1", b"evt_2"), "repeated"),
        (raw(b"evt_1", b"evt_1"), "repeated"),
        (raw(b"x" * (MAX_EVENT_ID_LENGTH + 1)), "too_long"),
    ],
    ids=["absent", "other-header", "empty", "blank", "repeated", "repeated-same", "too-long"],
)
def test_no_usable_id(headers: list[tuple[bytes, bytes]], reason: str | None) -> None:
    assert external_event_id(HEADER, headers) is None
    assert unusable_reason(HEADER, headers) == reason
