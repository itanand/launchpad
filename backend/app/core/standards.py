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
# Runbook recommendation for a production site; production servers below it get a warning.
RECOMMENDED_PRODUCTION = {"vcpu": 4, "ram_gb": 8, "disk_gb": 40}

# Target OS: Ubuntu only. Which releases depends on the Frappe version (ansible/versions.yml):
# v15 on 22.04 and 24.04, v16 on 24.04 only.
OS_DISTRIBUTION = "Ubuntu"

DEFAULT_SSH_USER = "ubuntu"

# Backups (decided 2026-11-05): scheduled at 02:00 server time. Retention is per deployment
# (BackupSettings defaults: 7 days on the server, 30 days in S3).
BACKUP_HOUR = 2
BACKUP_MINUTE = 0

# Ports (decided 2026-11-04).
PUBLIC_PORTS = [80, 443]  # on the server with the `web` role
MARIADB_PORT = 3306  # db role, private network only
REDIS_PORT = 6379  # app role, private network only

# Hardware reports a little less than the nominal size (e.g. a "2 GB" instance
# shows ~1.9 GiB, a 24 GB volume ~23 GiB). Preflight allows this much slack.
MEASURED_TOLERANCE = 0.9

KNOWN_APPS = {
    "erpnext": {"label": "ERPNext", "repo": "https://github.com/frappe/erpnext"},
    "payments": {"label": "Payments", "repo": "https://github.com/frappe/payments"},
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


def versions_common() -> dict:
    """Shared conventions from versions.yml (`common:`)."""
    return _versions_file().get("common", {})


def supported_ubuntu(frappe_version: str) -> list[str]:
    """Ubuntu releases a Frappe version may be installed on ("hosting": hosting servers, Phase 18)."""
    if frappe_version == "hosting":
        return list(_versions_file().get("hosting", {}).get("ubuntu", []))
    return list(frappe_versions().get(frappe_version, {}).get("ubuntu", []))


def all_supported_ubuntu() -> list[str]:
    return sorted({r for v in frappe_versions() for r in supported_ubuntu(v)})


def _for_os(spec: dict, release: str) -> dict:
    merged = {k: v for k, v in spec.items() if k != "os_overrides"}
    merged.update(spec.get("os_overrides", {}).get(release, {}))
    return merged


def prerequisites() -> list[dict]:
    """Human-readable prerequisites per Frappe version and Ubuntu release (public)."""
    out = []
    for key, spec in frappe_versions().items():
        rows = []
        for release in spec.get("ubuntu", []):
            m = _for_os(spec, release)
            rows.append({
                "os": f"{OS_DISTRIBUTION} {release}",
                "python": m.get("python", {}).get("version"),
                "node": m.get("node", {}).get("version"),
                "yarn": m.get("yarn"),
                "mariadb": m.get("mariadb", {}).get("version"),
                "redis": f"{m.get('redis', {}).get('min_version', '')}+",
                "wkhtmltopdf": f"{m.get('wkhtmltopdf', {}).get('version', '')} (patched Qt)",
            })
        out.append({"value": key, "label": spec.get("label", key), "platforms": rows})
    return out
