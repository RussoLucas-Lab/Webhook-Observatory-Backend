"""V1 demo from docs/product.md: fail, retry, dead letter, fix the URL, replay, succeed.

Local development only. Needs the Compose stack and ALLOW_PRIVATE_DESTINATIONS=true. Run it from
PowerShell, inside the `api` container, which already has the admin key:

    Get-Content scripts/v1_demo.py | docker compose exec -T api python -

Each run creates a new "Demo Payments" project. Never prints the admin key or the ingest token.
"""

import os
import sys
import time

import httpx

PAYLOAD = (
    b'{"id":"evt_demo_001","type":"payment.updated","created_at":"2026-01-15T12:30:00Z",'
    b'"data":{"payment_id":"pay_12345","status":"approved","amount":1499.90,"currency":"ARS"}}'
)
BASE = "http://localhost:8000"

api = httpx.Client(
    base_url=f"{BASE}/api/v1",
    headers={"Authorization": f"Bearer {os.environ['ADMIN_API_KEY']}"},
    timeout=15,
)


def call(method: str, path: str, expected: int, **kwargs):
    response = api.request(method, path, **kwargs)
    if response.status_code != expected:
        sys.exit(f"FAIL {method} {path}: {response.status_code} {response.text}")
    return response.json() if response.content else None


def check(condition: bool, label: str) -> None:
    print(f"  [{'ok' if condition else 'FAIL'}] {label}", flush=True)
    if not condition:
        sys.exit(1)


def wait_for(delivery_id: str, final: str, limit: float = 240) -> dict:
    started, seen = time.monotonic(), None
    while time.monotonic() - started < limit:
        delivery = call("GET", f"/deliveries/{delivery_id}", 200)
        state = (delivery["status"], delivery["attempt_count"])
        if state != seen:
            seen = state
            print(
                f"  t+{time.monotonic() - started:5.1f}s {delivery['status']:<16}"
                f" attempts={delivery['attempt_count']}/{delivery['max_attempts']}"
                f" next_attempt_at={delivery['next_attempt_at']}",
                flush=True,
            )
        if delivery["status"] == final:
            return delivery
        time.sleep(0.5)
    sys.exit(f"FAIL: delivery did not reach {final}")


def show_attempts(delivery_id: str) -> list[dict]:
    items = call("GET", f"/deliveries/{delivery_id}/attempts", 200)["items"]
    for a in items:
        print(
            f"    #{a['attempt_number']} {a['outcome']} http={a['http_status']}"
            f" error={a['error_code']} {a['duration_ms']}ms started={a['started_at']}"
        )
    return items


print("1. Project + ingest endpoint")
project = call("POST", "/projects", 201, json={"name": "Demo Payments"})
endpoint = call("POST", f"/projects/{project['id']}/endpoints", 201, json={"name": "payments"})
print(f"  project={project['id']} endpoint={endpoint['id']}")

print("2. Destination /status/500, linked")
destination = call(
    "POST",
    f"/projects/{project['id']}/destinations",
    201,
    json={"name": "httpbin", "url": "http://httpbin:8080/status/500"},
)
call("PUT", f"/endpoints/{endpoint['id']}/destinations/{destination['id']}", 204)

print("3. Send webhook")
sent = httpx.post(
    f"{BASE}/ingest/{endpoint['token']}",
    content=PAYLOAD,
    headers={"Content-Type": "application/json", "Authorization": "Bearer fake-sender-secret"},
    timeout=15,
)
check(sent.status_code == 202, f"202 in {sent.elapsed.total_seconds() * 1000:.0f}ms")
event_id = sent.json()["event_id"]

print("4. Inspect event")
event = call("GET", f"/events/{event_id}", 200)
print(f"  received_at={event['received_at']} size={event['body_size']}")
print(f"  headers={event['headers']}")
raw = api.get(f"/events/{event_id}/body")
check(raw.content == PAYLOAD, "stored body is byte-exact")
check("fake-sender-secret" not in str(event["headers"]), "sender Authorization is redacted")
check(len(event["deliveries"]) == 1, "one delivery created")
first = event["deliveries"][0]["id"]

print("5-6. Retries until dead letter")
dead = wait_for(first, "dead_letter")
check(dead["dead_letter_reason"] == "max_attempts_exhausted", "reason max_attempts_exhausted")
check(len(show_attempts(first)) == dead["max_attempts"], "one attempt row per attempt")

print("7. Fix destination URL")
call(
    "PATCH",
    f"/destinations/{destination['id']}",
    200,
    json={"url": "http://httpbin:8080/status/200"},
)

print("8. Replay")
before = call("GET", f"/deliveries/{first}", 200)
replay = call("POST", f"/events/{event_id}/replay", 201, json={"destination_id": destination["id"]})
check(replay["is_replay"] and replay["id"] != first, "new delivery with is_replay=true")
wait_for(replay["id"], "succeeded", limit=30)
show_attempts(replay["id"])
check(call("GET", f"/deliveries/{first}", 200) == before, "original delivery unchanged")
check(api.get(f"/events/{event_id}/body").content == PAYLOAD, "original event unchanged")
print("V1 demo PASSED")
