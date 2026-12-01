"""Client portal: self-service site launch and a small dashboard (Phase 21, docs/decisions.md D33).

A client's own admin launches a Frappe site, adds an app to a launched site, deletes a launched site or takes a backup,
without an engineer. Nothing new runs on servers: every request is a Phase 16 day-2 operation (tested `day2` role).

    client request -> checks (policy, quota, name, DNS)  -> day-2 plan (read-only)
                   -> clean plan that fits the policy    -> day-2 change approved by the launch policy -> outcome

The approval: an engineer (an admin on production) saves the bench's launch policy, which is recorded as an approval
(who, when, revision). A request that fits the policy runs under that approval; the run records approved_by = the
policy's approver, approved_at = when they approved it, and params.approval = which policy and revision. Anything
outside the policy is refused. On production the change waits for the client's maintenance window unless the policy
(admin-approved) says it may run any time.

Client users never see servers, IPs, keys, logs or runs: only plain-language status. A failed request raises an
incident for the team (alerts rule `portal_request`), which an engineer retries or closes.
"""

import re
import secrets as pysecrets
import uuid
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import standards
from app.models import Client, Deployment, FrappeBackup, FrappeSite, Run, RunKind, RunStatus, RunStepStatus, User, UserRole
from app.models.base import utcnow
from app.models.monitoring import MetricSample
from app.models.portal import LaunchPolicy, PortalRequest, SiteUptime
from app.models.security import SiteCertificate
from app.services import audit, day2, deploy, existing, hosting
from app.services.audit import AuditAction

SKIP = {"skip_client_scope": True}
OPS = {"site_add": "Launch a website", "app_install": "Add an app", "site_delete": "Delete a website",
       "backup": "Back up now"}
ACTIVE = ("queued", "planning", "waiting_window", "running")
STAGES = ["Preparing", "Creating database", "Installing apps", "Securing with SSL", "Ready"]
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_SITES_LIMIT = 200


class PortalError(Exception):
    """A request the portal refuses. `code`: 403 (not allowed), 404, 409 (busy/conflict), 422 (fix the input)."""

    def __init__(self, message: str, code: int = 422):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- benches and policies (engineers)


def entry_ips(dep: Deployment) -> list[str]:
    """Where a site's DNS must point: the web server (Tier 3), else the app server(s) running nginx."""
    web = [s.public_ip for s in dep.servers if "web" in (s.roles or []) and s.public_ip]
    if web:
        return sorted(set(web))
    return sorted({s.public_ip for s in dep.servers if s.public_ip and "db" not in (s.roles or [])})


def installed(db: Session, dep: Deployment) -> bool:
    return bool(db.scalar(select(Run.id).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute,
                                               Run.status == RunStatus.succeeded).limit(1)))


def eligible(db: Session, dep: Deployment) -> str | None:
    """Why this deployment can't be launch-ready, or None."""
    if hosting.is_hosting(dep) or existing.is_existing(dep):
        return "Only benches Launchpad installed can be launch-ready"
    if dep.tier == 3:
        return "Tier 3 needs the web proxy changed for each new site; not supported yet"
    if not installed(db, dep):
        return "Finish the install first"
    return None


def _clean_domain(d: str) -> str:
    d = (d or "").strip().lower().rstrip(".")
    if not day2.SITE.match(d):
        raise PortalError(f"{d or 'An empty value'} isn't a domain (e.g. sites.acme.com)")
    return d


def clean_policy(dep: Deployment, body: dict) -> dict:
    bench_apps = [a["name"] for a in dep.apps or []]
    apps = []
    for a in body.get("allowed_apps") or []:
        a = str(a).strip().lower()
        if a and a not in apps:
            if a not in bench_apps:
                raise PortalError(f"{a} isn't on this bench. Allowed apps must already be installed on the bench")
            apps.append(a)
    parents = []
    for d in body.get("parent_domains") or []:
        d = _clean_domain(d)
        if d not in parents:
            parents.append(d)
    if not parents and not body.get("allow_custom_domains"):
        raise PortalError("Give at least one parent domain for subdomains, or allow custom domains")
    label = str(body.get("label") or dep.name).strip()[:100]
    if not label:
        raise PortalError("Give the bench a name the client will see")
    try:
        max_sites = int(body.get("max_sites", 5))
        min_free = int(body.get("min_free_disk_gb", 10))
    except (TypeError, ValueError):
        raise PortalError("Site quota and free disk must be whole numbers") from None
    if not 0 <= max_sites <= MAX_SITES_LIMIT:
        raise PortalError(f"The site quota must be between 0 and {MAX_SITES_LIMIT}")
    if not 3 <= min_free <= 1000:
        raise PortalError("Keep between 3 and 1000 GB free (a launch needs room for the backup and build)")
    return {"label": label, "allowed_apps": apps, "parent_domains": parents, "max_sites": max_sites,
            "min_free_disk_gb": min_free, "allow_custom_domains": bool(body.get("allow_custom_domains")),
            "allow_app_install": bool(body.get("allow_app_install", True)),
            "allow_site_delete": bool(body.get("allow_site_delete", True)),
            "run_anytime": bool(body.get("run_anytime")), "enabled": bool(body.get("enabled", True))}


