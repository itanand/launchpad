"""DevSecOps code checks (Phase 20D, D30/D32). Findings never block anything; they are stored, shown and scored.

Where checks run:
- hosted apps: on the hosting server, in the deploy (roles/hosting_app/tasks/checks.yml and image_checks.yml), with
  pinned scanner images. Results arrive as the "Launchpad code checks" / "Launchpad image checks" task output;
- custom Frappe apps (decided with the user 2026-11-27): on the Launchpad worker, in a temporary shallow clone that
  is deleted right after, with the pinned binaries of the backend image (gitleaks, bandit, trivy);
- generated Terraform: on the worker, `trivy config` of the rendered project before `terraform plan`;
- passive DAST: the hosting app's `dast` action (OWASP ZAP baseline) on the hosting server.

One report normaliser (ansible/roles/hosting_app/files/lp_code_checks.py) is used everywhere, so the findings look
the same and a found secret is never more than file + line.
"""

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import CodeCheck, FindingSuppression, User
from app.models.base import utcnow
from app.core import standards
from app.services import audit, secrets
from app.services.audit import AuditAction
from app.services.masking import Masker

SEVERITIES = ("critical", "high", "medium", "low", "info")
PENALTY = {"critical": 20, "high": 8, "medium": 2, "low": 0.5, "info": 0}
KIND_LABELS = {"code": "Code checks", "image": "Image scan", "frappe_app": "Custom Frappe app", "iac": "Terraform checks",
               "dast": "Passive DAST (ZAP)"}
STATUS_TOKEN_SECRET = "git_status_token"
STATUS_CONTEXT = "launchpad/code-checks"
CLONE_TIMEOUT = 300
MAX_REPO_MB = 500
Runner = Callable[[list[str], Path, dict, int], tuple[int, str]]


class CodeCheckError(Exception):
    pass


# --------------------------------------------------------------------------- settings and the normaliser


def shield_cfg() -> dict:
    return standards._versions_file().get("shield", {})  # noqa: SLF001


def scanner_images() -> dict:
    return dict(shield_cfg().get("scanners", {}))


