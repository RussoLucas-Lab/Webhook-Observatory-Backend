from app.deliveries.models import DeliveryStatus
from app.deliveries.schemas import DeliveryStatusCounts
from app.events.schemas import OverallDeliveryStatus
from app.main import app


def test_there_is_a_count_for_every_delivery_status() -> None:
    # A new status without a field here would be silently left out of the summary.
    assert set(DeliveryStatusCounts.model_fields) == {status.value for status in DeliveryStatus}


def test_overall_status_values() -> None:
    assert [status.value for status in OverallDeliveryStatus] == [
        "no_deliveries",
        "failed",
        "in_progress",
        "succeeded",
        "cancelled",
    ]


def test_published_schema_names_are_unique() -> None:
    # Two models with one name make FastAPI publish both under module paths, which renames the
    # types a generated client already uses.
    assert not [name for name in app.openapi()["components"]["schemas"] if "__" in name]
