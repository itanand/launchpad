"""Inventory validation (tier layout, resources, uniqueness) and YAML/CSV parsing."""

import csv
import io
from collections import Counter
from typing import Any

import yaml
from pydantic import ValidationError

from app.core import standards
from app.models.enums import Environment, ServerRole
from app.schemas.inventory import DeploymentSpec, Issue, ServerSpec, ValidationResult

WEB, APP, DB = ServerRole.web, ServerRole.app, ServerRole.db

TIER_LAYOUTS = {
    1: "1 server running everything (roles: web, app, db)",
    2: "2 servers: an app server (roles: web, app) and a database server (role: db)",
    3: "a web server (role: web), one or more app servers (role: app) and a database server (role: db)",
}


# --------------------------------------------------------------------------- helpers


def _loc(parts: tuple) -> str:
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        else:
            out += f".{p}" if out else str(p)
    return out or "inventory"


def _clean_msg(msg: str) -> str:
    for prefix in ("Value error, ", "Assertion failed, "):
        if msg.startswith(prefix):
            return msg[len(prefix) :]
    return msg


def pydantic_issues(exc: ValidationError, prefix: tuple = ()) -> list[Issue]:
    issues = []
    for err in exc.errors():
        loc = tuple(p for p in err["loc"] if p not in ("function-after", "function-before"))
        issues.append(Issue(loc=_loc(prefix + loc), message=_clean_msg(err["msg"])))
    return issues


def _name(server: ServerSpec, i: int) -> str:
    return server.hostname or f"Server {i + 1}"


# --------------------------------------------------------------------------- rules


def tier_issues(tier: int, servers: list[ServerSpec]) -> list[Issue]:
    """Check the server list matches the tier's required roles."""
    errors: list[Issue] = []
    expected = f"Tier {tier} needs {TIER_LAYOUTS[tier]}"
    hosting = [i for i, s in enumerate(servers) if "hosting" in [getattr(r, "value", r) for r in s.roles]]
    if hosting:
        # Phase 18: app hosting servers never share a server with a Frappe bench (docs/decisions.md D26).
        return [Issue(loc=f"servers[{i}].roles", message="The hosting role is for app hosting servers (Hosting page), "
                      "never part of a Frappe deployment.") for i in hosting]
    role_sets = [frozenset(s.roles) for s in servers]

    if tier == 1:
        if len(servers) != 1:
            errors.append(Issue(loc="servers", message=f"{expected}. You have {len(servers)} servers."))
        elif role_sets[0] != {WEB, APP, DB}:
            errors.append(Issue(loc="servers[0].roles", message=f"{expected}. Give this server all three roles."))

    elif tier == 2:
        if len(servers) != 2:
            errors.append(Issue(loc="servers", message=f"{expected}. You have {len(servers)} servers."))
        else:
            for i, rs in enumerate(role_sets):
                if rs not in ({WEB, APP}, {DB}):
                    errors.append(
                        Issue(
                            loc=f"servers[{i}].roles",
                            message=f"{_name(servers[i], i)}: in Tier 2 a server is either 'web + app' or 'db' only.",
                        )
                    )
            if not errors and sorted(len(rs) for rs in role_sets) != [1, 2]:
                errors.append(Issue(loc="servers", message=f"{expected}. You need one of each."))

    elif tier == 3:
        for i, rs in enumerate(role_sets):
            if len(rs) != 1:
                errors.append(
                    Issue(
                        loc=f"servers[{i}].roles",
                        message=f"{_name(servers[i], i)}: in Tier 3 each server has exactly one role.",
                    )
                )
        if not errors:
            counts = Counter(next(iter(rs)) for rs in role_sets)
            if counts[WEB] != 1:
                errors.append(Issue(loc="servers", message=f"{expected}. You have {counts[WEB]} web servers; need exactly 1."))
            if counts[APP] < 1:
                errors.append(Issue(loc="servers", message=f"{expected}. Add at least one app server."))
            if counts[DB] != 1:
                errors.append(Issue(loc="servers", message=f"{expected}. You have {counts[DB]} database servers; need exactly 1."))

    # Multi-server tiers talk over the private network (DB bound to its private IP).
    if tier in (2, 3):
        for i, s in enumerate(servers):
            if not s.private_ip:
                errors.append(
                    Issue(
                        loc=f"servers[{i}].private_ip",
                        message=f"{_name(s, i)} needs a private IP: in Tier {tier}, servers talk to each other, "
                        "and the database listens on the private network only.",
                    )
                )
    return errors


