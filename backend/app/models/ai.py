import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk, utcnow


class AIInvestigation(UUIDPk, Timestamps, Base):
    """One AI investigation of one incident (Phase 11). Kept as history: the evidence package that was
    sent (masked), what came back, who asked, and the model that answered."""

    __tablename__ = "ai_investigations"

    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued | running | succeeded | failed
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | auto
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(64))
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)   # the masked package sent, items keyed E1..En
    result: Mapped[dict] = mapped_column(JSON, default=dict)     # validated findings (see services/investigate.py)
    error: Mapped[str | None] = mapped_column(Text)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)      # {input_tokens, output_tokens}


class AIFeedback(UUIDPk, Base):
    """An engineer's verdict on one part of an investigation: the whole, a cause or a recommendation."""

    __tablename__ = "ai_feedback"
    __table_args__ = (UniqueConstraint("investigation_id", "user_id", "target", name="uq_ai_feedback_inv_user_target"),)

    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_investigations.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    user_email: Mapped[str | None] = mapped_column(String(255))
    target: Mapped[str] = mapped_column(String(32))     # overall | cause:<n> | rec:<n>
    rating: Mapped[str] = mapped_column(String(16))     # helpful | partly | wrong
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
