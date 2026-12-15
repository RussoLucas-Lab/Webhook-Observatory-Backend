"""Which address counts as the client. Scenarios of the `demo-mode` capability."""

import pytest

from app.client_ip import client_key

PEER = "10.0.0.1"
HEADER = "CF-Connecting-IP"


def scope(*headers: tuple[str, str], peer: str | None = PEER) -> dict[str, object]:
    return {
        "type": "http",
        "headers": [(name.lower().encode(), value.encode("latin-1")) for name, value in headers],
        "client": None if peer is None else (peer, 50000),
    }


def test_without_a_configured_header_forwarding_headers_are_ignored() -> None:
    forged = scope(("X-Forwarded-For", "6.6.6.6"), (HEADER, "6.6.6.6"))

    assert client_key(forged, "") == PEER


def test_configured_header() -> None:
    assert client_key(scope((HEADER, "198.51.100.1")), HEADER) == "198.51.100.1"


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(HEADER, "not-an-ip")],
        [(HEADER, "198.51.100.1, 198.51.100.2")],
        [(HEADER, "198.51.100.1"), (HEADER, "198.51.100.2")],
        [("X-Forwarded-For", "198.51.100.1")],
    ],
    ids=["absent", "garbage", "list", "repeated", "another-header"],
)
def test_unusable_value_falls_back_to_the_peer(headers: list[tuple[str, str]]) -> None:
    assert client_key(scope(*headers), HEADER) == PEER


def test_ipv6_is_grouped_by_64() -> None:
    first = client_key(scope(peer="2001:db8:0:1::1"), "")

    assert client_key(scope(peer="2001:db8:0:1:ffff::2"), "") == first
    assert client_key(scope(peer="2001:db8:0:2::1"), "") != first
    assert client_key(scope((HEADER, "2001:db8:0:1::9%eth0")), HEADER) == first


def test_ipv4_mapped_address_is_the_ipv4_client() -> None:
    assert client_key(scope(peer="::ffff:198.51.100.1"), "") == "198.51.100.1"


@pytest.mark.parametrize("peer", [None, "testclient"])
def test_no_usable_peer(peer: str | None) -> None:
    assert client_key(scope(peer=peer), "") == "unknown"
