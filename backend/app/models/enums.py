import enum


class UserRole(str, enum.Enum):
    admin = "admin"
    engineer = "engineer"


class Environment(str, enum.Enum):
    production = "production"
    staging = "staging"
    development = "development"


class ServerRole(str, enum.Enum):
    web = "web"
    app = "app"
    db = "db"


class DeploymentStatus(str, enum.Enum):
    draft = "draft"
    validated = "validated"
    preflight_passed = "preflight_passed"
    planned = "planned"
    approved = "approved"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class SecretKind(str, enum.Enum):
    ssh_private_key = "ssh_private_key"
    db_root_password = "db_root_password"
    admin_password = "admin_password"
    s3_access_key = "s3_access_key"
    s3_secret_key = "s3_secret_key"
    other = "other"


class RunKind(str, enum.Enum):
    preflight = "preflight"
    plan = "plan"
    execute = "execute"
    verify = "verify"
    usage = "usage"  # Phase 9: read-only usage collection
    restore_test = "restore_test"  # Phase 10: approved test restore into a scratch database
    security_scan = "security_scan"  # Phase 19: read-only security scan
    harden_plan = "harden_plan"  # Phase 19B: hardening in check mode (what would change)
    harden = "harden"  # Phase 19B: approved hardening
    patch_plan = "patch_plan"  # Phase 19C: list the updates to install
    patch = "patch"  # Phase 19C: approved patch run, inside its downtime window on production


class RunStatus(str, enum.Enum):
    pending = "pending"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


class RunStepStatus(str, enum.Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    skipped = "skipped"
