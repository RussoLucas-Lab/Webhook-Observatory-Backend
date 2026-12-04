import httpx
import pytest
from cryptography.fernet import InvalidToken

from app.deliveries.models import AttemptOutcome, DeliveryStatus
from app.url_safety import UrlRejected
from app.worker.results import (
    AttemptResult,
    classify_exception,
    classify_status,
    delivery_outcome,
    make_excerpt,
    result_from_exception,
    result_from_status,
)

SUCCESS = AttemptOutcome.SUCCESS
RETRYABLE = AttemptOutcome.RETRYABLE_ERROR
PERMANENT = AttemptOutcome.PERMANENT_ERROR


@pytest.mark.parametrize(
    ("status", "outcome", "code"),
    [
        (200, SUCCESS, None),
        (204, SUCCESS, None),
        (299, SUCCESS, None),
        (301, PERMANENT, "http_301"),
        (302, PERMANENT, "http_302"),
        (400, PERMANENT, "http_400"),
        (404, PERMANENT, "http_404"),
        (410, PERMANENT, "http_410"),
        (422, PERMANENT, "http_422"),
        (408, RETRYABLE, "http_408"),
        (425, RETRYABLE, "http_425"),
        (429, RETRYABLE, "http_429"),
        (500, RETRYABLE, "http_500"),
        (503, RETRYABLE, "http_503"),
        (599, RETRYABLE, "http_599"),
        (100, PERMANENT, "http_100"),
        (600, PERMANENT, "http_600"),
    ],
)
def test_status_classification(status: int, outcome: AttemptOutcome, code: str | None) -> None:
    assert classify_status(status) == (outcome, code)


@pytest.mark.parametrize(
    ("exception", "outcome", "code"),
    [
        (httpx.ConnectTimeout("t"), RETRYABLE, "timeout"),
        (httpx.ReadTimeout("t"), RETRYABLE, "timeout"),
        (httpx.WriteTimeout("t"), RETRYABLE, "timeout"),
        (httpx.PoolTimeout("t"), RETRYABLE, "timeout"),
        (TimeoutError(), RETRYABLE, "timeout"),
        (httpx.ConnectError("c"), RETRYABLE, "connect_error"),
        (httpx.RemoteProtocolError("p"), RETRYABLE, "request_error"),
        (httpx.ReadError("r"), RETRYABLE, "request_error"),
        (UrlRejected("non_public_address"), PERMANENT, "url_rejected"),
        (InvalidToken(), PERMANENT, "auth_header_unreadable"),
    ],
)
def test_exception_classification(exception: Exception, outcome: AttemptOutcome, code: str) -> None:
    assert classify_exception(exception) == (outcome, code)


def test_an_unexpected_exception_is_not_classified() -> None:
    with pytest.raises(TypeError):
        classify_exception(ValueError("a bug"))


@pytest.mark.parametrize(
    ("result", "status", "reason"),
    [
        (result_from_status(204, "", 5), DeliveryStatus.SUCCEEDED, None),
        (result_from_status(400, "", 5), DeliveryStatus.DEAD_LETTER, "non_retryable_response"),
        (result_from_status(302, "", 5), DeliveryStatus.DEAD_LETTER, "non_retryable_response"),
        (result_from_status(500, "", 5), DeliveryStatus.DEAD_LETTER, "retries_not_enabled"),
        (result_from_status(429, "", 5), DeliveryStatus.DEAD_LETTER, "retries_not_enabled"),
        (
            result_from_exception(httpx.ReadTimeout("t"), 5),
            DeliveryStatus.DEAD_LETTER,
            "retries_not_enabled",
        ),
        (
            result_from_exception(UrlRejected("host_not_resolvable"), None),
            DeliveryStatus.DEAD_LETTER,
            "destination_rejected",
        ),
        (
            result_from_exception(InvalidToken(), None),
            DeliveryStatus.DEAD_LETTER,
            "destination_rejected",
        ),
    ],
)
def test_delivery_outcome(
    result: AttemptResult, status: DeliveryStatus, reason: str | None
) -> None:
    assert delivery_outcome(result) == (status, reason)


def test_an_unfinished_attempt_has_no_delivery_outcome() -> None:
    with pytest.raises(ValueError, match="not a finished attempt"):
        delivery_outcome(AttemptResult(outcome=AttemptOutcome.IN_PROGRESS))


def test_exception_results_do_not_carry_the_exception_text() -> None:
    leaky_url = "https://hooks.example.com/t/url-token-777"

    for exception in (
        httpx.ConnectError(f"cannot connect to {leaky_url}"),
        httpx.ReadTimeout(leaky_url),
        httpx.RemoteProtocolError(leaky_url),
    ):
        result = result_from_exception(exception, 10)
        assert result.error_message is not None
        assert "url-token-777" not in result.error_message
        assert "hooks.example.com" not in result.error_message
        assert len(result.error_message) <= 200


def test_url_rejection_names_the_reason_code_only() -> None:
    result = result_from_exception(UrlRejected("non_public_address"), None)

    assert result.error_message == "Destination URL rejected: non_public_address."
    assert result.http_status is None
    assert result.duration_ms is None


def test_status_results_carry_status_excerpt_and_duration() -> None:
    result = result_from_status(503, "down", 42)

    assert (result.http_status, result.excerpt, result.duration_ms) == (503, "down", 42)
    assert result.error_message is not None


def test_success_has_no_error() -> None:
    result = result_from_status(200, "ok", 1)

    assert result.error_code is None
    assert result.error_message is None


# Excerpt


def test_excerpt_is_cut_at_2048_bytes() -> None:
    assert make_excerpt(b"a" * 5_000_000) == "a" * 2048


def test_short_excerpt_is_kept() -> None:
    assert make_excerpt(b'{"ok":true}') == '{"ok":true}'


def test_invalid_utf8_and_nul_are_replaced() -> None:
    assert make_excerpt(bytes([0x6F, 0x6B, 0x00, 0xFF])) == "ok��"


def test_excerpt_never_exceeds_2048_characters() -> None:
    assert len(make_excerpt("é".encode() * 5000)) <= 2048
    assert len(make_excerpt(bytes([0xFF]) * 5000)) == 2048
