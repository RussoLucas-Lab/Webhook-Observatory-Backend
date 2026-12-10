"""index delivery attempts started at

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10

Statistics select attempts by time window. Building the index blocks attempt inserts meanwhile;
the table is bounded by retention, so this is short.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_delivery_attempts_started_at", "delivery_attempts", ["started_at"])


def downgrade() -> None:
    op.drop_index("ix_delivery_attempts_started_at", table_name="delivery_attempts")
