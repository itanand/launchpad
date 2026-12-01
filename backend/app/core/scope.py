"""Per-client access (Phase 17): engineers see only the clients they're assigned to.

Enforced in one place instead of in every router: when a request is made by an engineer, the request's database
session carries the set of client ids they may see, and every ORM SELECT on that session gets extra WHERE criteria
for each client-owned table (directly through `client_id`, or through its deployment, server, site, incident, run,
app, stack or project). Rows of other clients behave as if they didn't exist, so lookups by id return 404 and lists
leave them out. Admins, Celery workers and agent requests have no scope and see everything.

A cross-client check that must see every row (for example "is this client name already taken?") passes
`execution_options={"skip_client_scope": True}` to that single query.
"""

from collections.abc import Iterable

from sqlalchemy import event, or_, select
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app import models as m

SCOPE_KEY = "client_scope"
SKIP_OPTION = "skip_client_scope"


def set_scope(db: Session, client_ids: Iterable) -> None:
    db.info[SCOPE_KEY] = frozenset(client_ids)


def clear_scope(db: Session) -> None:
    db.info.pop(SCOPE_KEY, None)


def scope_of(db: Session) -> frozenset | None:
    return db.info.get(SCOPE_KEY)


def _criteria(ids: tuple) -> list:
    deployments = select(m.Deployment.id).where(m.Deployment.client_id.in_(ids))
    servers = select(m.Server.id).where(m.Server.deployment_id.in_(deployments))
    sites = select(m.FrappeSite.id).where(m.FrappeSite.deployment_id.in_(deployments))
    incidents = select(m.Incident.id).where(m.Incident.client_id.in_(ids))
    investigations = select(m.AIInvestigation.id).where(m.AIInvestigation.incident_id.in_(incidents))
    runs = select(m.Run.id).where(m.Run.deployment_id.in_(deployments))
    apps = select(m.HostingApp.id).where(m.HostingApp.client_id.in_(ids))
    stacks = select(m.InfraStack.id).where(m.InfraStack.client_id.in_(ids))
    projects = select(m.Project.id).where(m.Project.client_id.in_(ids))

    rules = [
        (m.Client, m.Client.id.in_(ids)),
        # Owned directly by a client.
        *((model, model.client_id.in_(ids)) for model in (
            m.Deployment, m.Project, m.Intake, m.CloudAccount, m.InfraStack, m.HostingApp, m.SiteMigration,
            m.Secret, m.Incident,
            # Shield (Phase 20)
            m.ScanTarget, m.ExposureScan, m.ScanSchedule, m.CodeCheck, m.FindingSuppression, m.ShieldScore,
            # Client portal (Phase 21)
            m.LaunchPolicy, m.PortalRequest,
        )),
        # Client-specific settings; the global defaults (client_id NULL) stay visible.
        *((model, or_(model.client_id.is_(None), model.client_id.in_(ids))) for model in (
            m.AlertRuleSetting, m.IntegrationSetting,
        )),
        # Through the deployment.
        *((model, model.deployment_id.in_(deployments)) for model in (
            m.Server, m.Run, m.FrappeBench, m.FrappeSite, m.SiteCertificate, m.SiteUptime,
        )),
        # Through the server.
        *((model, model.server_id.in_(servers)) for model in (
            m.MonitoringAgent, m.MetricSample, m.MetricRollup, m.ServerMonthlyUsage, m.ServerSecurityState,
            m.FrappeSample,
        )),
        # Through the site, incident, investigation, run, app, stack or project.
        (m.FrappeBackup, m.FrappeBackup.site_id.in_(sites)),
        (m.FrappeVersionEvent, m.FrappeVersionEvent.site_id.in_(sites)),
        (m.IncidentEvent, m.IncidentEvent.incident_id.in_(incidents)),
        (m.AIInvestigation, m.AIInvestigation.incident_id.in_(incidents)),
        (m.AIFeedback, m.AIFeedback.investigation_id.in_(investigations)),
        (m.RunStep, m.RunStep.run_id.in_(runs)),
        *((model, model.app_id.in_(apps)) for model in (m.HostingRelease, m.HostingAddon, m.HostingAppState)),
        (m.InfraRun, m.InfraRun.stack_id.in_(stacks)),
        (m.ProjectStage, m.ProjectStage.project_id.in_(projects)),
        (m.UserClientAccess, m.UserClientAccess.client_id.in_(ids)),
    ]
    return [with_loader_criteria(model, crit, include_aliases=True) for model, crit in rules]


@event.listens_for(Session, "do_orm_execute")
def _apply_client_scope(state: ORMExecuteState) -> None:
    scope = state.session.info.get(SCOPE_KEY)
    if scope is None or not state.is_select or state.is_column_load:
        return
    if state.execution_options.get(SKIP_OPTION):
        return
    state.statement = state.statement.options(*_criteria(tuple(scope)))


def assigned_client_ids(db: Session, user_id) -> list:
    return list(db.scalars(
        select(m.UserClientAccess.client_id).where(m.UserClientAccess.user_id == user_id),
        execution_options={SKIP_OPTION: True},
    ))
