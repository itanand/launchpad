"""Cloud infrastructure as code (Phase 13): cloud accounts, stacks, Terraform plan -> approval -> apply.

- Terraform code is never generated free-form. Each provider has a tested module
  (terraform/modules/<provider>) and a static root (terraform/roots/<provider>); per stack Launchpad
  writes only `terraform.tfvars.json` (validated values) and `backend.hcl` (the client's state bucket).
- State lives in the client's own account (S3 with lockfile locking, Azure Blob with lease locking, GCS).
  The credential is the client's scoped key, stored as an encrypted Secret, passed to Terraform only as
  environment variables (never written to disk), and masked out of every log line.
- Terraform runs with a clean environment: Launchpad's own settings (database URL, keys) are never
  inherited by the subprocess.
- Flow: plan (saved plan file, encrypted) -> recorded approval -> apply exactly that plan. Approval is
  refused if the stack changed since the plan, if the plan is over 24 h old, or if a newer plan exists.
  Destroy plans, plans that delete or replace anything, and production stacks need an admin.
- After apply, the outputs (public/private IPs) update the linked deployment's servers, and the
  deployment wizard can be pre-filled from the stack.
"""

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

try:
    import fcntl  # Linux worker: serialise terraform init on the shared plugin cache
except ImportError:  # Windows dev machines (tests): no cache lock needed
    fcntl = None

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import Client, Deployment, Secret, SecretKind, User, UserRole
from app.models.base import utcnow
from app.models.enums import Environment, ServerRole
from app.models.iac import CloudAccount, InfraRun, InfraStack
from app.schemas.inventory import Issue, ServerSpec
from app.services import audit, crypto, inventory, secrets
from app.services.audit import AuditAction
from app.services.masking import Masker

PROVIDERS = {
    "aws": {"label": "AWS", "pricing": "aws"},
    "azure": {"label": "Azure", "pricing": "azure"},
    "gcp": {"label": "Google Cloud", "pricing": "gcp"},
}
ACTIVE = ("pending", "approved", "running")
PLAN_MAX_AGE = timedelta(hours=24)
SSH_USER = standards.DEFAULT_SSH_USER  # ubuntu on all three images
TIMEOUT = 3600
LOG_LIMIT = 400_000
DEFAULT_NETWORK = "10.40.0.0/16"

_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,20}$")
_HOST = re.compile(r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$")
_INSTANCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
_REGION = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
_FQDN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_SIMPLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._()-]{0,89}$")
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class IacError(Exception):
    pass


def tf_dir() -> Path:
    return get_settings().terraform_dir