@lru_cache(maxsize=1)
def normaliser():
    path = get_settings().ansible_dir / "roles" / "hosting_app" / "files" / "lp_code_checks.py"
    spec = importlib.util.spec_from_file_location("lp_code_checks", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hosting_vars(app) -> dict:
    """lp_checks for the hosting_app role."""
    cfg = shield_cfg()
    rules = list(cfg.get("semgrep_rules", ["p/default"]))
    if app.platform == "python":
        rules += list(cfg.get("semgrep_python_rules", []))
    images = scanner_images()
    return {"enabled": bool(get_settings().shield_code_checks and app.code_checks),
            "images": {k: images[k] for k in ("gitleaks", "semgrep", "trivy", "hadolint", "syft") if k in images},
            "zap": images.get("zap"), "semgrep_rules": rules, "timeout": int(cfg.get("timeout_seconds", 900)),
            "dockerfile": app.platform == "dockerfile"}


def app_key(app_id, kind: str) -> str:
    return f"app:{app_id}:{kind}"


def repo_key(deployment_id, repo: str) -> str:
    return f"frappe:{deployment_id}:{hashlib.sha256(repo.encode()).hexdigest()[:12]}"


# --------------------------------------------------------------------------- storing and reading


def _mask(v, masker: Masker | None):
    if masker is None:
        return v
    if isinstance(v, str):
        return masker(v)
    if isinstance(v, dict):
        return {k: _mask(x, masker) for k, x in v.items()}
    if isinstance(v, list):
        return [_mask(x, masker) for x in v]
    return v


def store(db: Session, *, client_id, kind: str, subject: str, subject_key: str, result: dict | None,
          masker: Masker | None = None, **links) -> CodeCheck:
    result = result or {"error": "The checks produced no report"}
    check = CodeCheck(client_id=client_id, kind=kind, subject=subject[:500], subject_key=subject_key,
                      findings=_mask(list(result.get("findings") or []), masker), tools=dict(result.get("tools") or {}),
                      sbom=result.get("sbom"), error=_mask(result.get("error"), masker), **links)
    check.status = "error" if check.error and not check.findings else "done"
    db.add(check)
    db.flush()
    return check


def suppressed(db: Session, client_id, subject_key: str | None = None) -> dict[str, FindingSuppression]:
    q = select(FindingSuppression).where(FindingSuppression.client_id == client_id, FindingSuppression.expires_at > utcnow())
    if subject_key:
        q = q.where(or_(FindingSuppression.subject_key.is_(None), FindingSuppression.subject_key == subject_key))
    return {s.fingerprint: s for s in db.scalars(q)}


def summarize(findings: list[dict], hidden: dict | set = ()) -> dict:
    live = [f for f in findings if f.get("fingerprint") not in hidden]
    out = {s: sum(1 for f in live if f.get("severity") == s) for s in SEVERITIES}
    penalty = sum(PENALTY.get(f.get("severity"), 0) for f in live)
    return {**out, "total": len(live), "suppressed": len(findings) - len(live), "score": max(0, round(100 - penalty))}


def check_out(db: Session, c: CodeCheck, detail: bool = False) -> dict:
    sup = suppressed(db, c.client_id, c.subject_key)
    out = {"id": str(c.id), "client_id": str(c.client_id), "kind": c.kind, "kind_label": KIND_LABELS.get(c.kind, c.kind),
           "subject": c.subject, "subject_key": c.subject_key, "created_at": c.created_at.isoformat(), "status": c.status,
           "commit_sha": c.commit_sha, "app_id": str(c.app_id) if c.app_id else None,
           "release_id": str(c.release_id) if c.release_id else None,
           "deployment_id": str(c.deployment_id) if c.deployment_id else None, "run_id": str(c.run_id) if c.run_id else None,
           "infra_run_id": str(c.infra_run_id) if c.infra_run_id else None, "tools": c.tools or {}, "error": c.error,
           "summary": summarize(c.findings or [], sup), "sbom_components": len(c.sbom) if c.sbom is not None else None}
    if detail:
        out["findings"] = [{**f, "suppressed": f.get("fingerprint") in sup,
                            "suppression": ({"reason": sup[f["fingerprint"]].reason,
                                             "expires_at": sup[f["fingerprint"]].expires_at.isoformat(),
                                             "id": str(sup[f["fingerprint"]].id)} if f.get("fingerprint") in sup else None)}
                           for f in (c.findings or [])]
    return out


def latest(db: Session, client_id=None, limit: int = 3000) -> list[CodeCheck]:
    """The newest check per subject (what's checked now), newest first."""
    q = select(CodeCheck).order_by(CodeCheck.created_at.desc()).limit(limit)
    if client_id:
        q = q.where(CodeCheck.client_id == client_id)
    seen, out = set(), []
    for c in db.scalars(q):
        if c.subject_key not in seen:
            seen.add(c.subject_key)
            out.append(c)
    return out


def suppress(db: Session, check: CodeCheck, fingerprint: str, reason: str, days: int, user: User, all_subjects: bool,
             request=None) -> FindingSuppression:
    f = next((x for x in check.findings or [] if x.get("fingerprint") == fingerprint), None)
    if f is None:
        raise CodeCheckError("That finding isn't in this check")
    if len((reason or "").strip()) < 5:
        raise CodeCheckError("Give the reason (at least a few words): it shows next to the finding and in the audit log")
    if not 1 <= days <= 365:
        raise CodeCheckError("A suppression lasts 1 to 365 days")
    if f.get("severity") == "critical" and user.role.value != "admin":
        raise CodeCheckError("Only an admin can suppress a critical finding")
    s = FindingSuppression(client_id=check.client_id, subject_key=None if all_subjects else check.subject_key,
                           fingerprint=fingerprint, title=str(f.get("title") or "")[:500], reason=reason.strip()[:1000],
                           expires_at=utcnow() + timedelta(days=days), created_by_id=user.id)
    db.add(s)
    db.flush()
    audit.record(db, AuditAction.SHIELD_FINDING_SUPPRESSED, actor=user, target_type="code_check", target_id=str(check.id),
                 details={"fingerprint": fingerprint, "title": s.title, "severity": f.get("severity"), "reason": s.reason,
                          "days": days, "scope": "client" if all_subjects else check.subject}, request=request)
    return s


def cyclonedx(check: CodeCheck) -> dict:
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"timestamp": check.created_at.isoformat(), "component": {"type": "container", "name": check.subject},
                         "tools": [{"name": "syft"}, {"name": "Launchpad"}]},
            "components": [{k: v for k, v in c.items() if v} for c in check.sbom or []]}


