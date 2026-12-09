from app.deliveries.models import DeliveryStatus
from app.worker.retention import NON_TERMINAL_STATUSES


def test_every_other_status_than_the_terminal_ones_keeps_an_event() -> None:
    terminal = {DeliveryStatus.SUCCEEDED, DeliveryStatus.DEAD_LETTER, DeliveryStatus.CANCELLED}

    assert set(NON_TERMINAL_STATUSES) == set(DeliveryStatus) - terminal
