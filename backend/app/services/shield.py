"""Shield overview, scores and reports (Phase 20C, D30/D32).

One score per client, 0-100, the mean of the parts it has data for:
- servers and sites: the latest Phase 19 security scan of each Frappe deployment (mean of their scores);
- exposure: the latest external port scan of each in-scope IP (the worst one counts: one public database is enough);
- code: the latest code checks of each app, custom Frappe app and Terraform stack (mean), suppressed findings left out.
Written daily (shield_scores) for the trend.
"""

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import AuditLog, Client, Deployment, Run, RunKind, RunStatus, ShieldScore, User, UserSession
from app.models.base import utcnow
from app.services import codecheck, exposure, geoip
from app.services.audit import AuditAction

RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
SIGN_IN_PROBLEMS = (AuditAction.LOGIN_FAILED, AuditAction.LOGIN_2FA_FAILED, AuditAction.LOGIN_2FA_LOCKED,
                    AuditAction.LOGIN_SSO_FAILED, AuditAction.LOGIN_BLOCKED_NETWORK, AuditAction.LOGIN_NEW_LOCATION)


def _mean(vals: list[float]) -> int | None:
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals)) if vals else None


def _latest_server_scans(db: Session, client_id=None) -> list[tuple[Deployment, Run]]:
    q = select(Deployment).where(Deployment.kind != "hosting").options(selectinload(Deployment.runs))
    if client_id:
        q = q.where(Deployment.client_id == client_id)
    out = []
    for d in db.scalars(q):
        done = sorted((r for r in d.runs if r.kind == RunKind.security_scan and r.status == RunStatus.succeeded and r.result),
                      key=lambda r: r.created_at, reverse=True)
        if done:
            out.append((d, done[0]))
    return out


def client_parts(db: Session, client: Client) -> dict:
    scans = _latest_server_scans(db, client.id)
    exp = exposure.latest_per_ip(db, client.id)
    checks = codecheck.latest(db, client.id)
    code_sums = [codecheck.summarize(c.findings or [], codecheck.suppressed(db, c.client_id, c.subject_key)) for c in checks
                 if c.status == "done"]
    servers = _mean([(r.result.get("summary") or {}).get("score") for _, r in scans])
    exposure_score = min((s.summary or {}).get("score", 100) for s in exp) if exp else None
    code = _mean([s["score"] for s in code_sums])
    count = lambda sev: (sum(((r.result.get("summary") or {}).get("failed_by_severity") or {}).get(sev, 0) for _, r in scans)  # noqa: E731
                         + sum((s.summary or {}).get(sev, 0) for s in exp) + sum(x[sev] for x in code_sums))
    return {"servers": servers, "exposure": exposure_score, "code": code,
            "score": _mean([v for v in (servers, exposure_score, code) if v is not None]),
            "critical": count("critical"), "high": count("high"),
            "counts": {"server_scans": len(scans), "exposure_scans": len(exp), "code_checks": len(checks)}}


def snapshot_scores(db: Session, today: date | None = None) -> int:
    today = today or utcnow().date()
    n = 0
    for c in db.scalars(select(Client)):
        parts = client_parts(db, c)
        row = db.scalar(select(ShieldScore).where(ShieldScore.client_id == c.id, ShieldScore.day == today)) \
            or ShieldScore(client_id=c.id, day=today)
        row.score, row.parts = parts["score"], {k: v for k, v in parts.items() if k != "score"}
        db.add(row)
        n += 1
    db.commit()
    return n


def trend(db: Session, client_id=None, days: int = 90) -> list[dict]:
    since = utcnow().date() - timedelta(days=days)
    q = select(ShieldScore).where(ShieldScore.day >= since, ShieldScore.score.is_not(None)).order_by(ShieldScore.day)
    if client_id:
        q = q.where(ShieldScore.client_id == client_id)
    by_day: dict[date, list[int]] = {}
    for r in db.scalars(q):
        by_day.setdefault(r.day, []).append(r.score)
    return [{"day": d.isoformat(), "score": _mean(v)} for d, v in sorted(by_day.items())]


