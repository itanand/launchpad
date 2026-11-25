"""Handover report (flow step 7): what was installed, where, how it was verified, and how to
operate it. Rendered as JSON (UI), Markdown and PDF from one document structure.

Credentials are *referenced* (name, where stored, how to retrieve), never printed.
"""

import base64
import hashlib
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.models import Deployment, Run, RunKind, RunStatus, Secret, SecretKind, User
from app.models.base import utcnow
from app.services import deploy
from app.services.inventory import TIER_LAYOUTS

SECRET_LABELS = {
    SecretKind.db_root_password: "MariaDB root password",
    SecretKind.admin_password: "Site Administrator password",
    SecretKind.s3_access_key: "Backup S3 access key ID",
    SecretKind.s3_secret_key: "Backup S3 secret access key",
    SecretKind.ssh_private_key: "Launchpad SSH private key (client-wide)",
}


class ReportUnavailable(Exception):
    pass


def _latest(db: Session, dep: Deployment, kind: RunKind, status: RunStatus | None = None) -> Run | None:
    q = select(Run).where(Run.deployment_id == dep.id, Run.kind == kind)
    if status:
        q = q.where(Run.status == status)
    return db.scalar(q.order_by(Run.created_at.desc()))


def _name(db: Session, user_id) -> str | None:
    u = db.get(User, user_id) if user_id else None
    return u.full_name if u else None


