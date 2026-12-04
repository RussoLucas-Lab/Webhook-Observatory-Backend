"""create events

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_id", sa.Uuid(), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("raw_body", sa.LargeBinary(), nullable=False),
        sa.Column("body_size", sa.Integer(), nullable=False),
        sa.Column("headers", postgresql.JSONB(), nullable=False),
        sa.Column("query_params", postgresql.JSONB(), nullable=False),
        sa.Column("source_ip", postgresql.INET(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "body_size = octet_length(raw_body)", name=op.f("ck_events_body_size_matches")
        ),
        sa.ForeignKeyConstraint(
            ["endpoint_id"],
            ["ingest_endpoints.id"],
            name=op.f("fk_events_endpoint_id_ingest_endpoints"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_events")),
    )
    op.create_index(
        "ix_events_endpoint_id_received_at_id",
        "events",
        ["endpoint_id", sa.text("received_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_events_received_at_id",
        "events",
        [sa.text("received_at DESC"), sa.text("id DESC")],
    )


def downgrade() -> None:
    # Dropping the table drops its indexes. No enum types to clean up.
    op.drop_table("events")
