"""add event deduplication

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08

Existing endpoints get no event id header and existing events no id, so nothing changes for them.
Building the unique index scans `events` and blocks writes to it meanwhile; it starts empty, so
this is short. The downgrade discards the stored ids.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ingest_endpoints", sa.Column("event_id_header", sa.String(length=100), nullable=True)
    )
    op.add_column("events", sa.Column("external_event_id", sa.String(length=255), nullable=True))
    # Written by hand: autogenerate does not detect check constraints.
    op.create_check_constraint(
        op.f("ck_events_external_event_id_not_empty"), "events", "external_event_id <> ''"
    )
    op.create_index(
        "uq_events_external_event_id_endpoint_id",
        "events",
        ["external_event_id", "endpoint_id"],
        unique=True,
        postgresql_where=sa.text("external_event_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_events_external_event_id_endpoint_id", table_name="events")
    op.drop_constraint(op.f("ck_events_external_event_id_not_empty"), "events", type_="check")
    op.drop_column("events", "external_event_id")
    op.drop_column("ingest_endpoints", "event_id_header")
