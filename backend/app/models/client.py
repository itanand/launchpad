import uuid

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class Client(UUIDPk, Timestamps, Base):
    __tablename__ = "clients"

    name: Mapped[str] = mapped_column(String(255), unique=True)
    # Short slug used in hostnames, key comments, report names.
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    contact_name: Mapped[str | None] = mapped_column(String(255))
    contact_email: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    deployments: Mapped[list["Deployment"]] = relationship(  # noqa: F821
        back_populates="client", cascade="all, delete-orphan"
    )
    secrets: Mapped[list["Secret"]] = relationship(  # noqa: F821
        back_populates="client", cascade="all, delete-orphan"
    )
