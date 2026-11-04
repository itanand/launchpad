"""Company standards (see docs/decisions.md). Change them here, not in callers."""

from functools import lru_cache

import yaml

from app.core.config import get_settings

# Minimum resources for every server, any role or tier (decided 2026-11-04).
MIN_VCPU = 1
MIN_RAM_GB = 2
MIN_DISK_GB = 24
# Below this, a server is accepted but the wizard warns.
RECOMMENDED_RAM_GB = 4

# Target OS accepted by preflight.
SUPPORTED_OS = {"Ubuntu": ["22.04", "24.04"]}

DEFAULT_SSH_USER = "ubuntu"

# Ports (decided 2026-11-04).
PUBLIC_PORTS = [80, 443]  # on the server with the `web` role
MARIADB_PORT = 3306  # db role, private network only
REDIS_PORT = 6379  # app role, private network only

# Hardware reports a little less than the nominal size (e.g. a "2 GB" instance
# shows ~1.9 GiB, a 24 GB volume ~23 GiB). Preflight allows this much slack.
MEASURED_TOLERANCE = 0.9

KNOWN_APPS = {
    "erpnext": {"label": "ERPNext", "repo": "https://github.com/frappe/erpnext"},
    "hrms": {"label": "Frappe HR", "repo": "https://github.com/frappe/hrms", "requires": ["erpnext"]},
}


@lru_cache
def _versions_file() -> dict:
    path = get_settings().ansible_dir / "versions.yml"
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def frappe_versions() -> dict[str, dict]:
    """Supported Frappe versions, from ansible/versions.yml."""
    return _versions_file().get("frappe_versions", {})
