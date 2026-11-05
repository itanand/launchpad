import uuid

from sqlalchemy import ForeignKey, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk


class IntegrationSetting(UUIDPk, Timestamps, Base):
    """One integration setting (Anthropic key, pricing credentials, monitoring IPs...).

    `client_id` NULL = applies to all clients (admin only); set = this client only (overrides
    the all-clients value). Secret values live in `ciphertext` (Fernet) and are never returned;
    plain values (regions, model name) live in `value`. Resolution: client -> all clients -> env.
    """

    __tablename__ = "integration_settings"
    __table_args__ = (UniqueConstraint("client_id", "key", name="uq_integration_settings_client_key"),)

    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[str | None] = mapped_column(Text)
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    def __repr__(self) -> str:  # never include values
        return f"<IntegrationSetting client={self.client_id} key={self.key}>"
