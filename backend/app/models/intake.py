import uuid

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class Intake(UUIDPk, Timestamps, Base):
    """Client sizing intake (Phase 7): what the client needs, and the recommendation for it."""

    __tablename__ = "intakes"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # IntakeSpec fields (app/schemas/intake.py).
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    # Output of app/services/sizing.recommend(), stored so it doesn't change if the rules do.
    recommendation: Mapped[dict] = mapped_column(JSON, default=dict)
    # "form" or "claude" (extracted from pasted notes, then reviewed by an engineer).
    source: Mapped[str] = mapped_column(String(16), default="form")
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    client: Mapped["Client"] = relationship()  # noqa: F821
