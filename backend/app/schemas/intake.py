"""Client intake for sizing (Phase 7). Same shape whether typed into the form or extracted by Claude."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ERPNext/Frappe HR areas that change the load profile. "other" covers anything else.
MODULES = [
    "accounting", "selling", "buying", "stock", "manufacturing", "projects", "crm", "assets",
    "quality", "support", "website", "ecommerce", "pos", "hr", "payroll", "other",
]
Module = Literal[
    "accounting", "selling", "buying", "stock", "manufacturing", "projects", "crm", "assets",
    "quality", "support", "website", "ecommerce", "pos", "hr", "payroll", "other",
]
JobLoad = Literal["low", "medium", "high"]


class IntakeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    total_users: int = Field(ge=1, le=100_000, description="Named users who will have a login")
    concurrent_users: int = Field(ge=1, le=100_000, description="Users active at the busiest time")
    modules: list[Module] = Field(default_factory=lambda: ["accounting"])
    integrations: list[str] = Field(default_factory=list, max_length=50,
                                    description="Systems integrated via API (payment gateway, e-commerce, bank, ...)")
    background_jobs: JobLoad = Field(default="medium",
                                     description="Imports, scheduled reports, bulk emails, integrations polling")
    data_volume_gb: float = Field(default=5, ge=0, le=100_000, description="Current database + files, GB")
    yearly_growth_gb: float = Field(default=5, ge=0, le=100_000, description="Expected growth per year, GB")
    transactions_per_day: int | None = Field(default=None, ge=0, le=100_000_000)
    production: bool = True
    high_availability: bool = Field(default=False, description="Must keep running if one app server fails")
    frappe_version: str | None = None
    notes: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def _concurrency(self):
        if self.concurrent_users > self.total_users:
            raise ValueError("concurrent_users can't be more than total_users")
        self.integrations = [i for i in dict.fromkeys(x.strip() for x in self.integrations) if i]
        return self


class IntakeCreate(BaseModel):
    client_id: str
    name: str = Field(min_length=1, max_length=255)
    source: Literal["form", "claude"] = "form"
    data: IntakeSpec


class ExtractRequest(BaseModel):
    text: str = Field(min_length=20, max_length=50_000, description="Pasted client notes or emails")
    # Whose Anthropic key to use (the client's own, else the all-clients key).
    client_id: str | None = None