# --------------------------------------------------------------------------- hosted apps (results from the deploy)


def store_hosting(db: Session, run, app, release, checks: dict, masker: Masker) -> list[CodeCheck]:
    out = []
    label = f"{app.name} @ {release.branch if release else app.branch}"
    links = {"app_id": app.id, "release_id": release.id if release else None, "run_id": run.id,
             "deployment_id": app.deployment_id, "commit_sha": release.commit_sha if release else None}
    for kind in ("code", "image", "dast"):
        if kind in checks:
            out.append(store(db, client_id=app.client_id, kind=kind, subject=label if kind != "dast" else f"{app.name} ({checks.get('url', '')})",
                             subject_key=app_key(app.id, kind), result=checks[kind], masker=masker, **links))
    return out


def dast_url(app) -> str | None:
    domains = list(app.domains or [])
    return f"https://{domains[0]}" if domains else None


def post_commit_status(db: Session, app, sha: str | None, summary: dict, client: httpx.Client | None = None) -> str:
    """Report the checks to GitHub/GitLab as a commit status (red on a critical finding, green otherwise). Needs the
    client's status token. Never raises: the result is a short text for the run log."""
    if not sha:
        return "no commit to report on"
    s = db.scalars(select(_secret_model()).where(_secret_model().client_id == app.client_id,
                                                 _secret_model().name == STATUS_TOKEN_SECRET)).first()
    if s is None:
        return "no status token for this client"
    m = re.match(r"^(?:https://|git@)([^/:]+)[/:](.+?)(?:\.git)?/?$", app.repo_url or "")
    if not m:
        return "repository URL not recognised"
    host, path = m.group(1).lower(), m.group(2)
    token = secrets.read(db, s, purpose=f"commit status for {app.name}")
    failing = summary.get("critical", 0) > 0
    desc = (f"{summary.get('critical', 0)} critical, {summary.get('high', 0)} high, {summary.get('medium', 0)} medium"
            " (deploys are never blocked)")[:140]
    from app.services.monitoring import public_url  # noqa: PLC0415

    target = f"{public_url()}/hosting/apps/{app.id}" if public_url() else None
    own = client is None
    client = client or httpx.Client(timeout=15)
    try:
        if host == "github.com":
            r = client.post(f"https://api.github.com/repos/{path}/statuses/{sha}",
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                            json={"state": "failure" if failing else "success", "context": STATUS_CONTEXT,
                                  "description": desc, **({"target_url": target} if target else {})})
        else:
            r = client.post(f"https://{host}/api/v4/projects/{quote(path, safe='')}/statuses/{sha}",
                            headers={"PRIVATE-TOKEN": token},
                            params={"state": "failed" if failing else "success", "name": STATUS_CONTEXT,
                                    "description": desc, **({"target_url": target} if target else {})})
        return f"commit status {'failure' if failing else 'success'} sent ({r.status_code})" if r.status_code < 300 \
            else f"commit status refused ({r.status_code})"
    except httpx.HTTPError as exc:
        return f"commit status not sent ({exc.__class__.__name__})"
    finally:
        del token
        if own:
            client.close()


