from functools import lru_cache
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_VALUES = {"", "change-me", "changeme", "secret"}

# Repo root locally (backend/app/core -> repo); "/" inside the container, where
# ansible/ and templates/ are mounted at /ansible and /templates.
_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"

    database_url: str
    redis_url: str = "redis://redis:6379/0"
    celery_broker_url: str = "redis://redis:6379/1"
    celery_result_backend: str = "redis://redis:6379/2"

    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 480
    session_cookie_name: str = "launchpad_session"
    cookie_secure: bool = False

    # Phase 17: access and accounts.
    # Admins must turn on two-factor sign-in (TOTP) before they can use Launchpad. Engineers may turn it on.
    require_admin_2fa: bool = True
    # Phase 21: client admins (the client portal) must also turn it on.
    require_client_admin_2fa: bool = True
    # Wrong 2FA codes allowed before the account's 2FA step locks for mfa_lockout_minutes.
    mfa_max_attempts: int = 5
    mfa_lockout_minutes: int = 15
    # Admins may sign in and use Launchpad only from these networks (comma-separated CIDRs). Empty = anywhere.
    admin_allowed_cidrs: str = ""
    # Google Workspace sign-in (OIDC). Off unless both are set. Redirect URI to register in Google Cloud:
    #   <LAUNCHPAD_PUBLIC_URL>/api/auth/sso/google/callback
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    # Only accounts of these Google Workspace domains may sign in (comma-separated).
    sso_allowed_domains: str = "8848digital.com"

    # Fernet key used to encrypt secrets at rest.
    secrets_encryption_key: str

    first_admin_email: str | None = None
    first_admin_password: str | None = None
    first_admin_name: str = "Launchpad Admin"

    cors_origins: str = ""

    ansible_dir: Path = _ROOT / "ansible"
    templates_dir: Path = _ROOT / "templates"
    # Host keys of client servers, trusted on first use. Must persist (volume in compose).
    ssh_known_hosts_file: Path = _ROOT / ".data" / "known_hosts"

    # Monitoring: IPs allowed to scrape node_exporter on client servers (comma-separated).
    # Empty = node_exporter listens on 127.0.0.1 only and Launchpad reads it over SSH.
    monitoring_scrape_ips: str = ""
    # Phase 10 agents: the HTTPS URL agents report to (e.g. https://launchpad.8848digital.com).
    # Empty = agents aren't installed. Interval/retention defaults; overridable per client in the UI.
    launchpad_public_url: str = ""
    monitoring_interval_seconds: int = 60
    monitoring_raw_retention_days: int = 7
    monitoring_rollup_retention_days: int = 90
    monitoring_frappe_interval_seconds: int = 300

    # Alert notifications (all overridable in Settings / per client). Email needs host + recipients.
    alert_notify_min_severity: str = "critical"
    alert_email_to: str = ""
    smtp_host: str = ""
    smtp_port: str = ""
    smtp_security: str = "starttls"
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    slack_webhook_url: str = ""

    # Phase 13 infrastructure as code. Terraform runs in the worker; providers are cached between runs.
    terraform_dir: Path = _ROOT / "terraform"
    terraform_binary: str = "terraform"
    terraform_plugin_cache_dir: str = ""
    # Launchpad's own egress addresses (comma-separated CIDRs), always allowed to SSH to stack servers.
    iac_ssh_allowed_cidrs: str = ""

    # Claude-assisted intake (Phase 7). Empty key: the SDK falls back to its own credential
    # lookup (ANTHROPIC_API_KEY env var, auth token, `ant auth login` profile).
    anthropic_api_key: str = ""
    intake_model: str = "claude-opus-5-5"
    # AI incident investigation (Phase 11). Provider: only "claude" today (app/services/ai.py).
    ai_provider: str = "claude"
    investigation_model: str = "claude-opus-5-5"
    # off (default) | critical | all: open an investigation automatically when an incident opens or escalates.
    ai_auto_investigate: str = "off"

    # Security scan (Phase 19): look up known vulnerabilities (OSV.dev) and the latest Frappe/ERPNext patch
    # release (GitHub). Only package names and versions are sent.
    security_online_checks: bool = True
    # Non-production servers: on = unattended security upgrades (no automatic reboot). Production: never (D27).
    security_auto_updates: str = "on"
    # Scheduled scan of every deployment, in days. 0 = off.
    security_scan_interval_days: int = 7

    # Shield (Phase 20, docs/decisions.md D30/D32).
    # DB-IP Lite GeoIP files (country/city + ASN), refreshed monthly by the worker. Sign-in IPs never leave Launchpad.
    geoip_dir: Path = Path("/var/lib/launchpad/geoip")
    geoip_download: bool = True
    # Exposure scans: nmap on the worker, only against in-scope targets (registered servers or admin-recorded scope).
    nmap_binary: str = "nmap"
    shield_scans_per_hour: int = 20          # per client
    # Code checks on the worker (custom Frappe apps, generated Terraform): pinned binaries in the backend image.
    trivy_binary: str = "trivy"
    gitleaks_binary: str = "gitleaks"
    bandit_binary: str = "bandit"
    git_binary: str = "git"
    shield_code_checks: bool = True

    # Cloud pricing (Phase 8). Read-only credentials for each provider's pricing API.
    # Region per provider for estimates: "aws=ap-south-1,azure=centralindia,..."
    pricing_regions: str = "aws=ap-south-1,azure=centralindia,gcp=asia-south1,digitalocean=blr1,hetzner=sin"
    pricing_max_age_hours: int = 24
    aws_pricing_access_key_id: str = ""
    aws_pricing_secret_access_key: str = ""
    gcp_billing_api_key: str = ""
    digitalocean_token: str = ""
    hcloud_token: str = ""

    @field_validator("first_admin_email", "first_admin_password", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return v or None

    @model_validator(mode="after")
    def _check_secrets(self):
        if self.jwt_secret_key.strip().lower() in _INSECURE_VALUES:
            raise ValueError("JWT_SECRET_KEY must be set to a strong random value")
        if self.app_env == "production" and len(self.jwt_secret_key) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters in production")
        return self

    @property
    def monitoring_scrape_ip_list(self) -> list[str]:
        return [ip.strip() for ip in self.monitoring_scrape_ips.split(",") if ip.strip()]

    @property
    def admin_allowed_cidr_list(self) -> list[str]:
        return [c.strip() for c in self.admin_allowed_cidrs.split(",") if c.strip()]

    @property
    def sso_allowed_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.sso_allowed_domains.split(",") if d.strip()]

    @property
    def google_sso_enabled(self) -> bool:
        return bool(self.google_oauth_client_id and self.google_oauth_client_secret)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
