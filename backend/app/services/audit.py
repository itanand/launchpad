from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AuditLog, User


class AuditAction:
    LOGIN_SUCCESS = "auth.login"
    LOGIN_FAILED = "auth.login_failed"
    LOGOUT = "auth.logout"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"
    # Phase 17: access and accounts
    LOGIN_2FA_FAILED = "auth.2fa_failed"
    LOGIN_2FA_LOCKED = "auth.2fa_locked"
    LOGIN_SSO_FAILED = "auth.sso_failed"
    LOGIN_BLOCKED_NETWORK = "auth.blocked_network"
    LOGIN_NEW_LOCATION = "auth.new_location"
    # Phase 21: client portal
    PORTAL_POLICY_SAVED = "portal.policy_saved"  # a launch policy approved (or changed: a new approval)
    PORTAL_POLICY_DISABLED = "portal.policy_disabled"
    PORTAL_REQUESTED = "portal.request_created"  # site launch, app, delete, backup asked for by a client user
    PORTAL_REFUSED = "portal.request_refused"
    PORTAL_STARTED = "portal.request_started"  # the change started under the launch policy's approval
    PORTAL_COMPLETED = "portal.request_completed"
    PORTAL_FAILED = "portal.request_failed"
    PORTAL_RETRIED = "portal.request_retried"
    PORTAL_CLOSED = "portal.request_closed"
    PORTAL_USER_INVITED = "portal.user_invited"
    PORTAL_USER_UPDATED = "portal.user_updated"
    # Phase 20: Shield
    SHIELD_LOOKUP = "shield.lookup"
    SHIELD_SCAN_STARTED = "shield.scan_started"
    SHIELD_SCAN_REFUSED = "shield.scan_refused"
    SHIELD_SCOPE_ADDED = "shield.scope_added"
    SHIELD_SCOPE_REMOVED = "shield.scope_removed"
    SHIELD_SCHEDULE_UPDATED = "shield.schedule_updated"
    SHIELD_FINDING_SUPPRESSED = "shield.finding_suppressed"
    SHIELD_SUPPRESSION_REMOVED = "shield.suppression_removed"
    SHIELD_CODE_CHECK_STARTED = "shield.code_check_started"
    SHIELD_DAST_APPROVED = "shield.dast_approved"
    SHIELD_STATUS_TOKEN_SET = "shield.status_token_set"
    PASSWORD_CHANGED = "user.password_changed"
    TWO_FACTOR_ENABLED = "user.2fa_enabled"
    TWO_FACTOR_DISABLED = "user.2fa_disabled"
    TWO_FACTOR_RESET = "user.2fa_reset"
    RECOVERY_CODES_REGENERATED = "user.recovery_codes_regenerated"
    RECOVERY_CODE_USED = "auth.recovery_code_used"
    SESSION_REVOKED = "session.revoked"
    SESSIONS_REVOKED_ALL = "session.revoked_all"
    CLIENT_ACCESS_CHANGED = "user.client_access_changed"
    SECRET_ACCESSED = "secret.accessed"
    SECRET_CREATED = "secret.created"
    SECRET_ROTATED = "secret.rotated"
    CLIENT_CREATED = "client.created"
    CLIENT_UPDATED = "client.updated"
    DEPLOYMENT_CREATED = "deployment.created"
    DEPLOYMENT_DELETED = "deployment.deleted"
    DEPLOYMENT_UPDATED = "deployment.updated"
    PROJECT_CREATED = "project.created"
    PROJECT_UPDATED = "project.updated"
    PROJECT_DELETED = "project.deleted"
    RUN_STARTED = "run.started"
    RUN_APPROVED = "run.approved"
    RUN_RESUMED = "run.resumed"
    RUN_LOG_DOWNLOADED = "run.log_downloaded"
    REPORT_DOWNLOADED = "report.downloaded"
    AUDIT_VIEWED = "audit.viewed"
    INTAKE_CREATED = "intake.created"
    INTAKE_EXTRACTED = "intake.extracted"
    PRICING_REFRESHED = "pricing.refreshed"
    ESTIMATE_EXPORTED = "estimate.exported"
    SERVER_UPDATED = "server.updated"
    INTEGRATION_UPDATED = "integration.updated"
    AGENT_REGISTERED = "agent.registered"
    AGENT_ROTATED = "agent.rotated"
    AGENT_REVOKED = "agent.revoked"
    ALERT_RULES_UPDATED = "alert.rules_updated"
    ALERT_TEST_SENT = "alert.test_sent"
    ALERTS_EVALUATED = "alert.evaluated"
    INCIDENT_ACKNOWLEDGED = "incident.acknowledged"
    INCIDENT_RESOLVED = "incident.resolved"
    INCIDENT_NOTE_ADDED = "incident.note_added"
    CLOUD_ACCOUNT_CREATED = "cloud_account.created"
    CLOUD_ACCOUNT_UPDATED = "cloud_account.updated"
    CLOUD_ACCOUNT_DELETED = "cloud_account.deleted"
    INFRA_STACK_CREATED = "infra_stack.created"
    INFRA_STACK_UPDATED = "infra_stack.updated"
    INFRA_STACK_DELETED = "infra_stack.deleted"
    INFRA_PLAN_STARTED = "infra.plan_started"
    INFRA_APPROVED = "infra.approved"
    INFRA_CODE_DOWNLOADED = "infra.code_downloaded"
    INFRA_LOG_DOWNLOADED = "infra.log_downloaded"
    AI_INVESTIGATION_STARTED = "ai.investigation_started"
    AI_FEEDBACK_GIVEN = "ai.feedback_given"
    AI_REMEDIATION_PREPARED = "ai.remediation_prepared"
    PRICE_LIST_UPDATED = "price_list.updated"
    PRICE_LIST_DELETED = "price_list.deleted"
    HOSTING_SETUP_CREATED = "hosting.setup_created"
    HOSTING_SETUP_DELETED = "hosting.setup_deleted"
    HOSTING_APP_CREATED = "hosting.app_created"
    HOSTING_APP_UPDATED = "hosting.app_updated"
    HOSTING_ENV_UPDATED = "hosting.env_updated"
    HOSTING_DEPLOY_REQUESTED = "hosting.deploy_requested"
    HOSTING_DEPLOY_APPROVED = "hosting.deploy_approved"
    HOSTING_DEPLOY_CANCELLED = "hosting.deploy_cancelled"
    HOSTING_ACTION = "hosting.action"
    HOSTING_WEBHOOK = "hosting.webhook"
    HOSTING_KEY_CREATED = "hosting.deploy_key_created"
    MIGRATION_CREATED = "migration.created"
    MIGRATION_UPDATED = "migration.updated"
    MIGRATION_DELETED = "migration.deleted"


def record(
    db: Session,
    action: str,
    *,
    actor: User | None = None,
    actor_email: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    details: dict | None = None,
    request: Request | None = None,
) -> AuditLog:
    """Add an audit entry to the session. The caller commits."""
    entry = AuditLog(
        action=action,
        actor_id=actor.id if actor else None,
        actor_email=actor.email if actor else actor_email,
        target_type=target_type,
        target_id=target_id,
        details=details or {},
        ip_address=request.client.host if request and request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:512] if request else None,
    )
    db.add(entry)
    return entry
