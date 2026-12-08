import pytest

from app.events.redaction import filter_headers, filter_query, is_sensitive, truncate_header


@pytest.mark.parametrize(
    "name",
    [
        "Authorization",
        "proxy-authorization",
        "Cookie",
        "set-cookie",
        "X-Api-Key",
        "x-webhook-token",
        "X-Client-Secret",
        "password",
        "passwd",
        "apikey",
        "x-session-id",
        "access_token",
        "API_KEY",
        "X_API_KEY",
    ],
)
def test_sensitive_names(name: str) -> None:
    assert is_sensitive(name)


@pytest.mark.parametrize("name", ["user-agent", "content-type", "x-request-id", "page", "key"])
def test_ordinary_names(name: str) -> None:
    assert not is_sensitive(name)


def test_headers_are_lower_cased_and_values_kept_verbatim() -> None:
    assert filter_headers([(b"User-Agent", b"Stripe/1.0  (x, y)"), (b"X-Name", b"\xf1")]) == {
        "user-agent": "Stripe/1.0  (x, y)",
        "x-name": "\xf1",
    }


def test_sensitive_header_values_are_replaced_once() -> None:
    raw = [(b"Cookie", b"a=1"), (b"cookie", b"b=2")]

    assert filter_headers(raw) == {"cookie": "[REDACTED]"}


def test_repeated_headers_are_joined_in_order() -> None:
    assert filter_headers([(b"X-Tag", b"a"), (b"x-tag", b"b")]) == {"x-tag": "a, b"}


def test_hop_by_hop_headers_are_dropped() -> None:
    names = [b"Connection", b"Keep-Alive", b"Proxy-Connection", b"TE", b"Trailer"]
    names += [b"Transfer-Encoding", b"Upgrade"]

    assert filter_headers([(name, b"x") for name in names]) == {}


def test_query_values_are_lists_in_order() -> None:
    items = [("source", "stripe"), ("tag", "a"), ("tag", "b")]

    assert filter_query(items) == {"source": ["stripe"], "tag": ["a", "b"]}


def test_sensitive_query_values_are_replaced_and_names_keep_their_case() -> None:
    items = [("access_token", "abc"), ("API_KEY", "def"), ("API_KEY", "ghi"), ("page", "2")]

    assert filter_query(items) == {
        "access_token": ["[REDACTED]"],
        "API_KEY": ["[REDACTED]", "[REDACTED]"],
        "page": ["2"],
    }


def test_nul_is_replaced_in_names_and_values() -> None:
    assert filter_query([("x\x00", "a\x00b")]) == {"x�": ["a�b"]}


def test_empty_query() -> None:
    assert filter_query([]) == {}


@pytest.mark.parametrize(
    ("value", "stored"),
    [("485030f49362e3fd", "485030f4…"), ("sha256=485030f4", "sha256=4…")],
    ids=["plain", "prefixed"],
)
def test_truncate_header(value: str, stored: str) -> None:
    headers = {"x-signature": value, "x-other": value}

    # The configured name may differ in case from the stored, lower-cased one.
    truncate_header(headers, "X-Signature")

    assert headers == {"x-signature": stored, "x-other": value}


@pytest.mark.parametrize("headers", [{}, {"authorization": "[REDACTED]"}])
def test_truncate_header_leaves_absent_and_redacted(headers: dict[str, str]) -> None:
    before = dict(headers)

    truncate_header(headers, "Authorization")

    assert headers == before