def _fmt(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "-"


def ssh_fingerprint(public_key: str | None) -> str | None:
    """OpenSSH-style SHA256 fingerprint of a public key line."""
    if not public_key:
        return None
    try:
        blob = base64.b64decode(public_key.split()[1])
    except (IndexError, ValueError):
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def build(db: Session, dep: Deployment) -> dict:
    """Structured report. Raises ReportUnavailable until an install has succeeded."""
    install = _latest(db, dep, RunKind.execute, RunStatus.succeeded)
    if install is None:
        raise ReportUnavailable("No successful install yet. The report is available after the install succeeds.")
    verification = _latest(db, dep, RunKind.verify)
    client = dep.client
    scheme = "https" if dep.ssl_enabled else "http"
    common = standards.versions_common()
    bench_path = f"/home/{common.get('frappe_user', 'frappe')}/{common.get('bench_dir', 'frappe-bench')}"
    backup = deploy.backup_vars(dep)
    primary = (deploy.app_servers(dep) or [None])[0]

    secrets_rows = db.scalars(
        select(Secret).where((Secret.deployment_id == dep.id) | ((Secret.client_id == dep.client_id) & Secret.deployment_id.is_(None)))
    ).all()
    credentials = []
    for s in sorted(secrets_rows, key=lambda x: (x.deployment_id is None, x.kind.value)):
        how = (f"python -m app.cli reveal-secret {dep.site_name} {s.name} <your-name>"
               if s.deployment_id else "Never revealed. Rotate it from the client page if it may be compromised.")
        credentials.append({
            "label": SECRET_LABELS.get(s.kind, s.name), "name": s.name, "kind": s.kind.value,
            "stored": "Launchpad, encrypted at rest (Fernet)", "since": _fmt(s.rotated_at or s.created_at),
            "retrieve": how,
        })

    ver = None
    if verification:
        ver = {
            "run_id": str(verification.id), "status": verification.status.value, "finished_at": _fmt(verification.finished_at),
            "summary": (verification.result or {}).get("summary"),
            "groups": (verification.result or {}).get("servers", []),
        }

    history = db.scalars(select(Run).where(Run.deployment_id == dep.id).order_by(Run.created_at.desc()).limit(15)).all()
    installed = (install.result or {}).get("installed", {})
    freq = {"daily": "Daily", "twice_daily": "Twice a day", "weekly": "Weekly (Sunday)"}.get(backup["frequency"], backup["frequency"])

    return {
        "generated_at": _fmt(utcnow()),
        "client": {"name": client.name, "code": client.code, "contact": client.contact_name, "email": client.contact_email},
        "deployment": {
            "id": str(dep.id), "name": dep.name, "site_name": dep.site_name, "url": f"{scheme}://{dep.site_name}",
            "frappe_version": dep.frappe_version, "tier": dep.tier, "layout": TIER_LAYOUTS[dep.tier],
            "apps": [a["name"] + (f" ({a['branch']})" if a.get("branch") else "") for a in deploy.ordered_apps(list(dep.apps))],
            "ssl": "Let's Encrypt (auto-renewed by certbot)" if dep.ssl_enabled else "Off (HTTP only)",
            "production": deploy.requires_admin(dep),
        },
        "servers": [
            {"hostname": s.hostname, "roles": ", ".join(s.roles), "public_ip": s.public_ip or "-", "private_ip": s.private_ip or "-",
             "ssh": f"{s.ssh_user}@{s.public_ip or s.private_ip}:{s.ssh_port}", "environment": s.environment.value,
             "os": f"{s.os_name or ''} {s.os_version or ''}".strip() or "-",
             "size": f"{s.vcpu} vCPU / {s.ram_gb} GB RAM / {s.disk_gb} GB disk",
             "primary_app": primary is not None and s.id == primary.id and dep.tier == 3}
            for s in sorted(dep.servers, key=lambda x: x.hostname)
        ],
        "install": {
            "run_id": str(install.id), "requested_by": _name(db, install.requested_by_id),
            "approved_by": _name(db, install.approved_by_id), "approved_at": _fmt(install.approved_at),
            "plan_run_id": str(install.plan_run_id) if install.plan_run_id else None,
            "resumed_from_run_id": str(install.resumed_from_run_id) if install.resumed_from_run_id else None,
            "started_at": _fmt(install.started_at), "finished_at": _fmt(install.finished_at),
            "summary": (install.result or {}).get("summary"), "installed": installed,
        },
        "verification": ver,
        "backups": {
            "enabled": backup["enabled"],
            "schedule": f"{freq} at {backup['hour']:02d}:{backup['minute']:02d} server time" if backup["enabled"] else "Off",
            "local": f"{bench_path}/sites/{dep.site_name}/private/backups (kept {backup['local_retention_days']} days)",
            "s3": (f"s3://{backup['s3_bucket']}/{backup['s3_prefix']}/ (kept {backup['retention_days']} days)"
                   if backup["s3_bucket"] else "Not configured: backups stay on the server only"),
            "manual": "sudo -u frappe /usr/local/bin/lp-backup",
        },
        "monitoring": {
            "node_exporter": f"node_exporter {common.get('monitoring', {}).get('node_exporter_version', '')} on every server, port "
                             f"{common.get('monitoring', {}).get('node_exporter_port', 9100)}",
            "history": f"sysstat keeps {common.get('monitoring', {}).get('sysstat_history_days', 28)} days of CPU, memory, disk "
                       "and network history (sar)",
        },
        "access": {
            "ssh_key": f"Launchpad key launchpad-{client.code}" + (f" ({ssh_fingerprint(client.ssh_public_key)})" if client.ssh_public_key else ""),
            "frappe_user": common.get("frappe_user", "frappe"), "bench_path": bench_path,
            "admin_login": f"Administrator at {scheme}://{dep.site_name}/login",
        },
        "credentials": credentials,
        "operations": [
            ("Restart the site", "sudo supervisorctl restart all"),
            ("Process status", "sudo supervisorctl status"),
            ("Application logs", f"{bench_path}/logs/"),
            ("Run a backup now", "sudo -u frappe /usr/local/bin/lp-backup"),
            ("Backup status", "/home/frappe/.launchpad/last_backup.json"),
            ("Renew SSL (normally automatic)", "sudo certbot renew"),
            ("Bench console", f"cd {bench_path} && sudo -u frappe bench --site {dep.site_name} console"),
        ],
        "migrations": _migrations(db, dep),
        "history": [
            {"kind": r.kind.value, "status": r.status.value, "created_at": _fmt(r.created_at), "by": _name(db, r.approved_by_id or r.requested_by_id)}
            for r in history
        ],
    }


def _migrations(db: Session, dep: Deployment) -> list[dict]:
    from app.services import migration  # noqa: PLC0415 — migration imports deploy, like this module

    return migration.report_rows(db, dep)


# --------------------------------------------------------------------------- rendering


def _kv(rows: list[tuple[str, str]]) -> list[str]:
    return ["| | |", "|---|---|"] + [f"| **{k}** | {str(v).replace('|', '/')} |" for k, v in rows]


def _table(headers: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in r) + " |" for r in rows]
    return out


