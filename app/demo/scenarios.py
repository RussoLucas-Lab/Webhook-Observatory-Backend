"""The three things a demo visitor can make happen, and the fixed data behind them.

Every payload and header here is written by the server: nothing a visitor sends ends up in one.
"""

import json
import random
import uuid
from dataclasses import dataclass
from enum import StrEnum

# Every demo row has the id `demo_id(name)`, so seeding again finds it instead of duplicating it.
DEMO_NAMESPACE = uuid.UUID("8d0e6a2c-4f1b-4c7e-9a35-2b7d1e90c4a1")

CONTENT_TYPE = "application/json"
USER_AGENT = "DemoStore-Webhooks/1.0"


def demo_id(name: str) -> uuid.UUID:
    return uuid.uuid5(DEMO_NAMESPACE, name)


class DemoScenario(StrEnum):
    SUCCESS = "success"
    RECOVERS = "recovers"
    DEAD_LETTER = "dead_letter"


@dataclass(frozen=True)
class Scenario:
    key: DemoScenario
    endpoint_name: str
    destination_name: str
    max_attempts: int
    event_type: str
    # HTTP status of each attempt, in the seeded history. The receivers answer the same way.
    statuses: tuple[int, ...]

    @property
    def endpoint_id(self) -> uuid.UUID:
        return demo_id(f"endpoint:{self.key}")

    @property
    def destination_id(self) -> uuid.UUID:
        return demo_id(f"destination:{self.key}")


PROJECT_ID = demo_id("project")
PROJECT_NAME = "Demo Store"
PROJECT_DESCRIPTION = (
    "Generated data for the public demo: no real shop, customer or payment is behind it."
)

SCENARIOS: dict[DemoScenario, Scenario] = {
    scenario.key: scenario
    for scenario in (
        Scenario(DemoScenario.SUCCESS, "Orders", "Orders service", 5, "order.created", (200,)),
        Scenario(
            DemoScenario.RECOVERS,
            "Payments",
            "Billing service",
            5,
            "payment.succeeded",
            (503, 503, 200),
        ),
        Scenario(
            DemoScenario.DEAD_LETTER,
            "Inventory",
            "Legacy ERP",
            3,
            "inventory.updated",
            (503, 503, 503),
        ),
    )
}


def build_body(scenario: Scenario, rng: random.Random) -> bytes:
    """A fixed template with random ids and amounts."""
    data: dict[str, object] = {"order_id": f"ord_{rng.randrange(10**8):08d}"}
    match scenario.key:
        case DemoScenario.SUCCESS:
            data |= {"total_cents": rng.randrange(500, 50_000), "items": rng.randint(1, 6)}
        case DemoScenario.RECOVERS:
            data |= {"amount_cents": rng.randrange(500, 50_000), "currency": "EUR"}
        case DemoScenario.DEAD_LETTER:
            data |= {"sku": f"SKU-{rng.randrange(1000):03d}", "stock": rng.randrange(0, 200)}
    payload = {
        "id": f"evt_{rng.randrange(10**12):012d}",
        "type": scenario.event_type,
        "data": data,
    }
    return json.dumps(payload).encode()


def build_headers(body: bytes) -> list[tuple[bytes, bytes]]:
    """What the imaginary shop would have sent."""
    return [
        (b"content-type", CONTENT_TYPE.encode()),
        (b"content-length", str(len(body)).encode()),
        (b"user-agent", USER_AGENT.encode()),
    ]