def check_dns(dep: Deployment, parents: list[str], resolver=None) -> dict:
    """Wildcard DNS: a random name under each parent domain must resolve to the bench."""
    resolve = resolver or day2._resolve  # noqa: SLF001
    want = entry_ips(dep)
    out = {}
    for parent in parents:
        got = resolve(f"lp-check-{pysecrets.token_hex(4)}.{parent}")
        ok = bool(got) and (not want or bool(set(got) & set(want)))
        out[parent] = {"ok": ok, "resolved": got, "expected": want, "checked_at": utcnow().isoformat()}
    return out


def save_policy(db: Session, dep: Deployment, user: User, body: dict, resolver=None) -> tuple[LaunchPolicy, list[str]]:
    """Create or change a launch policy. Saving is the recorded approval. Returns (policy, warnings)."""
    why = eligible(db, dep)
    if why:
        raise PortalError(why, 409)
    production = deploy.requires_admin(dep)
    if production and user.role != UserRole.admin:
        raise PortalError("This bench is production. Only an admin can approve its launch policy", 403)
    values = clean_policy(dep, body)
    if values["run_anytime"] and not production:
        values["run_anytime"] = False  # windows only apply to production
    pol = db.scalar(select(LaunchPolicy).where(LaunchPolicy.deployment_id == dep.id))
    if pol is None:
        pol = LaunchPolicy(deployment_id=dep.id, client_id=dep.client_id, revision=0)
        db.add(pol)
    for k, v in values.items():
        setattr(pol, k, v)
    pol.revision = (pol.revision or 0) + 1
    pol.approved_by_id, pol.approved_at = user.id, utcnow()
    pol.dns_check = check_dns(dep, values["parent_domains"], resolver)
    db.flush()
    warnings = [f"*.{p} doesn't point to this bench yet ({', '.join(c['expected']) or 'its public IP'}). Subdomain launches "
                "will be refused until it does" for p, c in pol.dns_check.items() if not c["ok"]]
    if values["max_sites"] < sites_used(db, pol, dep):
        warnings.append("The bench already has more added sites than the new quota; no new launches until some are deleted")
    return pol, warnings


def approver_problem(db: Session, pol: LaunchPolicy, dep: Deployment) -> str | None:
    """A policy's approval stops counting if its approver can no longer approve this bench."""
    if not pol.enabled:
        return "Self-service is turned off for this server"
    u = db.get(User, pol.approved_by_id) if pol.approved_by_id else None
    if u is None or not u.is_active or u.is_client_user:
        return "The launch policy needs to be approved again by the team"
    if deploy.requires_admin(dep) and u.role != UserRole.admin:
        return "The launch policy needs to be approved again by an admin"
    return None


def policy_out(db: Session, pol: LaunchPolicy | None, dep: Deployment) -> dict:
    base = {"eligible": eligible(db, dep) is None, "why_not": eligible(db, dep), "production": deploy.requires_admin(dep),
            "bench_apps": [a["name"] for a in dep.apps or []], "entry_ips": entry_ips(dep)}
    if pol is None:
        return {**base, "policy": None}
    u = db.get(User, pol.approved_by_id) if pol.approved_by_id else None
    return {**base, "policy": {
        "id": str(pol.id), "enabled": pol.enabled, "label": pol.label, "allowed_apps": pol.allowed_apps,
        "max_sites": pol.max_sites, "min_free_disk_gb": pol.min_free_disk_gb, "parent_domains": pol.parent_domains,
        "allow_custom_domains": pol.allow_custom_domains, "allow_app_install": pol.allow_app_install,
        "allow_site_delete": pol.allow_site_delete, "run_anytime": pol.run_anytime, "revision": pol.revision,
        "approved_by": u.email if u else None, "approved_at": pol.approved_at, "dns_check": pol.dns_check,
        "sites_used": sites_used(db, pol, dep), "problem": approver_problem(db, pol, dep)}}


# --------------------------------------------------------------------------- client side: what they may use


def sites_used(db: Session, pol: LaunchPolicy, dep: Deployment) -> int:
    pending = db.scalar(select(func.count()).select_from(PortalRequest).where(
        PortalRequest.deployment_id == dep.id, PortalRequest.op == "site_add", PortalRequest.status.in_(ACTIVE)))
    return len(dep.extra_sites or []) + int(pending or 0)