def sections(r: dict) -> list[dict]:
    """The report as sections: {title, kv?, table?, text?}. Shared by Markdown and PDF."""
    d, ins = r["deployment"], r["install"]
    out = [
        {"title": "Summary", "kv": [
            ("Client", f"{r['client']['name']} ({r['client']['code']})"), ("Site", d["url"]),
            ("Frappe", d["frappe_version"]), ("Apps", "frappe, " + ", ".join(d["apps"])),
            ("Tier", f"Tier {d['tier']}: {d['layout']}"), ("SSL", d["ssl"]),
            ("Environment", "Production" if d["production"] else "Non-production"),
            ("Installed", f"{ins['finished_at']}, approved by {ins['approved_by'] or '-'} at {ins['approved_at']}"),
        ]},
        {"title": "Servers", "table": (["Hostname", "Roles", "Public IP", "Private IP", "OS", "Size", "Env"],
                                       [[s["hostname"] + (" (primary app)" if s["primary_app"] else ""), s["roles"], s["public_ip"],
                                         s["private_ip"], s["os"], s["size"], s["environment"]] for s in r["servers"]])},
    ]
    sw_rows = []
    for host, info in (ins.get("installed") or {}).items():
        sw_rows += [[host, k, v] for k, v in info.get("software", {}).items()]
        sw_rows += [[host, f"app: {a.get('app')}", a.get("version", "")] for a in info.get("apps", [])]
    if sw_rows:
        out.append({"title": "Installed software", "table": (["Server", "Software", "Version"], sw_rows)})

    v = r.get("verification")
    if v:
        rows = [[g["hostname"], c["label"], c["status"].upper(), c["detail"]] for g in v["groups"] for c in g["checks"]]
        s = v.get("summary") or {}
        out.append({"title": "Verification", "text": f"Run {v['run_id'][:8]} finished {v['finished_at']}: "
                    f"{'PASSED' if s.get('passed') else 'FAILED'} ({s.get('pass', 0)} pass, {s.get('warn', 0)} warn, {s.get('fail', 0)} fail).",
                    "table": (["Where", "Check", "Result", "Detail"], rows)})
    else:
        out.append({"title": "Verification", "text": "Not verified yet. Run verification from the deployment page."})

    b = r["backups"]
    out.append({"title": "Backups", "kv": [("Schedule", b["schedule"]), ("On the server", b["local"]), ("Offsite (S3)", b["s3"]),
                                            ("Run manually", b["manual"])]})
    m = r["monitoring"]
    out.append({"title": "Monitoring", "kv": [("Metrics", m["node_exporter"]), ("History", m["history"])]})
    a = r["access"]
    out.append({"title": "Access", "kv": [("Admin login", a["admin_login"]), ("SSH", a["ssh_key"]), ("Bench user", a["frappe_user"]),
                                           ("Bench directory", a["bench_path"])]})
    out.append({"title": "Credentials (referenced, not printed)",
                "text": "Passwords and keys are stored encrypted in Launchpad and are never shown in this report. An admin with "
                        "shell access to the Launchpad host can retrieve a deployment credential; every retrieval is audited.",
                "table": (["Credential", "Secret name", "Stored", "Since", "How to retrieve"],
                          [[c["label"], c["name"], c["stored"], c["since"], c["retrieve"]] for c in r["credentials"]])})
    for m in r.get("migrations") or []:
        out.append({"title": f"Site migration: {m['name']}",
                    "text": f"From {m['source']} to {m['target_site']}, {m['transfer']}. Status: {m['status']}. "
                            f"Last successful {'final ' if m['final'] else ''}migration: {m['finished_at']}.",
                    "table": (["Check / cutover item", "Result", "Detail"],
                              [[c, s, d] for c, s, d in m["checks"]] + [[i, s, ""] for i, s in m["cutover"]])})
    out.append({"title": "Operations", "table": (["Task", "Command / location"], [list(o) for o in r["operations"]])})
    out.append({"title": "Run history", "table": (["Run", "Status", "When", "By"],
                                                  [[h["kind"], h["status"], h["created_at"], h["by"] or "-"] for h in r["history"]])})
    return out


