"""initial

Revision ID: 0001
Revises:
Create Date: 2026-12-03

Empty on purpose: it anchors the revision chain and creates `alembic_version`.
"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
