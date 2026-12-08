"""Ingest endpoints table."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class EndpointStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    REVOKED = "revoked"


class IngestEndpoint(Base):
    __tablename__ = "ingest_endpoints"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(120))
    # The token itself is never stored.
    token_hash: Mapped[str] = mapped_column(CHAR(64))
    token_prefix: Mapped[str] = mapped_column(String(8))
    # Encrypted, not hashed: checking an HMAC needs the secret itself. Null = no verification.
    signature_secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    signature_header: Mapped[str] = mapped_column(String(100), server_default="X-Signature")
    # Which request header carries the provider's event id. Null = no deduplication.
    event_id_header: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[EndpointStatus] = mapped_column(
        # values_callable: store 'active', not the Python member name 'ACTIVE'.
        Enum(
            EndpointStatus,
            name="endpoint_status",
            values_callable=lambda enum: [member.value for member in enum],
        ),
        server_default=EndpointStatus.ACTIVE.value,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def has_signature_secret(self) -> bool:
        return self.signature_secret_encrypted is not None

    __table_args__ = (
        CheckConstraint(
            "(status = 'revoked') = (revoked_at IS NOT NULL)", name="revoked_at_matches_status"
        ),
        # The ingest lookup path.
        Index("uq_ingest_endpoints_token_hash", token_hash, unique=True),
        # Matches the keyset listing query exactly, and indexes the foreign key.
        Index(
            "ix_ingest_endpoints_project_id_created_at_id",
            project_id,
            created_at.desc(),
            id.desc(),
        ),
    )
