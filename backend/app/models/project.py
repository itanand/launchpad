import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk

# New projects start with these stages; engineers can rename, add or remove them.
DEFAULT_STAGES: list[tuple[str, bool]] = [
    ("Production", True),
    ("UAT", False),
    ("Staging", False),
    ("Development", False),
]


class Project(UUIDPk, Timestamps, Base):
    """A piece of work for a client (e.g. "ERPNext rollout"). Holds stages, which hold setups."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("client_id", "name", name="uq_projects_client_name"),)

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    client: Mapped["Client"] = relationship(back_populates="projects")  # noqa: F821
    stages: Mapped[list["ProjectStage"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="ProjectStage.position"
    )


class ProjectStage(UUIDPk, Timestamps, Base):
    """One environment of a project (Production, UAT, ...). Production stages need an admin to approve runs."""

    __tablename__ = "project_stages"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_project_stages_project_name"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)
    is_production: Mapped[bool] = mapped_column(Boolean, default=False)

    project: Mapped["Project"] = relationship(back_populates="stages")
