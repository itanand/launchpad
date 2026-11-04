import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk, str_enum
from app.models.enums import SecretKind


class Secret(UUIDPk, Timestamps, Base):
    """An encrypted secret. `ciphertext` is never serialized to the API or logs."""

    __tablename__ = "secrets"

    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), index=True
    )
    # Null for client-wide secrets (e.g. the client's SSH key).
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[SecretKind] = mapped_column(str_enum(SecretKind, "secret_kind"))
    name: Mapped[str] = mapped_column(String(255))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    client: Mapped["Client"] = relationship(back_populates="secrets")  # noqa: F821

    def __repr__(self) -> str:  # never include ciphertext
        return f"<Secret id={self.id} kind={self.kind} name={self.name!r}>"
