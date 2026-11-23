import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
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
    # Public half of the client's ed25519 key (the private half is an encrypted Secret).
    ssh_public_key: Mapped[str | None] = mapped_column(Text)
    ssh_key_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Phase 18: public half of the client's git deploy key (read-only access to private repos).
    git_deploy_public_key: Mapped[str | None] = mapped_column(Text)

    deployments: Mapped[list["Deployment"]] = relationship(  # noqa: F821
        back_populates="client", cascade="all, delete-orphan"
    )
    projects: Mapped[list["Project"]] = relationship(  # noqa: F821
        back_populates="client", cascade="all, delete-orphan", order_by="Project.name"
    )
    secrets: Mapped[list["Secret"]] = relationship(  # noqa: F821
        back_populates="client", cascade="all, delete-orphan"
    )