def resource_issues(servers: list[ServerSpec]) -> tuple[list[Issue], list[Issue]]:
    errors, warnings = [], []
    for i, s in enumerate(servers):
        n = _name(s, i)
        if s.vcpu < standards.MIN_VCPU:
            errors.append(Issue(loc=f"servers[{i}].vcpu", message=f"{n} has {s.vcpu} vCPU; every server needs at least {standards.MIN_VCPU}."))
        if s.ram_gb < standards.MIN_RAM_GB:
            errors.append(Issue(loc=f"servers[{i}].ram_gb", message=f"{n} has {s.ram_gb} GB RAM; every server needs at least {standards.MIN_RAM_GB} GB."))
        elif s.ram_gb < standards.RECOMMENDED_RAM_GB:
            warnings.append(
                Issue(
                    loc=f"servers[{i}].ram_gb",
                    message=f"{n} has {s.ram_gb} GB RAM. That's allowed, but {standards.RECOMMENDED_RAM_GB} GB or more is "
                    "recommended for production Frappe.",
                )
            )
        if s.disk_gb < standards.MIN_DISK_GB:
            errors.append(Issue(loc=f"servers[{i}].disk_gb", message=f"{n} has {s.disk_gb} GB disk; every server needs at least {standards.MIN_DISK_GB} GB."))
        if s.environment == Environment.production:
            rec = standards.RECOMMENDED_PRODUCTION
            short = [
                f"{have} {unit} (recommended {want})"
                for have, want, unit in ((s.vcpu, rec["vcpu"], "vCPU"), (s.ram_gb, rec["ram_gb"], "GB RAM"), (s.disk_gb, rec["disk_gb"], "GB disk"))
                if have < want
            ]
            if short:
                warnings.append(
                    Issue(loc=f"servers[{i}]", message=f"{n} is below the production recommendation: {', '.join(short)}.")
                )
    return errors, warnings


def uniqueness_issues(servers: list[ServerSpec]) -> list[Issue]:
    errors = []
    for field in ("hostname", "public_ip", "private_ip"):
        seen: dict[str, int] = {}
        for i, s in enumerate(servers):
            value = getattr(s, field)
            if not value:
                continue
            if value in seen:
                errors.append(
                    Issue(loc=f"servers[{i}].{field}", message=f"{field.replace('_', ' ')} {value} is already used by server {seen[value] + 1}.")
                )
            else:
                seen[value] = i
    return errors


def app_issues(spec: DeploymentSpec) -> list[Issue]:
    errors = []
    names = [a.name for a in spec.apps]
    for i, app in enumerate(spec.apps):
        if names.index(app.name) != i:
            errors.append(Issue(loc=f"apps[{i}].name", message=f"{app.name} is listed twice."))
        for req in standards.KNOWN_APPS.get(app.name, {}).get("requires", []):
            if req not in names:
                label = standards.KNOWN_APPS[app.name]["label"]
                errors.append(
                    Issue(loc=f"apps[{i}].name", message=f"{label} needs {standards.KNOWN_APPS[req]['label']}. Add it, or remove {label}.")
                )
    return errors


