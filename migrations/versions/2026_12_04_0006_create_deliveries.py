"""create deliveries

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# All values now: adding one later cannot be used in the transaction that adds it.
delivery_status = sa.Enum(
    "pending",
    "processing",
    "retry_scheduled",
    "succeeded",
    "dead_letter",
    "cancelled",
    name="delivery_status",
)
attempt_outcome = sa.Enum(
    "in_progress",
    "success",
    "retryable_error",
    "permanent_error",
    "abandoned",
    name="attempt_outcome",
)


def upgrade() -> None:
    op.create_table(
        "deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        # Creating the table also creates the enum type.
        sa.Column("status", delivery_status, server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=80), nullable=True),
        sa.Column("dead_letter_reason", sa.String(length=40), nullable=True),
        sa.Column("is_replay", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 10",
            name=op.f("ck_deliveries_max_attempts_range"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name=op.f("ck_deliveries_attempt_count_range"),
        ),
        sa.CheckConstraint(
            "(status = 'processing') = (lease_expires_at IS NOT NULL)",
            name=op.f("ck_deliveries_lease_iff_processing"),
        ),
        sa.CheckConstraint(
            "(status IN ('succeeded', 'dead_letter', 'cancelled')) = (completed_at IS NOT NULL)",
            name=op.f("ck_deliveries_completed_iff_terminal"),
        ),
        sa.CheckConstraint(
            "(status = 'dead_letter') = (dead_letter_reason IS NOT NULL)",
            name=op.f("ck_deliveries_reason_iff_dead_letter"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.id"],
            name=op.f("fk_deliveries_event_id_events"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_deliveries_destination_id_destinations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deliveries")),
    )
    op.create_index(
        "ix_deliveries_due",
        "deliveries",
        ["next_attempt_at"],
        postgresql_where=sa.text("status IN ('pending', 'retry_scheduled')"),
    )
    op.create_index(
        "ix_deliveries_created_at_id",
        "deliveries",
        [sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_deliveries_event_id_created_at_id",
        "deliveries",
        ["event_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_deliveries_destination_id_created_at_id",
        "deliveries",
        ["destination_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "uq_deliveries_event_id_destination_id",
        "deliveries",
        ["event_id", "destination_id"],
        unique=True,
        postgresql_where=sa.text("NOT is_replay"),
    )
    op.create_table(
        "delivery_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.SmallInteger(), nullable=False),
        sa.Column("outcome", attempt_outcome, server_default="in_progress", nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("error_message", sa.String(length=200), nullable=True),
        sa.Column("response_excerpt", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "attempt_number >= 1",
            name=op.f("ck_delivery_attempts_attempt_number_positive"),
        ),
        sa.CheckConstraint(
            "(outcome = 'in_progress') = (finished_at IS NULL)",
            name=op.f("ck_delivery_attempts_finished_iff_not_in_progress"),
        ),
        sa.CheckConstraint(
            "duration_ms >= 0",
            name=op.f("ck_delivery_attempts_duration_non_negative"),
        ),
        sa.CheckConstraint(
            "char_length(response_excerpt) <= 2048",
            name=op.f("ck_delivery_attempts_excerpt_length"),
        ),
        sa.ForeignKeyConstraint(
            ["delivery_id"],
            ["deliveries.id"],
            name=op.f("fk_delivery_attempts_delivery_id_deliveries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_delivery_attempts")),
        sa.UniqueConstraint(
            "delivery_id",
            "attempt_number",
            name="uq_delivery_attempts_delivery_id_attempt_number",
        ),
    )


def downgrade() -> None:
    # Dropping a table drops its indexes, but not the enum types.
    op.drop_table("delivery_attempts")
    op.drop_table("deliveries")
    attempt_outcome.drop(op.get_bind())
    delivery_status.drop(op.get_bind())
