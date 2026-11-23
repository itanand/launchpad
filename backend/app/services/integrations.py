"""Integration settings: per client, for all clients, or from .env (in that order).

Admins set the all-clients values; any engineer can set a client's own values (e.g. that client's
cloud account, its Anthropic key, its regions). Secret values are encrypted with the same Fernet key
as other secrets, are write-only through the API, and every read for use is audited.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import User
from app.models.integration import IntegrationSetting
from app.services import audit, crypto
from app.services.audit import AuditAction


@dataclass(frozen=True)
class Key:
    name: str
    label: str
    group: str
    secret: bool
    env_attr: str
    help: str = ""
    min: int | None = None  # set for whole-number settings
    max: int | None = None
    choices: tuple[str, ...] | None = None


KEYS: list[Key] = [
    Key("AI_PROVIDER", "AI provider", "AI (Claude)", False, "ai_provider", "claude (the only provider today).",
        choices=("claude",)),
    Key("ANTHROPIC_API_KEY", "Anthropic API key", "AI (Claude)", True, "anthropic_api_key",
        "Used for intake drafts and incident investigations."),
    Key("INTAKE_MODEL", "Intake model", "AI (Claude)", False, "intake_model", "Default: claude-opus-5-5"),
    Key("INVESTIGATION_MODEL", "Investigation model", "AI (Claude)", False, "investigation_model",
        "Model for incident investigations. Default: claude-opus-5-5"),
    Key("AI_AUTO_INVESTIGATE", "Investigate automatically", "AI (Claude)", False, "ai_auto_investigate",
        "off (default), critical or all: start an investigation when an incident opens or escalates. "
        "Each one is an API call; masked evidence is sent to the provider.", choices=("off", "critical", "all")),
    Key("AWS_PRICING_ACCESS_KEY_ID", "AWS access key ID", "Cloud pricing", True, "aws_pricing_access_key_id",
        "IAM user with only pricing:GetProducts."),
    Key("AWS_PRICING_SECRET_ACCESS_KEY", "AWS secret access key", "Cloud pricing", True, "aws_pricing_secret_access_key"),
    Key("GCP_BILLING_API_KEY", "Google Cloud Billing API key", "Cloud pricing", True, "gcp_billing_api_key"),
    Key("DIGITALOCEAN_TOKEN", "DigitalOcean token (read-only)", "Cloud pricing", True, "digitalocean_token"),
    Key("HCLOUD_TOKEN", "Hetzner Cloud token (read-only)", "Cloud pricing", True, "hcloud_token"),
    Key("PRICING_REGIONS", "Pricing regions", "Cloud pricing", False, "pricing_regions",
        "provider=region, comma-separated, e.g. aws=ap-south-1,azure=centralindia"),
    Key("MONITORING_SCRAPE_IPS", "Monitoring scrape IPs", "Monitoring", False, "monitoring_scrape_ips",
        "IPs allowed to scrape node_exporter on this client's servers. Empty: local only, read over SSH."),
    Key("MONITORING_INTERVAL_SECONDS", "Agent report interval (seconds)", "Monitoring", False, "monitoring_interval_seconds",
        "How often each agent sends metrics. 15-3600; default 60. Agents pick up a change on their next report.", 15, 3600),
    Key("MONITORING_FRAPPE_INTERVAL_SECONDS", "Frappe probe interval (seconds)", "Monitoring", False,
        "monitoring_frappe_interval_seconds",
        "How often the agent on the primary app server checks sites, workers, queues, jobs and errors. 60-3600; default 300.",
        60, 3600),
    Key("MONITORING_RAW_RETENTION_DAYS", "Keep raw samples (days)", "Monitoring", False, "monitoring_raw_retention_days",
        "1-90; default 7.", 1, 90),
    Key("MONITORING_ROLLUP_RETENTION_DAYS", "Keep hourly rollups (days)", "Monitoring", False, "monitoring_rollup_retention_days",
        "7-730; default 90.", 7, 730),
    Key("SECURITY_AUTO_UPDATES", "Automatic security updates (non-production)", "Security", False, "security_auto_updates",
        "on (default): non-production servers install security updates by themselves, never rebooting. off: patch runs only. "
        "Production never updates automatically (D27).", choices=("on", "off")),
    Key("SECURITY_SCAN_INTERVAL_DAYS", "Scan every (days)", "Security", False, "security_scan_interval_days",
        "Scheduled security scan of every deployment. 0 turns it off; default 7.", 0, 90),
    Key("ALERT_NOTIFY_MIN_SEVERITY", "Notify from severity", "Alert notifications", False, "alert_notify_min_severity",
        "warning or critical (default). Resolutions are sent for every incident that was notified.",
        choices=("warning", "critical")),
    Key("ALERT_EMAIL_TO", "Alert email recipients", "Alert notifications", False, "alert_email_to",
        "Comma-separated addresses. Email is sent only when this and the SMTP host are set."),
    Key("SMTP_HOST", "SMTP host", "Alert notifications", False, "smtp_host"),
    Key("SMTP_PORT", "SMTP port", "Alert notifications", False, "smtp_port", "Default 587.", 1, 65535),
    Key("SMTP_SECURITY", "SMTP security", "Alert notifications", False, "smtp_security",
        "starttls (default), ssl or none.", choices=("starttls", "ssl", "none")),
    Key("SMTP_USERNAME", "SMTP username", "Alert notifications", False, "smtp_username"),
    Key("SMTP_PASSWORD", "SMTP password", "Alert notifications", True, "smtp_password"),
    Key("SMTP_FROM", "From address", "Alert notifications", False, "smtp_from", "Default: the SMTP username."),
    Key("SLACK_WEBHOOK_URL", "Slack incoming webhook URL", "Alert notifications", True, "slack_webhook_url",
        "https://hooks.slack.com/services/... (any Slack-compatible webhook works)."),
]
BY_NAME = {k.name: k for k in KEYS}


class SettingError(Exception):
    pass


def _row(db: Session, key: str, client_id: uuid.UUID | None) -> IntegrationSetting | None:
    q = select(IntegrationSetting).where(IntegrationSetting.key == key)
    q = q.where(IntegrationSetting.client_id.is_(None) if client_id is None else IntegrationSetting.client_id == client_id)
    return db.scalar(q)


def _has_value(row: IntegrationSetting | None) -> bool:
    return row is not None and (row.ciphertext is not None or bool(row.value))


def resolve(db: Session, key: str, client_id: uuid.UUID | None = None, purpose: str | None = None) -> tuple[str, str]:
    """(value, source) where source is "client", "all clients", "env" or "none". Secret reads are audited."""
    k = BY_NAME[key]
    for scope_id, source in ((client_id, "client"), (None, "all clients")):
        if scope_id is None and source == "client":
            continue
        row = _row(db, key, scope_id)
        if _has_value(row):
            if k.secret:
                audit.record(db, AuditAction.SECRET_ACCESSED, target_type="integration", target_id=str(row.id),
                             details={"key": key, "scope": source, "client": str(client_id) if client_id else None,
                                      "purpose": purpose or "use"})
                return crypto.decrypt(row.ciphertext), source
            return row.value or "", source
    env = str(getattr(get_settings(), k.env_attr, "") or "")
    return (env, "env") if env else ("", "none")


def value(db: Session, key: str, client_id: uuid.UUID | None = None, purpose: str | None = None) -> str:
    return resolve(db, key, client_id, purpose)[0]


def describe(db: Session, client_id: uuid.UUID | None) -> list[dict]:
    """What the UI shows: secrets only as set / not set, plus where the effective value comes from."""
    out = []
    for k in KEYS:
        own = _row(db, k.name, client_id)
        inherited = "none"
        if client_id is not None and _has_value(_row(db, k.name, None)):
            inherited = "all clients"
        elif getattr(get_settings(), k.env_attr, ""):
            inherited = "env"
        out.append({
            "key": k.name, "label": k.label, "group": k.group, "secret": k.secret, "help": k.help,
            "set_here": _has_value(own),
            "value": None if k.secret or not _has_value(own) else own.value,
            "updated_at": own.updated_at if _has_value(own) else None,
            "inherited_from": inherited,
            "inherited_value": None if k.secret or inherited == "none" else (
                _row(db, k.name, None).value if inherited == "all clients" else str(getattr(get_settings(), k.env_attr))),
        })
    return out


def update(db: Session, client_id: uuid.UUID | None, values: dict[str, str | None], actor: User, request=None) -> list[str]:
    """Set (non-empty) or clear (None / "") settings in one scope. Returns the keys changed."""
    changed = []
    for name, raw in values.items():
        k = BY_NAME.get(name)
        if k is None:
            raise SettingError(f"Unknown setting {name}")
        val = (raw or "").strip()
        if len(val) > 4000:
            raise SettingError(f"{name} is too long")
        if val and k.min is not None:
            if not val.isdigit() or not k.min <= int(val) <= (k.max or int(val)):
                raise SettingError(f"{k.label} must be a whole number from {k.min} to {k.max}")
        if val and k.choices is not None:
            val = val.lower()
            if val not in k.choices:
                raise SettingError(f"{k.label} must be one of: {', '.join(k.choices)}")
        row = _row(db, name, client_id)
        if not val:
            if row is not None:
                db.delete(row)
                changed.append(name)
            continue
        if row is None:
            row = IntegrationSetting(client_id=client_id, key=name)
            db.add(row)
        if k.secret:
            row.ciphertext, row.value = crypto.encrypt(val), None
        else:
            row.value, row.ciphertext = val, None
        row.updated_by_id = actor.id
        changed.append(name)
    if changed:
        db.flush()
        audit.record(db, AuditAction.INTEGRATION_UPDATED, actor=actor, target_type="client" if client_id else "integrations",
                     target_id=str(client_id) if client_id else None,
                     details={"scope": "client" if client_id else "all clients", "keys": changed}, request=request)
    return changed


def is_set(db: Session, key: str, client_id: uuid.UUID | None = None) -> bool:
    """Whether a value exists in any scope, without decrypting (no audit entry)."""
    if client_id is not None and _has_value(_row(db, key, client_id)):
        return True
    return _has_value(_row(db, key, None)) or bool(getattr(get_settings(), BY_NAME[key].env_attr, ""))