def render_markdown(title: str, subtitle: str, secs: list[dict]) -> str:
    lines = [f"# {title}", "", subtitle, ""]
    for sec in secs:
        lines += [f"## {sec['title']}", ""]
        if sec.get("text"):
            lines += [sec["text"], ""]
        if sec.get("kv"):
            lines += _kv(sec["kv"]) + [""]
        if sec.get("table"):
            lines += _table(*sec["table"]) + [""]
        if sec.get("bullets"):
            lines += [f"- {b}" for b in sec["bullets"]] + [""]
    return "\n".join(lines)


def to_markdown(r: dict) -> str:
    return render_markdown(f"Handover report: {r['deployment']['site_name']}",
                           f"{r['client']['name']} · generated {r['generated_at']} by Launchpad (8848 Digital LLP)", sections(r))


_LATIN1 = str.maketrans({"–": "-", "—": "-", "→": "->", "·": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "…": "...", "≥": ">="})


def _pdf_text(s) -> str:
    return str(s).translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")


def render_pdf(title: str, subtitle: str, secs: list[dict]) -> bytes:
    from fpdf import FPDF  # noqa: PLC0415
    from fpdf.fonts import FontFace  # noqa: PLC0415

    pdf = FPDF(orientation="L", format="A4")
    pdf.set_auto_page_break(True, margin=12)
    pdf.set_title(_pdf_text(title))
    pdf.set_author("Launchpad - 8848 Digital LLP")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 10, _pdf_text(title), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(0, 6, _pdf_text(subtitle), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    head = FontFace(emphasis="BOLD", fill_color=(235, 238, 245))

    for sec in secs:
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 13)
        pdf.cell(0, 8, _pdf_text(sec["title"]), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        if sec.get("text"):
            pdf.multi_cell(0, 5, _pdf_text(sec["text"]), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
        if sec.get("kv"):
            with pdf.table(col_widths=(45, 225), first_row_as_headings=False, line_height=5.5) as t:
                for k, v in sec["kv"]:
                    row = t.row()
                    row.cell(_pdf_text(k), style=FontFace(emphasis="BOLD"))
                    row.cell(_pdf_text(v))
        if sec.get("table"):
            headers, rows = sec["table"]
            with pdf.table(headings_style=head, line_height=5, text_align="LEFT") as t:
                t.row([_pdf_text(h) for h in headers])
                for rw in rows:
                    t.row([_pdf_text(c) for c in rw])
        for b in sec.get("bullets") or []:
            pdf.multi_cell(0, 5, _pdf_text(f"- {b}"), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def to_pdf(r: dict) -> bytes:
    return render_pdf(f"Handover report: {r['deployment']['site_name']}",
                      f"{r['client']['name']} - generated {r['generated_at']} by Launchpad (8848 Digital LLP)", sections(r))