def other_warnings(spec: DeploymentSpec) -> list[Issue]:
    warnings = []
    web_servers = [(i, s) for i, s in enumerate(spec.servers) if WEB in s.roles]
    for i, s in web_servers:
        if not s.public_ip:
            warnings.append(
                Issue(
                    loc=f"servers[{i}].public_ip",
                    message=f"{s.hostname} serves the site but has no public IP. Fine behind a load balancer; "
                    "otherwise users and Let's Encrypt can't reach it.",
                )
            )
    if spec.tier == 3 and sum(APP in s.roles for s in spec.servers) > 1:
        warnings.append(
            Issue(
                loc="servers",
                message="Several app servers: the first one (by hostname) shares the sites directory over NFS "
                "and runs the scheduler and Redis; the web server keeps socket.io sessions sticky. "
                "Use fresh servers (the frappe user needs the same uid on each).",
            )
        )
    if spec.backup.enabled and not spec.backup.s3_bucket:
        warnings.append(Issue(loc="backup.s3_bucket", message="Backups are on but no S3 bucket is set yet."))
    if not spec.backup.enabled:
        warnings.append(Issue(loc="backup.enabled", message="Backups are off. Not recommended for production."))
    return warnings


def validate_inventory(data: dict[str, Any]) -> tuple[DeploymentSpec | None, ValidationResult]:
    """Validate raw inventory data. Returns the parsed spec only when valid."""
    try:
        spec = DeploymentSpec.model_validate(data)
    except ValidationError as exc:
        return None, ValidationResult(valid=False, errors=pydantic_issues(exc))

    errors = tier_issues(spec.tier, spec.servers) + uniqueness_issues(spec.servers) + app_issues(spec)
    res_errors, warnings = resource_issues(spec.servers)
    errors += res_errors
    warnings += other_warnings(spec)
    return (spec if not errors else None), ValidationResult(valid=not errors, errors=errors, warnings=warnings)


# --------------------------------------------------------------------------- uploads

CSV_COLUMNS = ["hostname", "public_ip", "private_ip", "ssh_port", "ssh_user", "roles", "vcpu", "ram_gb", "disk_gb", "environment"]
MAX_UPLOAD_BYTES = 256 * 1024


class UploadError(ValueError):
    pass


def _split_roles(value: str) -> list[str]:
    for sep in (";", "|", ","):
        value = value.replace(sep, " ")
    return [r.strip().lower() for r in value.split() if r.strip()]


def parse_csv(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if not reader.fieldnames:
        raise UploadError("The CSV file is empty.")
    headers = [h.strip().lower() for h in reader.fieldnames]
    unknown = [h for h in headers if h and h not in CSV_COLUMNS]
    if unknown:
        raise UploadError(f"Unknown CSV column(s): {', '.join(unknown)}. Expected: {', '.join(CSV_COLUMNS)}.")
    missing = [c for c in ("hostname", "roles", "vcpu", "ram_gb", "disk_gb") if c not in headers]
    if missing:
        raise UploadError(f"Missing CSV column(s): {', '.join(missing)}.")

    servers = []
    for raw in reader:
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        server: dict[str, Any] = {k: v for k, v in row.items() if v != ""}
        if "roles" in server:
            server["roles"] = _split_roles(server["roles"])
        servers.append(server)
    if not servers:
        raise UploadError("The CSV file has a header but no server rows.")
    return servers


def parse_upload(filename: str, content: bytes) -> dict[str, Any]:
    """Parse an uploaded inventory. YAML may be a full inventory or a server list; CSV is servers only.

    Returns a dict with whatever fields were present (always including `servers`).
    """
    if len(content) > MAX_UPLOAD_BYTES:
        raise UploadError("File is larger than 256 KB.")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise UploadError("File must be UTF-8 text.") from None

    lower = filename.lower()
    if lower.endswith(".csv"):
        return {"servers": parse_csv(text)}
    if lower.endswith((".yml", ".yaml")):
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f" (line {mark.line + 1})" if mark else ""
            raise UploadError(f"Invalid YAML{where}.") from None
        if isinstance(data, list):
            data = {"servers": data}
        if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
            raise UploadError("YAML must contain a `servers:` list (see the downloadable templates).")
        return data
    raise UploadError("Upload a .yaml, .yml or .csv file.")
