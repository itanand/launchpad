from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    ai,
    alerts,
    audit,
    auth,
    clients,
    dashboard,
    day2,
    deployments,
    health,
    hosting,
    iac,
    intakes,
    integrations,
    migrations,
    monitoring,
    projects,
    inventory,
    optimization,
    portal,
    portal_admin,
    pricing,
    reports,
    runs,
    security,
    shield,
    users,
)
from app.core.config import get_settings

settings = get_settings()

app = FastAPI(
    title="Launchpad API",
    version="0.1.0",
    docs_url="/api/docs" if settings.app_env != "production" else None,
    openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
)

if settings.cors_origin_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

api = APIRouter(prefix="/api")
api.include_router(health.router)
api.include_router(auth.router)
api.include_router(users.router)
api.include_router(clients.router)
api.include_router(deployments.router)
api.include_router(inventory.router)
api.include_router(runs.router)
api.include_router(reports.router)
api.include_router(audit.router)
api.include_router(intakes.router)
api.include_router(pricing.router)
api.include_router(optimization.router)
api.include_router(integrations.router)
api.include_router(dashboard.router)
api.include_router(monitoring.router)
api.include_router(projects.router)
api.include_router(alerts.router)
api.include_router(iac.router)
api.include_router(ai.router)
api.include_router(security.router)
api.include_router(hosting.router)
api.include_router(migrations.router)
api.include_router(day2.router)
api.include_router(shield.router)
api.include_router(shield.apps_router)
api.include_router(portal.router)
api.include_router(portal_admin.router)
app.include_router(api)