def policies(db: Session, client_id: uuid.UUID) -> list[tuple[LaunchPolicy, Deployment]]:
    rows = db.execute(select(LaunchPolicy, Deployment).join(Deployment, Deployment.id == LaunchPolicy.deployment_id)
                      .where(LaunchPolicy.client_id == client_id, LaunchPolicy.enabled.is_(True))
                      .order_by(LaunchPolicy.label)).all()
    return [(p, d) for p, d in rows]


def _policy_for(db: Session, user: User, policy_id) -> tuple[LaunchPolicy, Deployment]:
    for pol, dep in policies(db, user.client_id):
        if str(pol.id) == str(policy_id):
            return pol, dep
    raise PortalError("That server isn't available for self-service", 404)


def _policy_of_site(db: Session, user: User, site: str) -> tuple[LaunchPolicy, Deployment]:
    for pol, dep in policies(db, user.client_id):
        if site in day2.sites(dep):
            return pol, dep
    raise PortalError("That website isn't on a server you can manage here. Ask the team", 404)


def taken(db: Session, site: str) -> bool:
    """A site name in use anywhere in Launchpad (any client), or being launched now."""
    for name, extra in db.execute(select(Deployment.site_name, Deployment.extra_sites), execution_options=SKIP):
        if name == site or any(s.get("site_name") == site for s in extra or []):
            return True
    return bool(db.scalar(select(PortalRequest.id).where(PortalRequest.site_name == site, PortalRequest.op == "site_add",
                                                        PortalRequest.status.in_(ACTIVE)).limit(1), execution_options=SKIP))


def _busy_site(db: Session, dep: Deployment, site: str) -> bool:
    return bool(db.scalar(select(PortalRequest.id).where(PortalRequest.deployment_id == dep.id, PortalRequest.site_name == site,
                                                        PortalRequest.status.in_(ACTIVE)).limit(1)))


# --------------------------------------------------------------------------- client side: requests


def _require_admin(user: User) -> None:
    if user.role != UserRole.client_admin:
        raise PortalError("Only your organisation's portal admins can do this", 403)


def launch(db: Session, user: User, body: dict, resolver=None) -> PortalRequest:
    """Launch a website: site address, apps, first user."""
    _require_admin(user)
    pol, dep = _policy_for(db, user, body.get("policy_id"))
    problem = approver_problem(db, pol, dep)
    if problem:
        raise PortalError(problem, 409)
    kind = body.get("domain_kind") or "subdomain"
    if kind == "subdomain":
        label = str(body.get("subdomain") or "").strip().lower()
        if not LABEL.match(label):
            raise PortalError("The site name may use lowercase letters, digits and dashes (e.g. hr or acme-shop)")
        parent = str(body.get("parent_domain") or (pol.parent_domains[0] if pol.parent_domains else "")).strip().lower()
        if parent not in pol.parent_domains:
            raise PortalError("Pick one of the offered domains")
        site = f"{label}.{parent}"
    elif kind == "custom":
        if not pol.allow_custom_domains:
            raise PortalError("Your own domains aren't enabled for this server. Ask the team", 403)
        site = _clean_domain(body.get("custom_domain") or "")
        if any(site == p or site.endswith("." + p) for p in pol.parent_domains):
            kind = "subdomain"  # under an offered domain after all
    else:
        raise PortalError("Choose a subdomain or your own domain")
    if taken(db, site):
        raise PortalError(f"{site} is already taken. Choose another name", 409)
    apps = []
    for a in body.get("apps") or []:
        a = str(a).strip().lower()
        if a and a not in apps:
            if a not in pol.allowed_apps:
                raise PortalError(f"{a} isn't available on this server. Available: {', '.join(pol.allowed_apps) or 'none'}", 403)
            apps.append(a)
    if sites_used(db, pol, dep) >= pol.max_sites:
        raise PortalError(f"This server's limit of {pol.max_sites} website(s) is reached. Delete one or ask the team "
                          "for a higher limit", 409)
    try:
        first = day2.clean_first_user(body.get("first_user") or {})
    except day2.Day2Error as exc:
        raise PortalError(str(exc)) from None
    want = entry_ips(dep)
    got = (resolver or day2._resolve)(site)  # noqa: SLF001
    if not got or (want and not set(got) & set(want)):
        where = ", ".join(want) or "the server"
        if kind == "custom":
            raise PortalError(f"{site} doesn't point to your server yet. At your DNS provider, add an A record for {site} "
                              f"pointing to {where}, wait a few minutes, then try again")
        raise PortalError(f"{site} doesn't resolve to your server yet. The team needs to finish the DNS setup "
                          f"for {site.split('.', 1)[1]}", 409)
    raw = {"site_name": site, "apps": apps, "ssl": bool(dep.ssl_enabled), "first_user": first}
    return _start(db, user, pol, dep, "site_add", site, raw, {"apps": apps, "first_user": first, "domain_kind": kind})


