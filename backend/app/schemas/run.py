import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import RunKind, RunStatus, RunStepStatus


class RunStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    position: int
    name: str
    status: RunStepStatus
    started_at: datetime | None
    finished_at: datetime | None
    log: str
    error_message: str | None


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    deployment_id: uuid.UUID
    kind: RunKind
    status: RunStatus
    requested_by_name: str | None = None
    approved_by_name: str | None = None
    approved_at: datetime | None = None
    plan_run_id: uuid.UUID | None = None
    resumed_from_run_id: uuid.UUID | None = None
    start_at_step: int | None = None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_summary: str | None
    summary: dict | None = None
    site_name: str | None = None
    client_name: str | None = None


class RunOut(RunSummary):
    result: dict | None
    steps: list[RunStepOut]
    # Security plans/runs (Phase 19): hardening tags, patch scope, downtime window. Never holds secrets.
    params: dict | None = None
