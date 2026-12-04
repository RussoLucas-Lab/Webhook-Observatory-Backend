"""create destinations

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

destination_status = sa.Enum("active", "disabled", name="destination_status")


def upgrade() -> None:
    op.create_table(
        "destinations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        # Creating the table also creates the enum type.
        sa.Column("status", destination_status, server_default="active", nullable=False),
        sa.Column("timeout_ms", sa.Integer(), server_default="10000", nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), server_default="5", nullable=False),
        sa.Column("auth_header_name", sa.String(length=100), nullable=True),
        sa.Column("auth_header_value_encrypted", sa.LargeBinary(), nullable=True),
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
        sa.CheckConstraint(
            "timeout_ms BETWEEN 1000 AND 30000",
            name=op.f("ck_destinations_timeout_ms_range"),
        ),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 10",
            name=op.f("ck_destinations_max_attempts_range"),
        ),
        sa.CheckConstraint(
            "(auth_header_name IS NULL) = (auth_header_value_encrypted IS NULL)",
            name=op.f("ck_destinations_auth_header_pair"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_destinations_project_id_projects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_destinations")),
    )
    op.create_index(
        "ix_destinations_project_id_created_at_id",
        "destinations",
        ["project_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_table(
        "endpoint_destinations",
        sa.Column("endpoint_id", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["endpoint_id"],
            ["ingest_endpoints.id"],
            name=op.f("fk_endpoint_destinations_endpoint_id_ingest_endpoints"),
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_endpoint_destinations_destination_id_destinations"),
        ),
        sa.PrimaryKeyConstraint(
            "endpoint_id", "destination_id", name=op.f("pk_endpoint_destinations")
        ),
    )
    op.create_index(
        "ix_endpoint_destinations_endpoint_id_created_at_destination_id",
        "endpoint_destinations",
        ["endpoint_id", sa.text("created_at DESC"), sa.text("destination_id DESC")],
    )
    op.create_index(
        "ix_endpoint_destinations_destination_id", "endpoint_destinations", ["destination_id"]
    )


def downgrade() -> None:
    # Dropping a table drops its indexes, but not the enum type.
    op.drop_table("endpoint_destinations")
    op.drop_table("destinations")
    destination_status.drop(op.get_bind())