def worst_findings(db: Session, client_id=None, limit: int = 50) -> list[dict]:
    names = {c.id: c.name for c in db.scalars(select(Client))}
    out = []
    for d, r in _latest_server_scans(db, client_id):
        fails = (r.result.get("summary") or {}).get("failed_by_severity") or {}
        for g in r.result.get("servers", []):
            for c in g.get("checks", []):
                if c.get("status") == "fail" and c.get("severity") in ("critical", "high"):
                    out.append({"source": "server_scan", "severity": c["severity"], "title": c.get("label") or c.get("id"),
                                "where": f"{g.get('hostname')} ({d.site_name})", "client_id": str(d.client_id),
                                "client": names.get(d.client_id), "fix": c.get("fix"), "at": r.finished_at.isoformat() if r.finished_at else None,
                                "link": f"/deployments/{d.id}", "fix_tag": c.get("fix_tag"), "deployment_id": str(d.id)})
        del fails
    for s in exposure.latest_per_ip(db, client_id):
        for f in s.findings or []:
            out.append({"source": "exposure", "severity": f["severity"], "title": f["title"], "where": s.address,
                        "client_id": str(s.client_id), "client": names.get(s.client_id), "fix": f.get("fix"),
                        "at": s.finished_at.isoformat() if s.finished_at else None, "link": f"/shield/exposure/{s.id}",
                        "fix_tags": f.get("fix_tags") or [], "deployment_id": f.get("deployment_id")})
    for c in codecheck.latest(db, client_id):
        sup = codecheck.suppressed(db, c.client_id, c.subject_key)
        for f in c.findings or []:
            if f.get("severity") in ("critical", "high") and f.get("fingerprint") not in sup:
                where = c.subject + (f" · {f['file']}" + (f":{f['line']}" if f.get("line") else "") if f.get("file") else "")
                out.append({"source": c.kind, "severity": f["severity"], "title": f.get("title"), "where": where,
                            "client_id": str(c.client_id), "client": names.get(c.client_id), "fix": f.get("fix"),
                            "at": c.created_at.isoformat(), "link": f"/shield/code/{c.id}"})
    out.sort(key=lambda x: (RANK.get(x["severity"], 9), x["at"] or ""), reverse=False)
    crit = [x for x in out if x["severity"] == "critical"]
    rest = [x for x in out if x["severity"] != "critical"]
    return (crit + rest)[:limit]


def overview(db: Session) -> dict:
    clients = []
    for c in db.scalars(select(Client).order_by(Client.name)):
        p = client_parts(db, c)
        if any(p["counts"].values()):
            clients.append({"client_id": str(c.id), "name": c.name, **p})
    clients.sort(key=lambda x: (x["score"] is None, x["score"] if x["score"] is not None else 101))
    since = utcnow() - timedelta(days=7)
    return {
        "score": _mean([c["score"] for c in clients]),
        "clients": clients,
        "findings": worst_findings(db),
        "trend": trend(db),
        "running": {"exposure_scans": db.query(exposure.ExposureScan).filter(exposure.ExposureScan.status.in_(("queued", "running"))).count()},
        "new_locations_7d": db.query(UserSession).filter(UserSession.new_location.is_(True), UserSession.created_at >= since).count(),
        "attribution": geoip.ATTRIBUTION,
    }


# --------------------------------------------------------------------------- sign-in activity


def _audit_row(a: AuditLog) -> dict:
    geo = geoip.lookup(a.ip_address)
    return {"id": str(a.id), "at": a.created_at.isoformat(), "action": a.action, "email": a.actor_email, "ip": a.ip_address,
            "place": geoip.place(geo), "org": (geo or {}).get("org"), "details": {k: v for k, v in (a.details or {}).items()
                                                                                 if k in ("method", "reason", "place", "mfa")}}


def sign_in_activity(db: Session, user: User, limit: int = 100) -> dict:
    """Admins: every account. Engineers: their own."""
    from app.api.auth import sign_in_out  # noqa: PLC0415

    sq = select(UserSession).order_by(UserSession.created_at.desc()).limit(limit)
    aq = select(AuditLog).where(AuditLog.action.in_(SIGN_IN_PROBLEMS)).order_by(AuditLog.created_at.desc()).limit(limit)
    if user.role.value != "admin":
        sq = sq.where(UserSession.user_id == user.id)
        aq = aq.where(AuditLog.actor_email == user.email)
    emails = {u.id: u.email for u in db.scalars(select(User))}
    sessions_ = [{**sign_in_out(s), "email": emails.get(s.user_id)} for s in db.scalars(sq)]
    return {"sign_ins": sessions_, "problems": [_audit_row(a) for a in db.scalars(aq)], "attribution": geoip.ATTRIBUTION}


# --------------------------------------------------------------------------- customer report