def _secret_model():
    from app.models import Secret  # noqa: PLC0415

    return Secret


# --------------------------------------------------------------------------- worker-run checks


def subprocess_runner(argv: list[str], cwd: Path, env: dict, timeout: int) -> tuple[int, str]:
    try:
        res = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        return res.returncode, (res.stdout + res.stderr)[-2000:]
    except FileNotFoundError:
        return 127, f"{argv[0]} is not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]} timed out after {timeout} s"


def _env(home: Path) -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(home), "GIT_TERMINAL_PROMPT": "0",
            "TRIVY_CACHE_DIR": "/var/cache/trivy", "TRIVY_NO_PROGRESS": "true"}


def _dir_mb(path: Path) -> float:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 1e6


def _scan(tools: list[tuple[str, list[str]]], cwd: Path, env: dict, runner: Runner, timeout: int) -> dict:
    states = {}
    for name, argv in tools:
        rc, out = runner(argv, cwd, env, timeout)
        states[name] = "ok" if rc in (0, 1) else f"error: {out.strip().splitlines()[-1][:200] if out.strip() else rc}"
    return states


def check_repo(db: Session, *, client_id, deployment_id, app_name: str, repo: str, branch: str, run_id=None,
               runner: Runner = subprocess_runner) -> CodeCheck:
    """Shallow-clone a custom Frappe app on the worker, run gitleaks, bandit and trivy fs, store the findings, delete
    the clone. A private repo needs the client's deploy key (the same one App hosting uses)."""
    st = get_settings()
    masker = Masker()
    tmp = Path(tempfile.mkdtemp(prefix="lp-cc-"))
    src, out, home = tmp / "src", tmp / "out", tmp / "home"
    out.mkdir()
    home.mkdir()
    env = _env(home)
    subject = f"{app_name} ({repo} @ {branch})"
    result: dict = {}
    sha = None
    try:
        if not re.match(r"^(https://[\w.-]+/[\w./-]+|git@[\w.-]+:[\w./-]+)$", repo or ""):
            raise CodeCheckError("The repository must be an https:// or git@host:org/repo URL")
        if not re.match(r"^[\w./-]{1,255}$", branch or "") or branch.startswith("-"):
            raise CodeCheckError("Branch name not allowed")
        if repo.startswith("git@"):
            key = db.scalars(select(_secret_model()).where(_secret_model().client_id == client_id,
                                                           _secret_model().name == "git_deploy_key")).first()
            if key is None:
                raise CodeCheckError("This repository needs the client's deploy key (App hosting: create it and add it to the repo)")
            kf = home / "key"
            value = secrets.read(db, key, purpose=f"code check of {app_name}")
            masker.add(value)
            kf.write_text(value + "\n", encoding="utf-8")
            kf.chmod(0o600)
            del value
            env["GIT_SSH_COMMAND"] = (f"ssh -i {kf} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new "
                                      f"-o UserKnownHostsFile={home / 'known_hosts'}")
        rc, text = runner([st.git_binary, "clone", "--depth=1", "--single-branch", "--no-tags", f"--branch={branch}", "--",
                           repo, str(src)], tmp, env, CLONE_TIMEOUT)
        if rc != 0:
            raise CodeCheckError(f"Couldn't clone {repo} @ {branch}: {masker(text.strip().splitlines()[-1] if text.strip() else str(rc))[:300]}")
        rc, text = runner([st.git_binary, "-C", str(src), "rev-parse", "HEAD"], tmp, env, 30)
        sha = text.strip().splitlines()[0][:64] if rc == 0 and text.strip() else None
        if _dir_mb(src) > MAX_REPO_MB:
            raise CodeCheckError(f"The repository is over {MAX_REPO_MB} MB; not scanned")
        timeout = int(shield_cfg().get("timeout_seconds", 900))
        tools = _scan([
            ("gitleaks", [st.gitleaks_binary, "dir", str(src), "--redact", "--no-banner", "--exit-code=0",
                          "--report-format=json", f"--report-path={out / 'gitleaks.json'}"]),
            ("bandit", [st.bandit_binary, "-r", str(src), "-f", "json", "-o", str(out / "bandit.json"), "-q",
                        "--exit-zero", "-x", ",".join(str(src / d) for d in ("node_modules", ".git"))]),
            ("trivy_fs", [st.trivy_binary, "fs", "--scanners=vuln", "--format=json", f"--output={out / 'trivy-fs.json'}",
                          "--quiet", str(src)]),
        ], tmp, env, runner, timeout)
        result = normaliser().normalise("frappe", str(out), strip=str(src) + os.sep)
        result["tools"] = {k: (tools.get(k) if tools.get(k, "ok") != "ok" else v) for k, v in result["tools"].items()}
    except CodeCheckError as exc:
        result = {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a check must never take the worker down
        result = {"error": f"The checks failed: {exc.__class__.__name__}"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check = store(db, client_id=client_id, kind="frappe_app", subject=subject, subject_key=repo_key(deployment_id, repo),
                  result=result, masker=masker, deployment_id=deployment_id, run_id=run_id, commit_sha=sha)
    db.commit()
    return check


def custom_apps(apps: list[dict] | None) -> list[dict]:
    return [a for a in apps or [] if a.get("repo") and str(a.get("repo")).startswith(("https://", "git@"))
            and "github.com/frappe/" not in str(a.get("repo"))]


def queue_custom_apps(db: Session, dep, apps: list[dict], user: User | None, run_id=None, request=None) -> int:
    """Queue a worker check per custom app about to be installed or updated. Never raises."""
    if not get_settings().shield_code_checks:
        return 0
    from app.workers import tasks  # noqa: PLC0415

    n = 0
    for a in custom_apps(apps):
        try:
            tasks.enqueue_code_check_repo(str(dep.client_id), str(dep.id), str(a.get("name") or "custom app"),
                                          str(a["repo"]), str(a.get("branch") or "main"), str(run_id) if run_id else None)
            audit.record(db, AuditAction.SHIELD_CODE_CHECK_STARTED, actor=user, target_type="deployment",
                         target_id=str(dep.id), details={"app": a.get("name"), "repo": a["repo"], "branch": a.get("branch")},
                         request=request)
            n += 1
        except Exception:  # noqa: BLE001 - no queue: the install goes on, the check is simply missing
            continue
    return n


def check_terraform(db: Session, run, stack, workdir: Path, runner: Runner = subprocess_runner) -> CodeCheck:
    """`trivy config` of the rendered Terraform project (before plan). Never raises."""
    out = Path(tempfile.mkdtemp(prefix="lp-iac-"))
    try:
        rc, text = runner([get_settings().trivy_binary, "config", "--format=json", f"--output={out / 'trivy-config.json'}",
                           "--quiet", str(workdir)], workdir, _env(workdir / ".home"), int(shield_cfg().get("timeout_seconds", 900)))
        result = normaliser().normalise("iac", str(out), strip=str(workdir) + os.sep)
        if rc not in (0, 1):
            result.setdefault("error", f"trivy config failed: {text.strip().splitlines()[-1][:200] if text.strip() else rc}")
    except Exception as exc:  # noqa: BLE001
        result = {"error": f"The checks failed: {exc.__class__.__name__}"}
    finally:
        shutil.rmtree(out, ignore_errors=True)
    return store(db, client_id=stack.client_id, kind="iac", subject=f"Terraform: {stack.name}",
                 subject_key=f"iac:{stack.id}", result=result, infra_run_id=run.id)


def new_id(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))
