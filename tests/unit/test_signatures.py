import hashlib
import hmac

import pytest

from app.events.signatures import expected_signature, is_valid_signature

SECRET = "whsec-test-123"  # noqa: S105  (fake)
BODY = b'{"type":"payment.succeeded"}'
SIGNATURE = b"485030f49362e3fd1564e7e710c659ae1d44dd077887f4c249ad66a7234304fb"
EMPTY_BODY_SIGNATURE = b"8c231f17186bbe653b221d9af1ee9c919b95942819da298d5012b0d986bd281b"


@pytest.mark.parametrize(("body", "signature"), [(BODY, SIGNATURE), (b"", EMPTY_BODY_SIGNATURE)])
def test_known_vectors(body: bytes, signature: bytes) -> None:
    assert expected_signature(SECRET, body) == signature
    assert is_valid_signature(SECRET, body, signature)


@pytest.mark.parametrize(
    "provided",
    [b"sha256=" + SIGNATURE, SIGNATURE.upper(), b"  " + SIGNATURE + b" \t"],
    ids=["prefix", "upper-case", "whitespace"],
)
def test_accepted_forms(provided: bytes) -> None:
    assert is_valid_signature(SECRET, BODY, provided)


@pytest.mark.parametrize(
    ("secret", "body"),
    [
        ("whsec-other-999", BODY),
        (SECRET, BODY + b" "),
        # The same JSON, serialised differently.
        (SECRET, b'{"type": "payment.succeeded"}'),
    ],
    ids=["other-secret", "changed-body", "re-serialised"],
)
def test_rejects_another_secret_or_other_bytes(secret: str, body: bytes) -> None:
    assert not is_valid_signature(secret, body, SIGNATURE)


@pytest.mark.parametrize(
    "provided",
    [
        b"",
        b"sha256=",
        b"not-hex",
        SIGNATURE[:63],
        SIGNATURE + b"00",
        b"sha1=" + SIGNATURE,
        SIGNATURE[:63] + b"\xff",
    ],
    ids=["empty", "prefix-only", "not-hex", "63-digits", "66-digits", "sha1", "non-ascii"],
)
def test_malformed_values_are_false_not_errors(provided: bytes) -> None:
    assert not is_valid_signature(SECRET, BODY, provided)


def test_binary_body() -> None:
    body = bytes([0x00, 0xFF, 0xFE, 0x80, 0x0A])
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest().encode()

    assert is_valid_signature(SECRET, body, signature)