def report(db: Session, client: Client, customer: bool) -> tuple[str, str, list[dict]]:
    """Title, subtitle and sections for the client's security report. The customer version has no IP addresses and no
    internal links; neither version ever holds a secret (findings carry file and line only)."""
    p = client_parts(db, client)
    secs: list[dict] = [{"title": "Summary", "kv": [
        ("Shield score", f"{p['score']}/100" if p["score"] is not None else "not enough data yet"),
        ("Servers and sites (security scans)", f"{p['servers']}/100" if p["servers"] is not None else "no scan yet"),
        ("Exposure to the internet (port scans)", f"{p['exposure']}/100" if p["exposure"] is not None else "no scan yet"),
        ("Code checks", f"{p['code']}/100" if p["code"] is not None else "no checks yet"),
        ("Open critical / high findings", f"{p['critical']} / {p['high']}"),
    ]}]
    worst = worst_findings(db, client.id, limit=15)
    if worst:
        secs.append({"title": "What to fix first", "bullets": [
            f"[{w['severity']}] {w['title']}" + (f" ({w['where'] if not customer or w['source'] != 'exposure' else 'external scan'})")
            + (f": {w['fix']}" if w.get("fix") else "") for w in worst]})
    scans = _latest_server_scans(db, client.id)
    if scans:
        secs.append({"title": "Servers and sites", "table": (["Site", "Last scan", "Score", "Critical", "High"], [
            [d.site_name, r.finished_at.strftime("%Y-%m-%d") if r.finished_at else "-",
             (r.result.get("summary") or {}).get("score", "-"),
             ((r.result.get("summary") or {}).get("failed_by_severity") or {}).get("critical", 0),
             ((r.result.get("summary") or {}).get("failed_by_severity") or {}).get("high", 0)] for d, r in scans])})
    exp = exposure.latest_per_ip(db, client.id)
    if exp:
        def where(s):
            if not customer:
                return s.address
            return "Server " + str(exp.index(s) + 1)

        secs.append({"title": "Exposure to the internet",
                     "text": "External TCP port scans from Launchpad, only of the client's own servers or addresses it "
                             "authorised. Expected ports (SSH, HTTP, HTTPS) are not findings.",
                     "table": (["Target", "Scanned", "Open ports", "Critical", "High", "Medium"], [
                         [where(s), s.finished_at.strftime("%Y-%m-%d") if s.finished_at else "-",
                          ", ".join(str(x) for x in (s.summary or {}).get("open_ports", [])) or "none",
                          (s.summary or {}).get("critical", 0), (s.summary or {}).get("high", 0), (s.summary or {}).get("medium", 0)]
                         for s in exp])})
    checks = codecheck.latest(db, client.id)
    if checks:
        rows = []
        for c in checks:
            s = codecheck.summarize(c.findings or [], codecheck.suppressed(db, c.client_id, c.subject_key))
            rows.append([c.subject, codecheck.KIND_LABELS.get(c.kind, c.kind), c.created_at.strftime("%Y-%m-%d"),
                         s["critical"], s["high"], s["medium"], s["suppressed"] or "-"])
        secs.append({"title": "Code checks", "text": "Secrets, static analysis, vulnerable dependencies, image and "
                     "Terraform checks on every deploy. They never block a deploy; accepted findings are listed as "
                     "suppressed with a reason and an expiry.",
                     "table": (["What", "Check", "Last run", "Critical", "High", "Medium", "Suppressed"], rows)})
    title = f"Security report: {client.name}"
    sub = f"Shield, Launchpad · {utcnow():%Y-%m-%d}" + (" · customer copy" if customer else "")
    return title, sub, secs


def monthly_section(db: Session, client: Client, start: datetime, end: datetime) -> dict | None:
    """For the monthly customer report (Phase 12): current Shield score, exposure and code-check counts."""
    p = client_parts(db, client)
    if not any(p["counts"].values()):
        return None
    scans = db.query(exposure.ExposureScan).filter(exposure.ExposureScan.client_id == client.id,
                                                    exposure.ExposureScan.created_at >= start,
                                                    exposure.ExposureScan.created_at < end).count()
    checks = db.query(codecheck.CodeCheck).filter(codecheck.CodeCheck.client_id == client.id,
                                                  codecheck.CodeCheck.created_at >= start,
                                                  codecheck.CodeCheck.created_at < end).count()
    return {**p, "exposure_scans_month": scans, "code_checks_month": checks}