def versions() -> dict:
    return json.loads((tf_dir() / "versions.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- cloud accounts


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AwsAuth(Strict):
    access_key_id: str = Field(pattern=r"^(AKIA|ASIA)[A-Z0-9]{12,124}$")


class AzureAuth(Strict):
    tenant_id: str = Field(pattern=_GUID.pattern)
    subscription_id: str = Field(pattern=_GUID.pattern)
    client_id: str = Field(pattern=_GUID.pattern)


class GcpAuth(Strict):
    project_id: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")


class AwsState(Strict):
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
    region: str = Field(pattern=_REGION.pattern)
    key_prefix: str = Field(default="launchpad", pattern=r"^[A-Za-z0-9][A-Za-z0-9/_-]{0,99}$")


class AzureState(Strict):
    resource_group: str = Field(pattern=_SIMPLE.pattern)
    storage_account: str = Field(pattern=r"^[a-z0-9]{3,24}$")
    container: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    key_prefix: str = Field(default="launchpad", pattern=r"^[A-Za-z0-9][A-Za-z0-9/_-]{0,99}$")


class GcpState(Strict):
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
    key_prefix: str = Field(default="launchpad", pattern=r"^[A-Za-z0-9][A-Za-z0-9/_-]{0,99}$")


AUTH = {"aws": AwsAuth, "azure": AzureAuth, "gcp": GcpAuth}
STATE = {"aws": AwsState, "azure": AzureState, "gcp": GcpState}
SECRET_LABEL = {"aws": "secret access key", "azure": "client secret", "gcp": "service account key (JSON)"}


class AccountIn(Strict):
    provider: str
    name: str = Field(min_length=1, max_length=64)
    default_region: str = Field(pattern=_REGION.pattern)
    auth: dict
    state: dict
    secret: str | None = Field(default=None, max_length=20_000)  # required on create; write-only

    @field_validator("provider")
    @classmethod
    def _provider(cls, v: str) -> str:
        if v not in PROVIDERS:
            raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
        return v


def _secret_name(account_id: uuid.UUID) -> str:
    return f"cloud_account:{account_id}"


def _check_secret(provider: str, value: str, auth: dict) -> str:
    value = value.strip()
    if provider == "gcp":
        try:
            key = json.loads(value)
        except ValueError:
            raise IacError("The Google Cloud key must be the service account's JSON key file") from None
        if key.get("type") != "service_account" or not key.get("private_key") or not key.get("client_email"):
            raise IacError("That JSON isn't a service account key (type, private_key and client_email are required)")
        if key.get("project_id") and key["project_id"] != auth.get("project_id"):
            raise IacError(f"The key belongs to project {key['project_id']}, not {auth.get('project_id')}")
        return json.dumps(key)
    if len(value) < 16:
        raise IacError(f"The {SECRET_LABEL[provider]} looks too short")
    return value


def _validated(body: AccountIn) -> tuple[dict, dict]:
    try:
        auth = AUTH[body.provider].model_validate(body.auth).model_dump()
        state = STATE[body.provider].model_validate(body.state).model_dump()
    except ValidationError as exc:
        e = exc.errors()[0]
        raise IacError(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}") from None
    return auth, state


def create_account(db: Session, client: Client, body: AccountIn, actor: User, request=None) -> CloudAccount:
    if not body.secret:
        raise IacError(f"Enter the {SECRET_LABEL[body.provider]}")
    auth, state = _validated(body)
    value = _check_secret(body.provider, body.secret, auth)
    if db.scalar(select(CloudAccount).where(CloudAccount.client_id == client.id, CloudAccount.name == body.name)):
        raise IacError(f"{client.name} already has a cloud account named {body.name}")
    if body.provider == "gcp":
        auth["client_email"] = json.loads(value)["client_email"]
    acc = CloudAccount(client_id=client.id, provider=body.provider, name=body.name, default_region=body.default_region,
                       auth=auth, state=state, created_by_id=actor.id)
    db.add(acc)
    db.flush()
    secrets.store(db, client_id=client.id, kind=SecretKind.other, name=_secret_name(acc.id), value=value, actor=actor, request=request)
    audit.record(db, AuditAction.CLOUD_ACCOUNT_CREATED, actor=actor, target_type="cloud_account", target_id=str(acc.id),
                 details={"client": client.code, "provider": acc.provider, "name": acc.name}, request=request)
    return acc


def update_account(db: Session, acc: CloudAccount, body: AccountIn, actor: User, request=None) -> CloudAccount:
    if body.provider != acc.provider:
        raise IacError("The provider of an account can't change. Add a new account instead")
    auth, state = _validated(body)
    if body.secret:
        value = _check_secret(acc.provider, body.secret, auth)
        if acc.provider == "gcp":
            auth["client_email"] = json.loads(value)["client_email"]
        secrets.store(db, client_id=acc.client_id, kind=SecretKind.other, name=_secret_name(acc.id), value=value, actor=actor, request=request)
    elif acc.provider == "gcp":
        auth["client_email"] = (acc.auth or {}).get("client_email")
    changed = [k for k, new in (("name", body.name), ("default_region", body.default_region), ("auth", auth), ("state", state))
               if getattr(acc, k) != new] + (["secret"] if body.secret else [])
    acc.name, acc.default_region, acc.auth, acc.state = body.name, body.default_region, auth, state
    audit.record(db, AuditAction.CLOUD_ACCOUNT_UPDATED, actor=actor, target_type="cloud_account", target_id=str(acc.id),
                 details={"changed": changed}, request=request)
    return acc


def delete_account(db: Session, acc: CloudAccount, actor: User, request=None) -> None:
    if db.scalar(select(InfraStack.id).where(InfraStack.cloud_account_id == acc.id, InfraStack.status != "destroyed")):
        raise IacError("Stacks still use this account. Destroy or delete them first")
    for st in db.scalars(select(InfraStack).where(InfraStack.cloud_account_id == acc.id)):
        db.delete(st)
    secret = db.scalar(select(Secret).where(Secret.client_id == acc.client_id, Secret.name == _secret_name(acc.id)))
    if secret:
        db.delete(secret)
    audit.record(db, AuditAction.CLOUD_ACCOUNT_DELETED, actor=actor, target_type="cloud_account", target_id=str(acc.id),
                 details={"name": acc.name, "provider": acc.provider}, request=request)
    db.delete(acc)


def account_out(db: Session, acc: CloudAccount) -> dict:
    has = db.scalar(select(Secret.id).where(Secret.client_id == acc.client_id, Secret.name == _secret_name(acc.id))) is not None
    return {"id": str(acc.id), "client_id": str(acc.client_id), "provider": acc.provider, "label": PROVIDERS[acc.provider]["label"],
            "name": acc.name, "default_region": acc.default_region, "auth": acc.auth, "state": acc.state,
            "secret_label": SECRET_LABEL[acc.provider], "secret_set": has, "created_at": acc.created_at, "updated_at": acc.updated_at}


def _credentials(db: Session, acc: CloudAccount, purpose: str) -> str:
    secret = db.scalar(select(Secret).where(Secret.client_id == acc.client_id, Secret.name == _secret_name(acc.id)))
    if secret is None:
        raise IacError(f"The cloud account {acc.name} has no {SECRET_LABEL[acc.provider]}")
    return secrets.read(db, secret, purpose=purpose)


def provider_env(acc: CloudAccount, secret: str, region: str) -> dict[str, str]:
    """Credentials as the environment variables each provider (and its state backend) reads."""
    a = acc.auth or {}
    if acc.provider == "aws":
        return {"AWS_ACCESS_KEY_ID": a["access_key_id"], "AWS_SECRET_ACCESS_KEY": secret, "AWS_REGION": region}
    if acc.provider == "azure":
        return {"ARM_CLIENT_ID": a["client_id"], "ARM_CLIENT_SECRET": secret, "ARM_TENANT_ID": a["tenant_id"],
                "ARM_SUBSCRIPTION_ID": a["subscription_id"]}
    return {"GOOGLE_CREDENTIALS": secret, "GOOGLE_PROJECT": a["project_id"]}


def _mask_values(provider: str, secret: str) -> list[str]:
    out = [secret]
    if provider == "gcp":
        try:
            key = json.loads(secret)
            out += [key.get("private_key", ""), key.get("private_key_id", "")]
        except ValueError:
            pass
    return out


# --------------------------------------------------------------------------- stacks


class StackServer(Strict):
    hostname: str
    roles: list[ServerRole] = Field(min_length=1)
    instance_type: str
    vcpu: int = Field(ge=1, le=1024)
    ram_gb: int = Field(ge=1, le=16384)
    disk_gb: int = Field(ge=standards.MIN_DISK_GB, le=16384)

    @field_validator("hostname")
    @classmethod
    def _hostname(cls, v: str) -> str:
        v = v.lower()
        if not _HOST.match(v):
            raise ValueError("2-40 lowercase letters, digits and hyphens, starting with a letter")
        return v

    @field_validator("instance_type")
    @classmethod
    def _instance(cls, v: str) -> str:
        if not _INSTANCE.match(v):
            raise ValueError("Pick an instance type, e.g. t3.large, Standard_D2s_v5 or e2-standard-2")
        return v

    @field_validator("roles")
    @classmethod
    def _roles(cls, v: list[ServerRole]) -> list[ServerRole]:
        return sorted(set(v), key=lambda r: ["web", "app", "db"].index(r.value))


class StackDns(Strict):
    zone: str = Field(description="Public DNS zone, e.g. acme.com")
    zone_ref: str = Field(default="", description="Azure: resource group of the zone. Google Cloud: managed zone name.")

    @field_validator("zone")
    @classmethod
    def _zone(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if not _FQDN.match(v):
            raise ValueError("Not a valid DNS zone")
        return v


class StackSpec(Strict):
    name: str
    cloud_account_id: uuid.UUID
    tier: int = Field(ge=1, le=3)
    region: str
    zone: str = ""
    environment: Environment = Environment.staging
    site_name: str = ""
    network_cidr: str = DEFAULT_NETWORK
    ssh_cidrs: list[str] = Field(default_factory=list, max_length=20)
    dns: StackDns | None = None
    servers: list[StackServer] = Field(min_length=1, max_length=20)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.lower()
        if not _SLUG.match(v):
            raise ValueError("2-21 lowercase letters, digits and hyphens, starting with a letter")
        return v

    @field_validator("region", "zone")
    @classmethod
    def _region(cls, v: str) -> str:
        if v and not _REGION.match(v):
            raise ValueError("Use the provider's region/zone id, e.g. ap-south-1, centralindia, asia-south1")
        return v

    @field_validator("site_name")
    @classmethod
    def _site(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if v and not _FQDN.match(v):
            raise ValueError("Not a valid domain name")
        return v

    @field_validator("network_cidr")
    @classmethod
    def _network(cls, v: str) -> str:
        try:
            net = ipaddress.ip_network(v, strict=False)
        except ValueError:
            raise ValueError("Not a valid CIDR, e.g. 10.40.0.0/16") from None
        if net.version != 4 or not net.is_private or not 16 <= net.prefixlen <= 23:
            raise ValueError("Use a private IPv4 range from /16 to /23, e.g. 10.40.0.0/16")
        return str(net)

    @field_validator("ssh_cidrs")
    @classmethod
    def _ssh(cls, v: list[str]) -> list[str]:
        out = []
        for raw in v:
            try:
                net = ipaddress.ip_network(raw.strip(), strict=False)
            except ValueError:
                raise ValueError(f"{raw} is not an IP address or CIDR") from None
            if net.prefixlen == 0:
                raise ValueError("SSH must not be open to the whole internet; list the addresses that need it")
            if net.version != 4:
                raise ValueError(f"{raw}: IPv6 SSH ranges aren't supported yet")
            out.append(str(net))
        return sorted(set(out))


def default_ssh_cidrs() -> list[str]:
    """Launchpad's own egress addresses (IAC_SSH_ALLOWED_CIDRS), always allowed to SSH to stack servers."""
    raw = get_settings().iac_ssh_allowed_cidrs
    out = []
    for part in raw.split(","):
        if part.strip():
            out.append(str(ipaddress.ip_network(part.strip(), strict=False)))
    return out


def validate_spec(db: Session, client: Client, data: dict, stack: InfraStack | None = None) -> tuple[StackSpec | None, list[Issue]]:
    try:
        spec = StackSpec.model_validate(data)
    except ValidationError as exc:
        return None, inventory.pydantic_issues(exc)
    issues: list[Issue] = []
    acc = db.get(CloudAccount, spec.cloud_account_id)
    if acc is None or acc.client_id != client.id:
        issues.append(Issue(loc="cloud_account_id", message="Pick one of this client's cloud accounts"))
    # Same tier rules as the deployment inventory. They also require private IPs on multi-server tiers;
    # here the cloud assigns those inside network_cidr, so a placeholder stands in.
    issues += inventory.tier_issues(spec.tier, [ServerSpec.model_construct(hostname=s.hostname, roles=s.roles, private_ip="10.0.0.1")
                                                for s in spec.servers])
    names = [s.hostname for s in spec.servers]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        issues.append(Issue(loc="servers", message=f"Hostname {dup} is used twice"))
    for i, s in enumerate(spec.servers):
        if s.ram_gb < standards.MIN_RAM_GB:
            issues.append(Issue(loc=f"servers[{i}].ram_gb", message=f"{s.hostname}: at least {standards.MIN_RAM_GB} GB RAM"))
    if not spec.ssh_cidrs and not default_ssh_cidrs():
        issues.append(Issue(loc="ssh_cidrs", message="Add the addresses allowed to SSH (Launchpad's and the engineers'). "
                                                     "Set IAC_SSH_ALLOWED_CIDRS on the server to add Launchpad's automatically"))
    if spec.dns:
        if not spec.site_name:
            issues.append(Issue(loc="site_name", message="A DNS record needs the site name"))
        elif spec.site_name != spec.dns.zone and not spec.site_name.endswith("." + spec.dns.zone):
            issues.append(Issue(loc="dns.zone", message=f"{spec.site_name} isn't inside the zone {spec.dns.zone}"))
        if acc is not None and acc.provider in ("azure", "gcp") and not spec.dns.zone_ref:
            issues.append(Issue(loc="dns.zone_ref", message="Azure needs the zone's resource group" if acc.provider == "azure"
                                else "Google Cloud needs the managed zone's name"))
        if acc is not None and spec.dns.zone_ref and not _SIMPLE.match(spec.dns.zone_ref):
            issues.append(Issue(loc="dns.zone_ref", message="Letters, digits, . _ ( ) - only"))
    q = select(InfraStack).where(InfraStack.client_id == client.id, InfraStack.name == spec.name)
    other = db.scalar(q)
    if other is not None and (stack is None or other.id != stack.id):
        issues.append(Issue(loc="name", message=f"{client.name} already has a stack named {spec.name}"))
    if stack is not None and stack.status not in ("draft", "destroyed") and acc is not None and acc.id != stack.cloud_account_id:
        issues.append(Issue(loc="cloud_account_id", message="The account of a built stack can't change. Destroy it first"))
    return spec, issues


def _spec_dict(spec: StackSpec) -> dict:
    return json.loads(spec.model_dump_json())


def save_stack(db: Session, client: Client, data: dict, actor: User, stack: InfraStack | None = None, request=None) -> InfraStack:
    spec, issues = validate_spec(db, client, data, stack)
    if issues or spec is None:
        raise SpecError(issues)
    acc = db.get(CloudAccount, spec.cloud_account_id)
    if stack is not None and active_run(db, stack):
        raise IacError("A plan or apply is running for this stack. Wait for it to finish")
    if stack is not None and stack.status != "draft" and spec.name != stack.name:
        raise SpecError([Issue(loc="name", message="A built stack's name is part of every resource name: it can't change")])
    new = stack is None
    if new:
        sid = uuid.uuid4()
        prefix = (acc.state or {}).get("key_prefix") or "launchpad"
        stack = InfraStack(id=sid, client_id=client.id, name=spec.name, state_key=f"{prefix}/{client.code}/{spec.name}-{str(sid)[:8]}.tfstate",
                           created_by_id=actor.id, status="draft", outputs={})
        db.add(stack)
    stack.cloud_account_id, stack.provider, stack.region = acc.id, acc.provider, spec.region
    stack.tier, stack.environment, stack.spec = spec.tier, spec.environment.value, _spec_dict(spec)
    if not new:
        stack.name = spec.name
    db.flush()
    audit.record(db, AuditAction.INFRA_STACK_CREATED if new else AuditAction.INFRA_STACK_UPDATED, actor=actor,
                 target_type="infra_stack", target_id=str(stack.id),
                 details={"client": client.code, "name": stack.name, "provider": stack.provider, "tier": stack.tier,
                          "servers": [s["hostname"] for s in stack.spec["servers"]]}, request=request)
    return stack


class SpecError(Exception):
    def __init__(self, issues: list[Issue]):
        super().__init__("; ".join(i.message for i in issues))
        self.issues = issues


def delete_stack(db: Session, stack: InfraStack, actor: User, request=None) -> None:
    if active_run(db, stack):
        raise IacError("A plan or apply is running for this stack")
    if stack.status not in ("draft", "destroyed") and stack.applied_at is not None:
        raise IacError("This stack has cloud resources. Plan and apply a destroy first, or they'd be left running")
    audit.record(db, AuditAction.INFRA_STACK_DELETED, actor=actor, target_type="infra_stack", target_id=str(stack.id),
                 details={"name": stack.name, "status": stack.status}, request=request)
    db.delete(stack)


# --------------------------------------------------------------------------- rendering


def _label(v: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "-", v.lower())[:63]


def tfvars(stack: InfraStack, client: Client) -> dict:
    spec = stack.spec
    web = next((s["hostname"] for s in spec["servers"] if "web" in s["roles"]), "")
    tags = {"managed-by": "launchpad-terraform", "launchpad-client": client.code, "launchpad-stack": stack.name,
            "launchpad-environment": stack.environment}
    out = {
        "name": f"lp-{stack.name}",
        "region": stack.region,
        "zone": spec.get("zone") or "",
        "network_cidr": spec["network_cidr"],
        "ssh_cidrs": sorted(set(spec.get("ssh_cidrs", []) + default_ssh_cidrs())),
        "ssh_user": SSH_USER,
        "ssh_public_key": client.ssh_public_key or "",
        "servers": {s["hostname"]: {"roles": s["roles"], "instance_type": s["instance_type"], "disk_gb": s["disk_gb"]}
                    for s in spec["servers"]},
        "tags": {k: _label(v) for k, v in tags.items()} if stack.provider == "gcp" else tags,
        "dns_zone": (spec.get("dns") or {}).get("zone", ""),
        "dns_zone_ref": (spec.get("dns") or {}).get("zone_ref", ""),
        "dns_record": spec.get("site_name", "") if spec.get("dns") else "",
        "web_server": web,
    }
    if stack.provider == "gcp":
        out["project"] = stack.account.auth["project_id"]
    return out


def backend_hcl(stack: InfraStack) -> str:
    st = stack.account.state or {}
    q = json.dumps  # HCL string literal; every value was validated against a strict pattern
    if stack.provider == "aws":
        lines = [f"bucket       = {q(st['bucket'])}", f"key          = {q(stack.state_key)}", f"region       = {q(st['region'])}",
                 "encrypt      = true", "use_lockfile = true"]
    elif stack.provider == "azure":
        lines = [f"resource_group_name  = {q(st['resource_group'])}", f"storage_account_name = {q(st['storage_account'])}",
                 f"container_name       = {q(st['container'])}", f"key                  = {q(stack.state_key)}",
                 "use_azuread_auth     = true"]
    else:
        lines = [f"bucket = {q(st['bucket'])}", f"prefix = {q(stack.state_key.removesuffix('.tfstate'))}"]
    return "\n".join(lines) + "\n"


def render(stack: InfraStack, client: Client) -> dict[str, str]:
    """The Terraform project for this stack: static root + module, plus the two generated files."""
    files: dict[str, str] = {}
    root, module = tf_dir() / "roots" / stack.provider, tf_dir() / "modules" / stack.provider
    for f in sorted(root.glob("*.tf")):
        files[f.name] = f.read_text(encoding="utf-8")
    for f in sorted(module.glob("*.tf")):
        files[f"modules/frappe_stack/{f.name}"] = f.read_text(encoding="utf-8")
    files["terraform.tfvars.json"] = json.dumps(tfvars(stack, client), indent=2, sort_keys=True) + "\n"
    files["backend.hcl"] = backend_hcl(stack)
    return files


def spec_hash(stack: InfraStack, client: Client) -> str:
    """Fingerprint of everything Terraform is given. A plan is approvable only while this is unchanged."""
    files = render(stack, client)
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


ENV_NAMES = {
    "aws": ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION"],
    "azure": ["ARM_CLIENT_ID", "ARM_CLIENT_SECRET", "ARM_TENANT_ID", "ARM_SUBSCRIPTION_ID"],
    "gcp": ["GOOGLE_CREDENTIALS (the key JSON, or GOOGLE_APPLICATION_CREDENTIALS=<path>)", "GOOGLE_PROJECT"],
}


def readme(stack: InfraStack, client: Client) -> str:
    v = versions()
    servers = "\n".join(f"| {s['hostname']} | {', '.join(s['roles'])} | {s['instance_type']} | {s['disk_gb']} GB |" for s in stack.spec["servers"])
    return f"""# {client.name}: {stack.name} ({PROVIDERS[stack.provider]['label']}, Tier {stack.tier})

Generated by Launchpad on {utcnow():%Y-%m-%d %H:%M} UTC. This is a complete Terraform project: you
can run it yourself, keep it in your own Git repository, or let Launchpad run it.

| Server | Roles | Type | Disk |
|---|---|---|---|
{servers}

Region `{stack.region}`, network `{stack.spec['network_cidr']}`, environment `{stack.environment}`.

## Run it

Requires Terraform {v['terraform']} (or newer 1.x). Credentials come from environment variables, never files:

{chr(10).join('- `' + n + '`' for n in ENV_NAMES[stack.provider])}

```sh
terraform init -backend-config=backend.hcl
terraform plan -out=tfplan
terraform apply tfplan
terraform output -json servers
```

State is stored in your own account (`backend.hcl`); Launchpad and anyone with this folder share it, so
plan before every apply. To remove everything: `terraform plan -destroy -out=tfplan && terraform apply tfplan`.

## What it creates

- A private network ({stack.spec['network_cidr']}; servers use its first /24) with internet access.
- Firewall: SSH (22) only from {', '.join(tfvars(stack, client)['ssh_cidrs'])}; HTTP/HTTPS (80, 443) to web
  servers from anywhere; all traffic between the stack's servers.
- Ubuntu 24.04 servers with the client's Launchpad SSH key for user `{SSH_USER}`, and a static public IP each.
- {"A DNS A record " + stack.spec['site_name'] + " -> the web server." if stack.spec.get('dns') else "No DNS record (point the site's DNS at the web server's IP)."}

Frappe itself is installed afterwards by Launchpad's Ansible roles (Deployments -> preflight -> plan -> approve).
"""


def project_zip(stack: InfraStack, client: Client) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in render(stack, client).items():
            z.writestr(f"{stack.name}/{name}", text)
        z.writestr(f"{stack.name}/README.md", readme(stack, client))
        z.writestr(f"{stack.name}/.gitignore", ".terraform/\n*.tfstate\n*.tfstate.*\ntfplan\ncrash.log\n")
    return buf.getvalue()


# --------------------------------------------------------------------------- pre-fill


def from_intake(db: Session, intake, account: CloudAccount, region: str, tier: int | None = None) -> dict:
    """Stack form data from a sizing intake: servers sized by the recommendation, the nearest instance
    type from this provider's price catalog for the region (blank when no catalog is cached)."""
    from app.services import pricing, sizing  # noqa: PLC0415
    from app.services.pricing.estimate import nearest  # noqa: PLC0415

    wiz = sizing.wizard_prefill(intake.recommendation, intake.data, tier)
    cat = pricing.catalog(db, PROVIDERS[account.provider]["pricing"], region)
    servers = []
    for s in wiz["servers"]:
        inst = nearest(cat.items, s["vcpu"], s["ram_gb"]) if cat and cat.items else None
        servers.append({"hostname": s["hostname"], "roles": s["roles"], "vcpu": s["vcpu"], "ram_gb": s["ram_gb"],
                        "disk_gb": max(s["disk_gb"], standards.MIN_DISK_GB), "instance_type": inst["sku"] if inst else ""})
    return {"name": re.sub(r"[^a-z0-9-]", "-", intake.name.lower()).strip("-")[:21] or "stack", "cloud_account_id": str(account.id),
            "tier": wiz["tier"], "region": region, "environment": wiz["servers"][0].get("environment", "staging") if wiz["servers"] else "staging",
            "servers": servers, "network_cidr": DEFAULT_NETWORK, "ssh_cidrs": [], "priced": bool(cat and cat.items)}


def wizard_prefill(stack: InfraStack) -> dict:
    """Deployment-wizard data for a built stack (same shape as an uploaded inventory)."""
    if stack.status != "applied":
        raise IacError("Apply the stack first: the wizard needs the servers' IP addresses")
    out = (stack.outputs or {}).get("servers", {})
    servers = []
    for s in stack.spec["servers"]:
        o = out.get(s["hostname"], {})
        servers.append({"hostname": s["hostname"], "public_ip": o.get("public_ip") or None, "private_ip": o.get("private_ip") or None,
                        "roles": s["roles"], "vcpu": s["vcpu"], "ram_gb": s["ram_gb"], "disk_gb": s["disk_gb"],
                        "ssh_user": SSH_USER, "environment": stack.environment})
    data = {"tier": stack.tier, "servers": servers}
    if stack.spec.get("site_name"):
        data["site_name"] = stack.spec["site_name"]
    return data


def sync_deployment(db: Session, stack: InfraStack) -> list[str]:
    """Copy applied IPs onto the linked deployment's servers (matched by hostname). Returns what changed."""
    if stack.deployment_id is None:
        return []
    dep = db.get(Deployment, stack.deployment_id)
    out = (stack.outputs or {}).get("servers", {})
    changed = []
    for s in dep.servers if dep else []:
        o = out.get(s.hostname)
        if not o:
            continue
        for attr in ("public_ip", "private_ip"):
            if o.get(attr) and getattr(s, attr) != o[attr]:
                changed.append(f"{s.hostname} {attr}: {getattr(s, attr) or '-'} -> {o[attr]}")
                setattr(s, attr, o[attr])
    return changed


# --------------------------------------------------------------------------- runs: start + approve


STALE_AFTER = timedelta(seconds=TIMEOUT * 2)


def active_run(db: Session, stack: InfraStack) -> InfraRun | None:
    """The stack's pending/approved/running run. A run still "running" long after Terraform's own timeout
    means its worker died: it's marked failed so the stack isn't blocked (state locks protect the cloud)."""
    run = db.scalar(select(InfraRun).where(InfraRun.stack_id == stack.id, InfraRun.status.in_(ACTIVE)))
    if run is None or run.status != "running" or run.started_at is None:
        return run
    started = run.started_at if run.started_at.tzinfo else run.started_at.replace(tzinfo=utcnow().tzinfo)
    if utcnow() - started > STALE_AFTER:
        run.status, run.finished_at = "failed", utcnow()
        run.error_summary = "The worker stopped during this run. Plan again; if Terraform reports a state lock, release it in the bucket."
        if run.kind == "apply":
            stack.status = "failed"
        return None
    return run


def start_plan(db: Session, stack: InfraStack, user: User, mode: str = "apply", request=None) -> InfraRun:
    client = db.get(Client, stack.client_id)
    if mode not in ("apply", "destroy"):
        raise IacError("mode must be apply or destroy")
    if active_run(db, stack):
        raise IacError("A plan or apply is already running for this stack")
    if mode == "destroy":
        if user.role != UserRole.admin:
            raise IacError("Only an admin can plan a destroy")
        if stack.status in ("draft", "destroyed"):
            raise IacError("Nothing to destroy: this stack hasn't been built")
    if not client.ssh_public_key:
        raise IacError("Generate the client's SSH key first (client page): the servers are created with it")
    _, issues = validate_spec(db, client, stack.spec, stack)
    if issues:
        raise SpecError(issues)
    _credentials_exist(db, stack.account)
    run = InfraRun(stack_id=stack.id, kind="plan", mode=mode, status="pending", requested_by_id=user.id,
                   spec_hash=spec_hash(stack, client), changes={}, log="")
    db.add(run)
    db.flush()
    audit.record(db, AuditAction.INFRA_PLAN_STARTED, actor=user, target_type="infra_stack", target_id=str(stack.id),
                 details={"run": str(run.id), "mode": mode}, request=request)
    return run


def _credentials_exist(db: Session, acc: CloudAccount) -> None:
    if db.scalar(select(Secret.id).where(Secret.client_id == acc.client_id, Secret.name == _secret_name(acc.id))) is None:
        raise IacError(f"The cloud account {acc.name} has no {SECRET_LABEL[acc.provider]}")


def needs_admin(stack: InfraStack, plan: InfraRun) -> str | None:
    """Why approving this plan needs an admin, or None."""
    if stack.environment == Environment.production.value:
        return "This is a production stack"
    if plan.mode == "destroy":
        return "This plan destroys the stack"
    summary = (plan.changes or {}).get("summary", {})
    if summary.get("destroy") or summary.get("replace"):
        return "This plan deletes or replaces existing resources"
    return None


def approve(db: Session, plan: InfraRun, user: User, request=None) -> InfraRun:
    stack = plan.stack
    client = db.get(Client, stack.client_id)
    if plan.kind != "plan" or plan.status != "succeeded":
        raise IacError("Only a successful plan can be approved")
    latest = db.scalar(select(InfraRun).where(InfraRun.stack_id == stack.id, InfraRun.kind == "plan").order_by(InfraRun.created_at.desc()))
    if latest is None or latest.id != plan.id:
        raise IacError("A newer plan exists. Review and approve that one")
    if db.scalar(select(InfraRun.id).where(InfraRun.plan_run_id == plan.id)):
        raise IacError("This plan was already approved")
    finished = plan.finished_at if plan.finished_at is None or plan.finished_at.tzinfo else plan.finished_at.replace(tzinfo=utcnow().tzinfo)
    if finished is None or utcnow() - finished > PLAN_MAX_AGE:
        raise IacError("This plan is older than 24 hours. Run a new plan")
    if not plan.plan_blob:
        raise IacError("This plan has no saved plan file. Run a new plan")
    if not (plan.changes or {}).get("summary", {}).get("total"):
        raise IacError("Nothing to change: the cloud already matches this stack")
    if plan.spec_hash != spec_hash(stack, client):
        raise IacError("The stack changed after this plan. Run a new plan")
    if active_run(db, stack):
        raise IacError("A plan or apply is already running for this stack")
    reason = needs_admin(stack, plan)
    if reason and user.role != UserRole.admin:
        raise IacError(f"{reason}. Only an admin can approve it")
    run = InfraRun(stack_id=stack.id, kind="apply", mode=plan.mode, status="approved", requested_by_id=user.id,
                   approved_by_id=user.id, approved_at=utcnow(), plan_run_id=plan.id, spec_hash=plan.spec_hash,
                   changes=plan.changes, log="")
    db.add(run)
    stack.status = "destroying" if plan.mode == "destroy" else "applying"
    db.flush()
    audit.record(db, AuditAction.INFRA_APPROVED, actor=user, target_type="infra_stack", target_id=str(stack.id),
                 details={"plan_run": str(plan.id), "apply_run": str(run.id), "mode": plan.mode,
                          "summary": (plan.changes or {}).get("summary")}, request=request)
    return run


# --------------------------------------------------------------------------- runs: execution


Runner = Callable[[list[str], Path, dict, Callable[[str], None], int], int]


def subprocess_runner(args: list[str], cwd: Path, env: dict, on_line: Callable[[str], None], timeout: int) -> int:
    """Run Terraform, streaming combined output line by line. Kills it after `timeout` seconds."""
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)  # noqa: S603
    deadline = time.monotonic() + timeout
    assert proc.stdout is not None
    for line in proc.stdout:
        on_line(line.rstrip("\n"))
        if time.monotonic() > deadline:
            proc.kill()
            on_line(f"Stopped: Terraform ran longer than {timeout // 60} minutes")
            return 124
    return proc.wait()


@contextmanager
def _plugin_lock():
    """Serialise `terraform init` on the shared plugin cache (it isn't safe for concurrent writers)."""
    cache = get_settings().terraform_plugin_cache_dir
    if not cache or fcntl is None:
        yield
        return
    Path(cache).mkdir(parents=True, exist_ok=True)
    with open(Path(cache) / ".launchpad.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def base_env(workdir: Path) -> dict[str, str]:
    """A clean environment: never Launchpad's own (database URL, JWT and encryption keys)."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(workdir / ".home"),
           "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1"}
    cache = get_settings().terraform_plugin_cache_dir
    if cache:
        env["TF_PLUGIN_CACHE_DIR"] = cache
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SystemRoot"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def summarize(show: dict) -> dict:
    """Resource changes from `terraform show -json tfplan`: addresses and actions only, no values."""
    resources, counts = [], {"add": 0, "change": 0, "destroy": 0, "replace": 0}
    for rc in show.get("resource_changes") or []:
        actions = (rc.get("change") or {}).get("actions") or []
        if actions in (["no-op"], ["read"]):
            continue
        if "create" in actions and "delete" in actions:
            kind = "replace"
        elif actions == ["create"]:
            kind = "add"
        elif actions == ["delete"]:
            kind = "destroy"
        else:
            kind = "change"
        counts[kind] += 1
        resources.append({"address": rc.get("address"), "type": rc.get("type"), "action": kind})
    return {"summary": {**counts, "total": sum(counts.values())}, "resources": resources[:500]}


class _Log:
    def __init__(self, db: Session, run: InfraRun, masker: Masker):
        self.db, self.run, self.mask, self._last = db, run, masker, 0.0

    def __call__(self, line: str) -> None:
        if len(self.run.log or "") < LOG_LIMIT:
            self.run.log = (self.run.log or "") + self.mask(line) + "\n"
        if time.monotonic() - self._last > 1.5:
            self.db.commit()
            self._last = time.monotonic()

    def note(self, text: str) -> None:
        self(f"== {text}")


def execute(db: Session, run: InfraRun, runner: Runner = subprocess_runner, check_runner=None) -> InfraRun:
    """Run a plan, or apply the saved plan of an approved run. Commits progress as it goes."""
    stack = run.stack
    client = db.get(Client, stack.client_id)
    masker = Masker()
    log = _Log(db, run, masker)
    tf = get_settings().terraform_binary
    workdir = Path(tempfile.mkdtemp(prefix="lp-tf-"))
    try:
        if run.kind == "apply" and not (run.approved_by_id and run.approved_at and run.plan_run_id):
            raise IacError("Refusing to apply: this run has no recorded approval")
        run.status, run.started_at = "running", utcnow()
        db.commit()

        secret = _credentials(db, stack.account, purpose=f"terraform {run.kind} {run.id}")
        for v in _mask_values(stack.provider, secret):
            masker.add(v)
        env = {**base_env(workdir), **provider_env(stack.account, secret, stack.region)}
        del secret
        (workdir / ".home").mkdir()
        for name, text in render(stack, client).items():
            path = workdir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        db.commit()

        def tf_run(phase: str, args: list[str], capture: list[str] | None = None) -> int:
            run.phase = phase
            log.note(f"terraform {' '.join(args)}")
            db.commit()
            sink = capture.append if capture is not None else log
            return runner([tf, *args], workdir, env, sink, TIMEOUT)

        if run.kind == "plan" and get_settings().shield_code_checks:
            # Phase 20D: misconfiguration checks of the generated project (trivy config). Never blocks the plan.
            try:
                from app.services import codecheck  # noqa: PLC0415

                chk = codecheck.check_terraform(db, run, stack, workdir, **({"runner": check_runner} if check_runner else {}))
                s = codecheck.summarize(chk.findings or [])
                log.note(f"Terraform checks (trivy config): {s['critical']} critical, {s['high']} high, {s['medium']} medium, "
                         f"{s['low']} low" + (f" ({chk.error})" if chk.error else "") + ". They never block the plan; see Shield")
            except Exception as exc:  # noqa: BLE001
                log.note(f"Terraform checks didn't run ({exc.__class__.__name__})")
            db.commit()

        with _plugin_lock():
            rc = tf_run("init", ["init", "-input=false", "-no-color", "-backend-config=backend.hcl"])
        if rc != 0:
            raise IacError("terraform init failed: check the state bucket and the account's permissions (log above)")

        if run.kind == "plan":
            args = ["plan", "-input=false", "-no-color", "-lock-timeout=120s", "-detailed-exitcode", "-out=tfplan"]
            rc = tf_run("plan", args + (["-destroy"] if run.mode == "destroy" else []))
            if rc not in (0, 2):
                raise IacError("terraform plan failed (log above)")
            shown: list[str] = []
            if tf_run("show", ["show", "-json", "tfplan"], capture=shown) != 0:
                raise IacError("Couldn't read the saved plan")
            run.changes = summarize(json.loads("\n".join(shown) or "{}"))
            run.plan_blob = crypto.encrypt(base64.b64encode((workdir / "tfplan").read_bytes()).decode()).decode()
            s = run.changes["summary"]
            log.note(f"Plan: {s['add']} to add, {s['change']} to change, {s['replace']} to replace, {s['destroy']} to destroy")
            if stack.status in ("draft", "failed", "planned") and run.mode == "apply":
                stack.status = "planned" if s["total"] else stack.status
            run.status = "succeeded"
        else:
            plan = db.get(InfraRun, run.plan_run_id)
            if plan is None or not plan.plan_blob:
                raise IacError("The approved plan file is gone. Run a new plan")
            (workdir / "tfplan").write_bytes(base64.b64decode(crypto.decrypt(plan.plan_blob.encode())))
            rc = tf_run("apply", ["apply", "-input=false", "-no-color", "-lock-timeout=120s", "tfplan"])
            plan.plan_blob = None  # a saved plan can be applied once
            if rc != 0:
                raise IacError("terraform apply failed (log above). Fix the cause, then plan again: Terraform continues "
                               "from what was already created")
            if run.mode == "destroy":
                stack.status, stack.outputs = "destroyed", {}
                log.note("Destroyed. The stack's servers no longer exist")
            else:
                out: list[str] = []
                if tf_run("outputs", ["output", "-json"], capture=out) != 0:
                    raise IacError("Applied, but couldn't read the outputs. Plan again to refresh them")
                raw = json.loads("\n".join(out) or "{}")
                stack.outputs = {k: v.get("value") for k, v in raw.items()}
                stack.status, stack.applied_at = "applied", utcnow()
                for line in sync_deployment(db, stack):
                    log.note(f"Deployment updated: {line}")
                for host, o in (stack.outputs.get("servers") or {}).items():
                    log.note(f"{host}: public {o.get('public_ip')}, private {o.get('private_ip')}")
            run.status = "succeeded"
    except Exception as exc:  # noqa: BLE001 - every failure must end the run cleanly
        run.status = "failed"
        tail = "\n".join((run.log or "").strip().splitlines()[-6:])
        run.error_summary = masker(f"{exc}")[:1000] + (f"\n\n{tail}" if tail else "")
        if run.kind == "apply":
            stack.status = "failed"
    finally:
        run.finished_at = utcnow()
        db.commit()
        shutil.rmtree(workdir, ignore_errors=True)
    return run


# --------------------------------------------------------------------------- views


def run_out(db: Session, run: InfraRun, log: bool = False) -> dict:
    users = {u.id: u.email for u in db.scalars(select(User).where(User.id.in_([x for x in (run.requested_by_id, run.approved_by_id) if x])))}
    out = {"id": str(run.id), "stack_id": str(run.stack_id), "kind": run.kind, "mode": run.mode, "status": run.status,
           "phase": run.phase, "requested_by": users.get(run.requested_by_id), "approved_by": users.get(run.approved_by_id),
           "approved_at": run.approved_at, "plan_run_id": str(run.plan_run_id) if run.plan_run_id else None,
           "changes": run.changes or {}, "error_summary": run.error_summary, "created_at": run.created_at,
           "started_at": run.started_at, "finished_at": run.finished_at, "has_plan_file": bool(run.plan_blob)}
    if log:
        out["log"] = run.log or ""
    return out


def stack_out(db: Session, stack: InfraStack, detail: bool = False) -> dict:
    client = db.get(Client, stack.client_id)
    runs = list(stack.runs)
    latest_plan = next((r for r in runs if r.kind == "plan"), None)
    approvable = None
    if latest_plan and latest_plan.status == "succeeded" and latest_plan.plan_blob and \
            not any(r.plan_run_id == latest_plan.id for r in runs):
        approvable = {"run_id": str(latest_plan.id), "needs_admin": needs_admin(stack, latest_plan),
                      "stale": latest_plan.spec_hash != spec_hash(stack, client),
                      "summary": (latest_plan.changes or {}).get("summary", {})}
    dep = db.get(Deployment, stack.deployment_id) if stack.deployment_id else None
    out = {"id": str(stack.id), "client_id": str(stack.client_id), "client_name": client.name, "name": stack.name,
           "provider": stack.provider, "provider_label": PROVIDERS[stack.provider]["label"], "region": stack.region,
           "tier": stack.tier, "environment": stack.environment, "status": stack.status,
           "cloud_account_id": str(stack.cloud_account_id), "cloud_account_name": stack.account.name,
           "servers": len(stack.spec.get("servers", [])), "site_name": stack.spec.get("site_name") or None,
           "deployment_id": str(dep.id) if dep else None, "deployment_site": dep.site_name if dep else None,
           "applied_at": stack.applied_at, "created_at": stack.created_at, "updated_at": stack.updated_at,
           "active_run": run_out(db, active_run(db, stack)) if active_run(db, stack) else None, "approvable": approvable}
    if detail:
        out.update({"spec": stack.spec, "outputs": stack.outputs or {}, "state_key": stack.state_key,
                    "always_ssh_cidrs": default_ssh_cidrs(), "runs": [run_out(db, r) for r in runs[:30]],
                    "terraform_version": versions()["terraform"]})
    return out