def add_app(db: Session, user: User, site: str, app: str) -> PortalRequest:
    _require_admin(user)
    pol, dep = _policy_of_site(db, user, site)
    problem = approver_problem(db, pol, dep)
    if problem:
        raise PortalError(problem, 409)
    if not pol.allow_app_install:
        raise PortalError("Adding apps isn't enabled for this server. Ask the team", 403)
    if site == dep.site_name:
        raise PortalError("Apps on the server's main website are added by the team. Ask them", 403)
    app = (app or "").strip().lower()
    if app not in pol.allowed_apps:
        raise PortalError(f"{app or 'That app'} isn't available on this server", 403)
    extra = next((s for s in dep.extra_sites or [] if s["site_name"] == site), {})
    if app in (extra.get("apps") or []):
        raise PortalError(f"{app} is already on {site}", 409)
    entry = next((a for a in dep.apps or [] if a["name"] == app), {})
    raw = {"site": site, "app": app, "repo": entry.get("repo"), "branch": entry.get("branch")}
    return _start(db, user, pol, dep, "app_install", site, {k: v for k, v in raw.items() if v}, {"app": app})


def delete_site(db: Session, user: User, site: str, confirm: str) -> PortalRequest:
    _require_admin(user)
    pol, dep = _policy_of_site(db, user, site)
    problem = approver_problem(db, pol, dep)
    if problem:
        raise PortalError(problem, 409)
    if not pol.allow_site_delete:
        raise PortalError("Deleting websites isn't enabled for this server. Ask the team", 403)
    if site == dep.site_name:
        raise PortalError("The server's main website can't be deleted here", 403)
    if (confirm or "").strip().lower() != site:
        raise PortalError("Type the website's address exactly to confirm")
    return _start(db, user, pol, dep, "site_delete", site, {"site": site}, {})


def backup_now(db: Session, user: User, site: str) -> PortalRequest:
    _require_admin(user)
    pol, dep = _policy_of_site(db, user, site)
    problem = approver_problem(db, pol, dep)
    if problem:
        raise PortalError(problem, 409)
    return _start(db, user, pol, dep, "backup", site, {"site": site}, {})


def _start(db: Session, user: User, pol: LaunchPolicy, dep: Deployment, op: str, site: str, raw: dict, shown: dict,
           retried_from: PortalRequest | None = None, actor: User | None = None) -> PortalRequest:
    if _busy_site(db, dep, site):
        raise PortalError(f"Something is already in progress for {site}. Wait for it to finish", 409)
    req = PortalRequest(client_id=dep.client_id, deployment_id=dep.id, policy_id=pol.id, policy_revision=pol.revision,
                        op=op, site_name=site, params=shown, status="planning",
                        requested_by_id=(retried_from.requested_by_id if retried_from else user.id),
                        retried_from_id=retried_from.id if retried_from else None,
                        retried_by_id=actor.id if actor else None, email={})
    db.add(req)
    db.flush()
    try:
        plan = day2.create_plan(db, dep, actor or user, op, raw)
    except day2.Day2Error as exc:
        msg = str(exc)
        if "already running" in msg:
            raise PortalError("Another change is running on this server. Try again in a few minutes", 409) from None
        raise PortalError(msg) from None
    plan.params = {**(plan.params or {}), "portal_request_id": str(req.id)}
    req.plan_run_id = plan.id
    audit.record(db, AuditAction.PORTAL_REQUESTED, actor=actor or user, target_type="portal_request", target_id=str(req.id),
                 details={"op": op, "site_name": site, "deployment": str(dep.id), "policy": str(pol.id),
                          "policy_revision": pol.revision, **({"retry_of": str(retried_from.id)} if retried_from else {}),
                          **{k: v for k, v in shown.items() if k != "first_user"}})
    db.commit()
    try:
        day2.queue(db, plan)
    except day2.Day2Error:
        _fail(db, req, "We couldn't start this right now. Please try again in a few minutes", refused=True)
        db.commit()
    db.refresh(req)
    return req


# --------------------------------------------------------------------------- moving a request on (worker)


def _fail(db: Session, req: PortalRequest, message: str, refused: bool = False) -> None:
    req.status, req.message, req.finished_at = ("refused" if refused else "failed"), message, utcnow()
    audit.record(db, AuditAction.PORTAL_REFUSED if refused else AuditAction.PORTAL_FAILED, target_type="portal_request",
                 target_id=str(req.id), details={"op": req.op, "site_name": req.site_name, "message": message})


def _client_message(blockers: list[str], req: PortalRequest) -> tuple[str, bool]:
    """(message, the client can fix it) for a plan's blockers."""
    dns = [b for b in blockers if "resolve" in b]
    if dns and len(dns) == len(blockers):
        return f"{req.site_name} doesn't point to your server yet. Check its DNS record and try again", True
    if any("already" in b for b in blockers) and len(blockers) == 1:
        return blockers[0], True
    return "We couldn't prepare this change. Our team has been notified and will look into it", False


