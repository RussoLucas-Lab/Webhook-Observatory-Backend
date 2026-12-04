"""create ingest endpoints

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

endpoint_status = sa.Enum("active", "disabled", "revoked", name="endpoint_status")


def upgrade() -> None:
    op.create_table(
        "ingest_endpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=8), nullable=False),
        # Creating the table also creates the enum type.
        sa.Column("status", endpoint_status, server_default="active", nullable=False),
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
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'revoked') = (revoked_at IS NOT NULL)",
            name=op.f("ck_ingest_endpoints_revoked_at_matches_status"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_ingest_endpoints_project_id_projects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingest_endpoints")),
    )
    op.create_index(
        "uq_ingest_endpoints_token_hash", "ingest_endpoints", ["token_hash"], unique=True
    )
    op.create_index(
        "ix_ingest_endpoints_project_id_created_at_id",
        "ingest_endpoints",
        ["project_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )


def downgrade() -> None:
    # Dropping the table drops its indexes, but not the enum type.
    op.drop_table("ingest_endpoints")
    endpoint_status.drop(op.get_bind())
