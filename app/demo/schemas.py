"""Request and response of `POST /demo/webhooks`."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.demo.scenarios import DemoScenario


class DemoWebhookCreate(BaseModel):
    # A visitor chooses a scenario and writes nothing else.
    model_config = ConfigDict(extra="forbid")

    scenario: DemoScenario


class DemoWebhookAccepted(BaseModel):
    event_id: UUID
    scenario: DemoScenario
