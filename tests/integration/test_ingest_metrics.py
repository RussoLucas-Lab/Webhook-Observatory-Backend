"""`webhook_events_received_total` and `webhook_ingest_duration_seconds`: the ingest scenarios of
the `metrics` capability."""

from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.events import service
from tests.integration.metrics_helpers import (
    INGEST_COUNT,
    Delta,
    bucket_counts,
    received,
)
from tests.integration.test_ingest import create_endpoint, set_status, small_limit, url  # noqa: F401
from tests.integration.test_ingest_dedup import dedup_endpoint, send
from tests.integration.test_ingest_signatures import SECRET, WRONG, signed_endpoint


def only(delta: Delta, result: str) -> None:
    """Exactly one request was counted, with `result`, and timed once."""
    moved = {s: v for s, v in delta.changes().items() if not s[0].endswith("_bucket")}
    assert moved == {received(result): 1, INGEST_COUNT: 1}


async def test_accepted_request(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    delta = Delta()

    assert (await client.post(url(endpoint), content=b"x")).status_code == 202

    only(delta, "accepted")


async def test_duplicate_is_not_accepted(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await dedup_endpoint(admin_client)
    assert (await send(client, endpoint, "evt_1")).status_code == 202
    delta = Delta()

    assert (await send(client, endpoint, "evt_1")).status_code == 200

    only(delta, "duplicate")


async def test_unknown_disabled_and_revoked_tokens(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    disabled = await create_endpoint(admin_client)
    revoked = await create_endpoint(admin_client)
    await set_status(admin_client, disabled, "disabled")
    await set_status(admin_client, revoked, "revoked")
    delta = Delta()

    for path in (url(disabled), url(revoked), "/ingest/unknown-token-xyz"):
        assert (await client.post(path, content=b"x")).status_code == 404

    assert delta.of(received("not_found")) == 3
    assert delta.of(INGEST_COUNT) == 3


async def test_path_below_an_ingest_url(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    delta = Delta()

    assert (await client.post(url(endpoint) + "/extra", content=b"x")).status_code == 404

    only(delta, "not_found")


async def test_oversized_body(
    client: AsyncClient,
    admin_client: AsyncClient,
    small_limit: None,  # noqa: F811
) -> None:
    endpoint = await create_endpoint(admin_client)
    delta = Delta()

    assert (await client.post(url(endpoint), content=b"x" * 2048)).status_code == 413

    only(delta, "too_large")


async def test_wrong_signature(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await signed_endpoint(admin_client)
    delta = Delta()

    response = await client.post(url(endpoint), headers={"X-Signature": f"sha256={WRONG}"})

    assert response.status_code == 401
    only(delta, "signature_rejected")


async def test_unreadable_signature_secret(
    app: FastAPI, client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await signed_endpoint(admin_client)
    other = Fernet(Fernet.generate_key()).encrypt(SECRET.encode())
    async with app.state.engine.begin() as connection:
        await connection.execute(
            text("UPDATE ingest_endpoints SET signature_secret_encrypted = :secret"),
            {"secret": other},
        )
    delta = Delta()

    assert (await client.post(url(endpoint), content=b"x")).status_code == 500

    only(delta, "error")


async def test_storing_that_fails_unexpectedly_counts_an_error(
    app: FastAPI,
    admin_client: AsyncClient,
    monkeypatch: object,
) -> None:
    endpoint = await create_endpoint(admin_client)

    async def fail(*args: object) -> None:
        raise RuntimeError("storing failed")

    monkeypatch.setattr(service, "_insert_unless_known", fail)  # type: ignore[attr-defined]
    delta = Delta()
    # Starlette re-raises after answering; ask for the 500 instead.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as failing:
        assert (await failing.post(url(endpoint), content=b"x")).status_code == 500

    # `accepted` never moved: the count happens after the commit.
    only(delta, "error")


async def test_wrong_method_is_not_counted(client: AsyncClient, admin_client: AsyncClient) -> None:
    endpoint = await create_endpoint(admin_client)
    delta = Delta()

    assert (await client.get(url(endpoint))).status_code == 405

    assert delta.changes() == {}


async def test_two_counted_requests_add_two_observations(
    client: AsyncClient, admin_client: AsyncClient
) -> None:
    endpoint = await create_endpoint(admin_client)
    delta = Delta()

    assert (await client.post(url(endpoint), content=b"x")).status_code == 202
    assert (await client.post("/ingest/unknown-token-xyz", content=b"x")).status_code == 404

    assert delta.of(INGEST_COUNT) == 2
    # Each observation lands in the `+Inf` bucket, at least.
    assert sum(bucket_counts(delta.changes(), "webhook_ingest_duration_seconds").values()) >= 2
