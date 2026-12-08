"""add endpoint signature settings

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08

Existing endpoints get no secret and the default header, so they behave as before. The downgrade
destroys the stored signature secrets.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ingest_endpoints",
        sa.Column("signature_secret_encrypted", sa.LargeBinary(), nullable=True),
    )
    # A constant default: PostgreSQL adds the column without rewriting the table.
    op.add_column(
        "ingest_endpoints",
        sa.Column(
            "signature_header", sa.String(length=100), server_default="X-Signature", nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("ingest_endpoints", "signature_header")
    op.drop_column("ingest_endpoints", "signature_secret_encrypted")