def after_run(db: Session, run: Run, first_user_key: str | None = None) -> None:
    """Called by day2.execute when a portal request's plan or change finishes."""
    rid = (run.params or {}).get("portal_request_id")
    req = db.get(PortalRequest, uuid.UUID(rid)) if rid else None
    if req is None or req.status not in ACTIVE:
        return
    dep = run.deployment
    if run.kind == RunKind.day2_plan:
        _after_plan(db, req, run, dep)
    else:
        _after_change(db, req, run, dep, first_user_key)
    db.commit()


def _after_plan(db: Session, req: PortalRequest, plan: Run, dep: Deployment) -> None:
    result = plan.result or {}
    if plan.status != RunStatus.succeeded:
        _fail(db, req, "We couldn't reach your server to prepare this. Our team has been notified")
        return
    if result.get("blockers"):
        msg, client_fix = _client_message(result["blockers"], req)
        _fail(db, req, msg, refused=client_fix)
        return
    pol = db.get(LaunchPolicy, req.policy_id) if req.policy_id else None
    problem = "The launch policy was removed" if pol is None else approver_problem(db, pol, dep)
    if problem:
        _fail(db, req, problem, refused=True)
        return
    if req.op == "site_add" and any(a not in pol.allowed_apps for a in req.params.get("apps") or []):
        _fail(db, req, "An app you chose is no longer available on this server", refused=True)
        return
    if req.op == "app_install" and req.params.get("app") not in pol.allowed_apps:
        _fail(db, req, "This app is no longer available on this server", refused=True)
        return
    free = result.get("disk_free_bytes")
    if req.op != "site_delete" and free and free < pol.min_free_disk_gb * 1024**3:
        _fail(db, req, "There isn't enough free space on your server for this. Our team has been notified")
        return
    approver = db.get(User, pol.approved_by_id)
    try:
        run = day2.approve(db, plan, approver, override_window=pol.run_anytime or req.op == "backup")
    except day2.Day2Error as exc:
        _fail(db, req, f"This couldn't start: {exc}", refused=True)
        return
    run.requested_by_id = req.requested_by_id
    run.approved_at = pol.approved_at
    run.params = {**(run.params or {}), "approval": {
        "via": "launch_policy", "policy_id": str(pol.id), "revision": pol.revision,
        "approved_by": approver.email, "approved_at": pol.approved_at.isoformat()}}
    req.run_id = run.id
    req.status = "waiting_window" if (run.params or {}).get("mw_waits") else "running"
    if req.status == "waiting_window":
        req.message = f"Scheduled for your maintenance window starting {run.params.get('mw_start')}"
    audit.record(db, AuditAction.PORTAL_STARTED, target_type="run", target_id=str(run.id),
                 details={"portal_request": str(req.id), "op": req.op, "site_name": req.site_name, "policy": str(pol.id),
                          "policy_revision": pol.revision, "approved_by": approver.email,
                          **{k: v for k, v in run.params.items() if k.startswith("mw_")}})
    db.commit()
    try:
        day2.queue(db, run)
    except day2.Day2Error:
        _fail(db, req, "We couldn't start this right now. Our team has been notified")


def _after_change(db: Session, req: PortalRequest, run: Run, dep: Deployment, key: str | None) -> None:
    if run.status == RunStatus.succeeded:
        req.status, req.finished_at = "succeeded", utcnow()
        req.message = {"site_add": f"{req.site_name} is ready", "app_install": f"{req.params.get('app')} was added",
                       "site_delete": f"{req.site_name} was deleted. A final backup is kept on the server",
                       "backup": "Backup taken. It's in the site's backups"}.get(req.op)
        if req.op == "site_add" and key and req.params.get("first_user"):
            req.email = send_set_password(db, req, dep, key)
        audit.record(db, AuditAction.PORTAL_COMPLETED, target_type="portal_request", target_id=str(req.id),
                     details={"op": req.op, "site_name": req.site_name, "run": str(run.id),
                              **({"email_sent": req.email.get("sent")} if req.email else {})})
        _close_retried(db, req)
        return
    rolled = (run.result or {}).get("rollback_ok")
    _fail(db, req, "Something went wrong" + (" and the change was undone" if rolled else "")
          + ". Our team has been notified and will fix it")


def _close_retried(db: Session, req: PortalRequest) -> None:
    prev = req.retried_from_id
    while prev:
        old = db.get(PortalRequest, prev)
        if old is None:
            break
        old.closed_at = old.closed_at or utcnow()
        prev = old.retried_from_id


