"""Which provider event id a request carries, if any. See ADR-0011.

Pure functions. The rule throughout is "when in doubt, store": a missed duplicate costs one extra
copy, which at-least-once delivery already allows, while a false duplicate silently loses a webhook.
So anything ambiguous means "no id".
"""

from collections.abc import Sequence
from typing import Literal

# The width of `events.external_event_id`. A longer value is not truncated: two different ids
# sharing a prefix would become one.
MAX_EVENT_ID_LENGTH = 255

# Why a header that is there could not be used. An absent or blank one is normal and not reported.
UnusableReason = Literal["repeated", "too_long"]


def _values(header: str, raw_headers: Sequence[tuple[bytes, bytes]]) -> list[str]:
    """Every value of `header`, from the pairs as received: the stored dict joins repeats."""
    wanted = header.lower().encode()
    # latin-1 maps every byte, and is how the stored headers are decoded.
    return [
        value.decode("latin-1").strip(" \t")
        for name, value in raw_headers
        if name.lower() == wanted
    ]


def external_event_id(header: str, raw_headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    """The provider's event id, or None when the request has no usable one."""
    values = _values(header, raw_headers)
    if len(values) != 1 or not 1 <= len(values[0]) <= MAX_EVENT_ID_LENGTH:
        return None
    return values[0]


def unusable_reason(
    header: str, raw_headers: Sequence[tuple[bytes, bytes]]
) -> UnusableReason | None:
    """For the log: what is wrong with a header the sender did send."""
    values = _values(header, raw_headers)
    if len(values) > 1:
        return "repeated"
    if values and len(values[0]) > MAX_EVENT_ID_LENGTH:
        return "too_long"
    return None