def send_set_password(db: Session, req: PortalRequest, dep: Deployment, key: str) -> dict:
    """Email the first user their set-password link (SMTP from the alert notification settings)."""
    from app.services import notify  # noqa: PLC0415
    from app.services.masking import Masker  # noqa: PLC0415

    masker = Masker()
    masker.add(key)
    cfg = notify._cfg(db, dep.client_id, masker)  # noqa: SLF001
    first = req.params["first_user"]
    at = utcnow().isoformat()
    if not cfg["smtp_host"]:
        return {"sent": False, "detail": "No SMTP server is set up in Launchpad", "at": at}
    scheme = "https" if dep.ssl_enabled else "http"
    link = f"{scheme}://{req.site_name}/update-password?key={key}"
    body = "\n".join([
        f"Hello {first.get('first_name') or ''},".strip(), "",
        f"Your new website {req.site_name} is ready. Choose your password to sign in:", "", link, "",
        "The link works once. If it has expired, use \"Forgot password\" on the sign-in page.",
        "On your first sign-in the site asks a few setup questions (company, currency).", "",
        "This email was sent by Launchpad, 8848 Digital's platform, because your organisation launched this site.",
    ])
    try:
        notify._send_email({**cfg, "email_to": [first["email"]]}, f"Your new website {req.site_name} is ready", body)  # noqa: SLF001
        return {"sent": True, "detail": f"to {first['email']}", "at": at}
    except Exception as exc:  # noqa: BLE001 — the launch succeeded; the email failing is reported, not raised
        return {"sent": False, "detail": masker(f"{type(exc).__name__}: {exc}")[:300], "at": at}


# --------------------------------------------------------------------------- engineers: retry, close


def retry(db: Session, req: PortalRequest, user: User) -> PortalRequest:
    if req.status not in ("failed", "refused") or req.closed_at:
        raise PortalError("Only an open failed or refused request can be retried", 409)
    pol = db.get(LaunchPolicy, req.policy_id) if req.policy_id else None
    if pol is None:
        raise PortalError("The bench has no launch policy any more", 409)
    dep = db.get(Deployment, req.deployment_id)
    if req.op == "site_add":
        p = req.params
        raw = {"site_name": req.site_name, "apps": p.get("apps", []), "ssl": bool(dep.ssl_enabled), "first_user": p["first_user"]}
    elif req.op == "app_install":
        entry = next((a for a in dep.apps or [] if a["name"] == req.params.get("app")), {})
        raw = {k: v for k, v in {"site": req.site_name, "app": req.params.get("app"), "repo": entry.get("repo"),
                                 "branch": entry.get("branch")}.items() if v}
    else:
        raw = {"site": req.site_name}
    requester = db.get(User, req.requested_by_id) if req.requested_by_id else user
    new = _start(db, requester or user, pol, dep, req.op, req.site_name, raw, dict(req.params), retried_from=req, actor=user)
    audit.record(db, AuditAction.PORTAL_RETRIED, actor=user, target_type="portal_request", target_id=str(req.id),
                 details={"new_request": str(new.id), "op": req.op, "site_name": req.site_name})
    db.commit()
    return new


def close(db: Session, req: PortalRequest, user: User, note: str | None) -> PortalRequest:
    if req.status not in ("failed", "refused") or req.closed_at:
        raise PortalError("Only an open failed or refused request can be closed", 409)
    req.closed_at = utcnow()
    audit.record(db, AuditAction.PORTAL_CLOSED, actor=user, target_type="portal_request", target_id=str(req.id),
                 details={"op": req.op, "site_name": req.site_name, "note": (note or "")[:500]})
    return req


# --------------------------------------------------------------------------- what the client sees


def stage(db: Session, req: PortalRequest) -> int:
    """Index into STAGES for a launch's progress bar (other operations show a spinner)."""
    if req.status == "succeeded":
        return len(STAGES) - 1
    run = db.get(Run, req.run_id) if req.run_id else None
    if run is None or run.status in (RunStatus.pending, RunStatus.approved):
        return 0
    steps = {s.position: s for s in run.steps}
    if steps.get(4) and steps[4].status != RunStepStatus.pending:
        return 3
    if steps.get(3) and steps[3].status != RunStepStatus.pending:
        return 3
    change = steps.get(2)
    if change and change.status != RunStepStatus.pending:
        return 2 if "install the apps on the new site" in (change.log or "") else 1
    return 0


def request_out(db: Session, req: PortalRequest, staff: bool = False) -> dict:
    by = db.get(User, req.requested_by_id) if req.requested_by_id else None
    out = {"id": str(req.id), "op": req.op, "label": OPS.get(req.op, req.op), "site_name": req.site_name,
           "status": req.status, "message": req.message, "created_at": req.created_at, "finished_at": req.finished_at,
           "requested_by": by.full_name if by else None, "apps": req.params.get("apps"), "app": req.params.get("app"),
           "stage": stage(db, req), "stages": STAGES if req.op == "site_add" else None,
           "email": {"sent": req.email.get("sent")} if req.email else None,
           "retried": bool(req.retried_from_id), "closed": bool(req.closed_at)}
    if staff:
        out.update(plan_run_id=str(req.plan_run_id) if req.plan_run_id else None,
                   run_id=str(req.run_id) if req.run_id else None, deployment_id=str(req.deployment_id),
                   email=req.email or None, requested_by_email=by.email if by else None,
                   policy_revision=req.policy_revision, first_user=(req.params.get("first_user") or {}).get("email"))
    return out


def _uptime(db: Session, dep_id, site: str, today: date) -> dict:
    rows = db.scalars(select(SiteUptime).where(SiteUptime.deployment_id == dep_id, SiteUptime.site_name == site,
                                               SiteUptime.day > today - timedelta(days=30))).all()
    checks, ok = sum(r.checks for r in rows), sum(r.ok for r in rows)
    last = max((r for r in rows if r.last_checked_at), key=lambda r: r.last_checked_at, default=None)
    status = "unknown" if last is None else ("up" if last.last_ok else "down")
    return {"status": status, "checked_at": last.last_checked_at if last else None,
            "uptime_30d": round(100.0 * ok / checks, 2) if checks else None}


def _last_backup(db: Session, fs: FrappeSite | None) -> dict | None:
    if fs is None:
        return None
    b = db.scalar(select(FrappeBackup).where(FrappeBackup.site_id == fs.id, FrappeBackup.kind == "database",
                                             FrappeBackup.integrity != "failed").order_by(FrappeBackup.taken_at.desc()).limit(1))
    return {"at": b.taken_at, "bytes": b.bytes, "offsite": b.offsite} if b else None


def dashboard(db: Session, user: User, now: datetime | None = None) -> dict:
    """The client's sites, quotas and recent requests. Nothing about servers beyond a name and disk use."""
    now = now or utcnow()
    client = db.get(Client, user.client_id)
    pols = {d.id: p for p, d in policies(db, client.id)}
    deps = db.scalars(select(Deployment).where(Deployment.client_id == client.id, Deployment.kind == "install")
                      .order_by(Deployment.created_at)).all()
    fsites = {(s.deployment_id, s.site_name): s for s in db.scalars(select(FrappeSite).where(
        FrappeSite.deployment_id.in_([d.id for d in deps])))} if deps else {}
    certs = {c.deployment_id: c for c in db.scalars(select(SiteCertificate))}
    active = {(r.deployment_id, r.site_name): r for r in db.scalars(select(PortalRequest).where(
        PortalRequest.client_id == client.id, PortalRequest.status.in_(ACTIVE)))}
    sites, benches = [], []
    for dep in deps:
        if not installed(db, dep):
            continue
        pol = pols.get(dep.id)
        bench_label = pol.label if pol else dep.name
        for name in day2.sites(dep):
            extra = next((s for s in dep.extra_sites or [] if s["site_name"] == name), None)
            fs = fsites.get((dep.id, name))
            if extra is None:
                c = certs.get(dep.id)
                ssl = {"days_left": c.days_left, "error": bool(c.error)} if c and dep.ssl_enabled else None
                apps = [a["name"] for a in dep.apps or []]
                https = dep.ssl_enabled
            else:
                cert = extra.get("cert") or {}
                ssl = {"days_left": cert.get("days_left"), "error": bool(cert.get("error"))} if extra.get("ssl") and cert else None
                apps = list(extra.get("apps") or [])
                https = bool(extra.get("ssl"))
            versions = {a.get("app"): a.get("version") for a in (fs.apps if fs else []) or []}
            addable = [a for a in pol.allowed_apps if a not in apps] if pol and pol.allow_app_install and extra else []
            pending = active.get((dep.id, name))
            sites.append({
                "site_name": name, "url": f"{'https' if https else 'http'}://{name}", "bench": bench_label,
                "policy_id": str(pol.id) if pol else None, "main": extra is None,
                "apps": [{"app": "frappe", "version": versions.get("frappe")}]
                        + [{"app": a, "version": versions.get(a)} for a in apps],
                "ssl": ssl, "backup": _last_backup(db, fs), "usage": (fs.usage if fs else None) or None,
                **_uptime(db, dep.id, name, now.date()),
                "can_backup": pol is not None, "can_delete": bool(pol and pol.allow_site_delete and extra),
                "addable_apps": addable, "backups_url": f"{'https' if https else 'http'}://{name}/app/backups",
                "pending": request_out(db, pending) if pending else None,
                "launched_at": (extra or {}).get("created_at"),
            })
        if pol:
            benches.append(_bench_out(db, pol, dep))
    reqs = db.scalars(select(PortalRequest).where(PortalRequest.client_id == client.id)
                      .order_by(PortalRequest.created_at.desc()).limit(20)).all()
    return {"client": {"id": str(client.id), "name": client.name}, "role": user.role.value, "sites": sites,
            "benches": benches, "requests": [request_out(db, r) for r in reqs]}


def _bench_out(db: Session, pol: LaunchPolicy, dep: Deployment) -> dict:
    primary = next((s for s in dep.servers if "db" not in (s.roles or [])), dep.servers[0] if dep.servers else None)
    m = db.scalar(select(MetricSample).where(MetricSample.server_id == primary.id).order_by(MetricSample.collected_at.desc())
                  .limit(1)) if primary else None
    return {"policy_id": str(pol.id), "label": pol.label, "sites_used": sites_used(db, pol, dep), "max_sites": pol.max_sites,
            "allowed_apps": pol.allowed_apps,
            "app_titles": {a: standards.KNOWN_APPS.get(a, {}).get("label", a) for a in pol.allowed_apps},
            "parent_domains": [p for p in pol.parent_domains if (pol.dns_check or {}).get(p, {}).get("ok", True)],
            "allow_custom_domains": pol.allow_custom_domains, "entry_ips": entry_ips(dep) if pol.allow_custom_domains else [],
            "allow_app_install": pol.allow_app_install, "allow_site_delete": pol.allow_site_delete,
            "production": deploy.requires_admin(dep), "waits_for_window": deploy.requires_admin(dep) and not pol.run_anytime
            and bool(dep.client.maintenance_windows),
            "disk": {"used_pct": m.disk_used_pct, "total_gb": m.disk_total_gb} if m and m.disk_used_pct is not None else None,
            "available": approver_problem(db, pol, dep) is None, "problem": approver_problem(db, pol, dep)}


# --------------------------------------------------------------------------- client users (invited by client admins)


def client_users(db: Session, client_id: uuid.UUID) -> list[User]:
    return list(db.scalars(select(User).where(User.client_id == client_id).order_by(User.created_at)))


# --------------------------------------------------------------------------- uptime checks (beat, every 5 minutes)


def _ping(url: str) -> tuple[bool, str | None]:
    try:
        r = httpx.get(url, timeout=10, follow_redirects=True, headers={"User-Agent": "Launchpad uptime check"})
        return (r.status_code == 200, None if r.status_code == 200 else f"HTTP {r.status_code}")
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:200]}"


def check_uptime(db: Session, probe=None, now: datetime | None = None) -> int:
    """GET /api/method/ping on every site of every finished Launchpad install; count per day."""
    now = now or utcnow()
    probe = probe or _ping
    n = 0
    deps = db.scalars(select(Deployment).where(Deployment.kind == "install")).all()
    for dep in deps:
        if not installed(db, dep):
            continue
        for name in day2.sites(dep):
            extra = next((s for s in dep.extra_sites or [] if s["site_name"] == name), None)
            https = bool(extra.get("ssl")) if extra else bool(dep.ssl_enabled)
            ok, err = probe(f"{'https' if https else 'http'}://{name}/api/method/ping")
            row = db.scalar(select(SiteUptime).where(SiteUptime.deployment_id == dep.id, SiteUptime.site_name == name,
                                                     SiteUptime.day == now.date()))
            if row is None:
                row = SiteUptime(deployment_id=dep.id, site_name=name, day=now.date(), checks=0, ok=0)
                db.add(row)
            row.checks += 1
            row.ok += int(ok)
            row.last_ok, row.last_checked_at, row.last_error = ok, now, err
            n += 1
    old = now.date() - timedelta(days=90)
    for row in db.scalars(select(SiteUptime).where(SiteUptime.day < old)):
        db.delete(row)
    return n


# --------------------------------------------------------------------------- incidents (alerts rule portal_request)


def findings(db: Session) -> list:
    """Open failed requests raise an incident each; closed or successfully retried ones resolve it."""
    from app.models.alerting import Incident  # noqa: PLC0415
    from app.services.alerts import CRITICAL, Finding  # noqa: PLC0415

    out, firing = [], set()
    for req in db.scalars(select(PortalRequest).where(PortalRequest.status == "failed", PortalRequest.closed_at.is_(None))):
        fp = f"portal_request:request:{req.id}"
        firing.add(fp)
        by = db.get(User, req.requested_by_id) if req.requested_by_id else None
        out.append(Finding(fingerprint=fp, rule="portal_request", state="firing", severity=CRITICAL, target=req.site_name,
                           client_id=req.client_id, deployment_id=req.deployment_id,
                           title=f"Client portal: {OPS.get(req.op, req.op).lower()} failed for {req.site_name}",
                           detail=f"Requested by {by.email if by else 'a client user'}. Client was told: {req.message} "
                                  f"Open the deployment's Client portal card to see the run, then Retry or Close.",
                           evidence={"portal_request": str(req.id), "plan_run": str(req.plan_run_id) if req.plan_run_id else None,
                                     "run": str(req.run_id) if req.run_id else None}))
    for inc in db.scalars(select(Incident).where(Incident.rule == "portal_request", Incident.status != "resolved")):
        if inc.fingerprint not in firing:
            out.append(Finding(fingerprint=inc.fingerprint, rule="portal_request", state="ok", target=inc.target,
                               client_id=inc.client_id, title="Retried successfully or closed"))
    return out
