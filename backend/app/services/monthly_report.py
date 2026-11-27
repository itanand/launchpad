"""Customer-facing monthly report (Phase 12): one client, one calendar month.

What the client gets: availability (how much of the month each server reported), incidents and how fast
they were handled, backups and restore tests, utilisation against the previous month with a disk
forecast, what changed (installs, updates, version changes), costs, and right-sizing recommendations
with the measurements behind them. Plain language; no hostnames' IPs, credentials or internal names.
Built on demand for any past or current month from stored data, as JSON, Markdown or PDF.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Client, Deployment, FrappeBackup, FrappeSite, FrappeVersionEvent, Run, RunKind, RunStatus
from app.models.alerting import Incident
from app.models.base import utcnow
from app.services import alerts, optimize, report, trends

RUN_LABELS = {RunKind.app_deploy: "App deploy", RunKind.execute: "Install / change", RunKind.verify: "Verification", RunKind.restore_test: "Restore test",
              RunKind.usage: "Usage collection", RunKind.harden: "Security hardening", RunKind.patch: "Security patches",
              RunKind.security_scan: "Security scan"}
FLAG_TEXT = {"oversized_cpu": "more CPU than it uses", "oversized_ram": "more memory than it uses", "idle": "idle",
             "undersized_cpu": "short of CPU", "undersized_ram": "short of memory", "oversized_disk": "a larger disk than it uses"}


def _aware(dt: datetime | None) -> datetime | None:
    return trends._aware(dt)  # noqa: SLF001


def _minutes(a: datetime | None, b: datetime | None) -> float | None:
    a, b = _aware(a), _aware(b)
    return round((b - a).total_seconds() / 60, 1) if a and b else None


def _median(vals: list[float]) -> float | None:
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else round((vals[mid - 1] + vals[mid]) / 2, 1)


def _delta(cur: float | None, prev: float | None) -> float | None:
    return round(cur - prev, 1) if cur is not None and prev is not None else None


def build(db: Session, client: Client, month: datetime, now: datetime | None = None) -> dict:
    now = now or utcnow()
    start = trends.month_start(month)
    end = trends.next_month(start)
    if start > now:
        raise ValueError("That month hasn't started yet")
    period_end = min(end, now)
    prev = trends.prev_month(start)
    deps = list(db.scalars(select(Deployment).where(Deployment.client_id == client.id).order_by(Deployment.site_name)))
    dep_ids = [d.id for d in deps]
    servers = [s for d in deps for s in sorted(d.servers, key=lambda x: x.hostname)]

    # Make sure the month's aggregates exist (they are kept up to date hourly; this covers a fresh install).
    for s in servers:
        for m in (prev, start):
            trends.compute_month(db, s.id, m, now)
    db.flush()

    # -------- utilisation and availability
    srv_rows, coverages = [], []
    for s in servers:
        rows = {r["month"]: r for r in trends.months(db, s.id, 13, until=start)}
        cur, before = rows.get(start.strftime("%Y-%m")), rows.get(prev.strftime("%Y-%m"))
        if cur and cur["coverage_pct"] is not None:
            coverages.append(cur["coverage_pct"])
        srv_rows.append({
            "hostname": s.hostname, "site": s.deployment.site_name, "roles": list(s.roles or []), "environment": s.environment.value,
            "size": f"{s.vcpu or '?'} vCPU / {s.ram_gb or '?'} GB / {s.disk_gb or '?'} GB",
            "provider": optimize.LABELS.get(s.provider, s.provider) if s.provider else None,
            "month": cur, "previous": before,
            "change": {k: _delta((cur or {}).get(k), (before or {}).get(k)) for k in ("cpu_avg", "cpu_p95", "mem_avg", "disk_max")},
            "service_down_samples": (cur or {}).get("service_down") or {},
            "history": list(rows.values()),
            "disk_forecast": trends.disk_forecast(db, s, period_end) if start <= now < end else None,
        })

    # -------- incidents opened in the month
    incs = list(db.scalars(select(Incident).where(Incident.client_id == client.id, Incident.opened_at >= start,
                                                  Incident.opened_at < end).order_by(Incident.opened_at)))
    ttas = [_minutes(i.opened_at, i.acknowledged_at) for i in incs if i.acknowledged_at]
    ttrs = [_minutes(i.opened_at, i.resolved_at) for i in incs if i.resolved_at]
    by_rule: dict[str, int] = {}
    for i in incs:
        by_rule[i.rule] = by_rule.get(i.rule, 0) + 1
    inc_rows = [{"opened_at": i.opened_at, "what": (alerts.BY_KEY[i.rule].label if i.rule in alerts.BY_KEY else i.rule),
                 "title": i.title, "target": i.target, "severity": i.peak_severity, "status": i.status,
                 "duration_minutes": _minutes(i.opened_at, i.resolved_at or period_end),
                 "resolution": "automatically" if i.resolution == "auto" else ("by an engineer" if i.resolution == "manual" else None)}
                for i in incs]

    # -------- backups
    sites = list(db.scalars(select(FrappeSite).where(FrappeSite.deployment_id.in_(dep_ids)))) if dep_ids else []
    bk_rows = []
    for site in sites:
        taken = list(db.scalars(select(FrappeBackup).where(FrappeBackup.site_id == site.id, FrappeBackup.kind == "database",
                                                           FrappeBackup.taken_at >= start, FrappeBackup.taken_at < end)))
        rt = site.last_restore_test or {}
        try:
            rt_at = _aware(datetime.fromisoformat(str(rt["at"]).replace("Z", "+00:00"))) if rt.get("at") else None
        except ValueError:
            rt_at = None
        bk_rows.append({
            "site": site.site_name, "database_backups": len(taken),
            "verified_ok": sum(1 for b in taken if b.integrity == "ok"),
            "failed_checks": sum(1 for b in taken if b.integrity == "failed"),
            "offsite_confirmed": sum(1 for b in taken if b.offsite == "confirmed"),
            "latest": max((b.taken_at for b in taken), default=None),
            "restore_test": {"at": rt.get("at"), "ok": rt.get("ok")} if rt_at and start <= rt_at < end else None,
        })

    # -------- what changed
    runs = list(db.scalars(select(Run).where(Run.deployment_id.in_(dep_ids), Run.kind.in_(list(RUN_LABELS)),
                                             Run.created_at >= start, Run.created_at < end).order_by(Run.created_at))) if dep_ids else []
    changes = [{"at": r.created_at, "site": next((d.site_name for d in deps if d.id == r.deployment_id), ""),
                "what": RUN_LABELS[r.kind], "result": r.status.value} for r in runs if r.status in (RunStatus.succeeded, RunStatus.failed)]
    versions = list(db.scalars(select(FrappeVersionEvent).where(FrappeVersionEvent.site_id.in_([s.id for s in sites]),
                                                                FrappeVersionEvent.at >= start, FrappeVersionEvent.at < end)
                               .order_by(FrappeVersionEvent.at))) if sites else []
    site_name = {s.id: s.site_name for s in sites}
    changes += [{"at": v.at, "site": site_name.get(v.site_id, ""), "what": f"{v.app} {v.old_version or 'new'} -> {v.new_version}",
                 "result": "updated"} for v in versions]
    changes.sort(key=lambda c: _aware(c["at"]))

    # -------- security (Phase 19D): the month's last scan per site, the live agent state, patches and hardening
    sec_rows = security_section(db, [d for d in deps if d.kind != "hosting"], start, end, runs, incs)
    host_rows = hosting_section(db, deps, start, end, incs)
    from app.services import shield  # noqa: PLC0415

    shield_row = shield.monthly_section(db, client, start, end)  # Phase 20: Shield score, exposure and code checks

    # -------- costs and right-sizing (as of the report date, from the last 30 days)
    opt = optimize.client_report(db, client.id, now=period_end)
    opt_servers = [s for d in opt["deployments"] for s in d["servers"]]
    recs = []
    for s in opt_servers:
        a, sv = s["analysis"], s["savings"]
        flags = [FLAG_TEXT[f] for f in a["flags"] if f in FLAG_TEXT]
        if not flags:
            continue
        rec = a.get("recommended")
        line = f"{s['hostname']} has {', '.join(flags)}"
        if rec:
            line += f": {a['current']['vcpu']} vCPU / {a['current']['ram_gb']} GB -> {rec['vcpu']} vCPU / {rec['ram_gb']} GB"
        save = max(((sv.get("same_provider") or {}).get("saving") or 0), 0)
        if save:
            line += f", saving about ${save:,.0f}/month on the same provider"
        recs.append(line + ".")
    for s in srv_rows:
        f = s["disk_forecast"]
        if f and f["days_to_90"] is not None and f["days_to_90"] < 90:
            recs.append(f"{s['hostname']}: disk at {f['current_pct']}%, growing about {f['growth_gb_per_month'] or '?'} GB a month; "
                        f"90% in about {f['days_to_90']} days. Plan more space or clean-up.")
    for rule, n in sorted(by_rule.items(), key=lambda x: -x[1]):
        if n >= 3:
            recs.append(f"'{alerts.BY_KEY[rule].label if rule in alerts.BY_KEY else rule}' fired {n} times this month: "
                        "worth a root-cause review rather than another restart.")
    for sr in sec_rows["sites"]:
        if sr["critical"]:
            recs.append(f"{sr['site']}: {sr['critical']} critical security finding(s) in the last scan. Fix them first "
                        "(Security: Fix, through an approved run).")
        if sr["security_updates"]:
            recs.append(f"{sr['site']}: {sr['security_updates']} security update(s) waiting. Plan a patch run"
                        + (" in a downtime window." if sr["production"] else "."))
    for a in host_rows["apps"]:
        if a["failed"] and a["failed"] >= a["deploys"] / 2:
            recs.append(f"App {a['app']}: {a['failed']} of {a['deploys']} deploy(s) failed this month. Check the build "
                        "logs; a health check endpoint (Hosting: app settings) catches broken releases earlier.")
    for b in bk_rows:
        if b["database_backups"] == 0:
            recs.append(f"{b['site']}: no database backup was seen this month. Check the backup schedule.")
        elif b["failed_checks"]:
            recs.append(f"{b['site']}: {b['failed_checks']} backup(s) failed the integrity check.")

    current_cost = opt["totals"]["current"] if opt["totals"]["known"] else None
    return {
        "client": {"id": str(client.id), "name": client.name, "code": client.code},
        "period": {"month": start.strftime("%Y-%m"), "label": start.strftime("%B %Y"), "start": start, "end": end,
                   "partial": now < end},
        "generated_at": now,
        "summary": {
            "sites": len(deps), "servers": len(servers),
            "availability_pct": round(sum(coverages) / len(coverages), 2) if coverages else None,
            "incidents": len(incs), "critical": sum(1 for i in incs if i.peak_severity == alerts.CRITICAL),
            "median_minutes_to_acknowledge": _median(ttas), "median_minutes_to_resolve": _median(ttrs),
            "backups_ok_sites": sum(1 for b in bk_rows if b["database_backups"] and not b["failed_checks"]),
            "backup_sites": len(bk_rows),
            "monthly_cost": current_cost, "saving_same_provider": opt["totals"]["same_provider"],
            "saving_best_provider": opt["totals"]["cheapest"],
        },
        "servers": srv_rows, "incidents": inc_rows, "backups": bk_rows, "changes": changes, "security": sec_rows,
        "hosting": host_rows, "shield": shield_row,
        "optimization": {"servers": [{"hostname": s["hostname"], "flags": s["analysis"]["flags"], "confidence": s["analysis"]["confidence"],
                                      "current": s["analysis"]["current"], "recommended": s["analysis"].get("recommended"),
                                      "current_monthly": s["savings"]["current_monthly"], "same_provider": s["savings"]["same_provider"],
                                      "cheapest": s["savings"]["cheapest"], "usage_source": (s["usage"] or {}).get("source"),
                                      "notes": s["analysis"]["notes"]} for s in opt_servers],
                         "providers": opt["providers"], "prices_from": opt["prices_from"]},
        "recommendations": recs,
    }


def security_section(db: Session, deps: list[Deployment], start: datetime, end: datetime, runs: list[Run], incs: list) -> dict:
    from app.models.security import ServerSecurityState  # noqa: PLC0415
    from app.services import security  # noqa: PLC0415

    sites = []
    for d in deps:
        scans = list(db.scalars(select(Run).where(Run.deployment_id == d.id, Run.kind == RunKind.security_scan,
                                                  Run.status == RunStatus.succeeded, Run.created_at < end)
                                .order_by(Run.created_at.desc()).limit(2)))
        last = scans[0] if scans else None
        s = ((last.result or {}).get("summary") or {}) if last else {}
        prev = ((scans[1].result or {}).get("summary") or {}) if len(scans) > 1 else {}
        ids = [x.id for x in d.servers]
        states = list(db.scalars(select(ServerSecurityState).where(ServerSecurityState.server_id.in_(ids)))) if ids else []
        sites.append({
            "site": d.site_name, "production": security.is_production(d),
            "scanned_at": last.finished_at if last else None, "score": s.get("score"), "grade": s.get("grade"),
            "previous_score": prev.get("score"),
            "critical": (s.get("failed_by_severity") or {}).get("critical", 0),
            "high": (s.get("failed_by_severity") or {}).get("high", 0),
            "security_updates": sum(x.security_updates for x in states),
        })
    month_runs = [r for r in runs if r.kind in (RunKind.harden, RunKind.patch) and r.status == RunStatus.succeeded]
    sec_rules = {r.key for r in alerts.RULES if r.group == "Security"}
    return {
        "sites": sites,
        "hardening_runs": sum(1 for r in month_runs if r.kind == RunKind.harden),
        "patch_runs": sum(1 for r in month_runs if r.kind == RunKind.patch),
        "security_incidents": sum(1 for i in incs if i.rule in sec_rules),
    }


def hosting_section(db: Session, deps: list[Deployment], start: datetime, end: datetime, incs: list) -> dict:
    """Phase 18D: hosted apps, their deploys this month, downtime incidents, and the hosting servers' cost."""
    from app.models.hosting import HostingApp, HostingRelease  # noqa: PLC0415

    host = [d for d in deps if d.kind == "hosting"]
    ids = [d.id for d in host]
    apps = list(db.scalars(select(HostingApp).where(HostingApp.deployment_id.in_(ids), HostingApp.parent_app_id.is_(None))
                           .order_by(HostingApp.name))) if ids else []
    rows = []
    for a in apps:
        rel = [r for r in db.scalars(select(HostingRelease).where(HostingRelease.app_id == a.id, HostingRelease.created_at >= start,
                                                                  HostingRelease.created_at < end))]
        if a.status == "removed" and not rel:
            continue
        rows.append({"app": a.name, "domains": list(a.domains or []), "status": a.status,
                     "deploys": sum(1 for r in rel if r.kind == "deploy" and r.status not in ("cancelled", "awaiting_approval")),
                     "rollbacks": sum(1 for r in rel if r.kind == "rollback" and r.status in ("live", "superseded")),
                     "failed": sum(1 for r in rel if r.status == "failed"),
                     "down_incidents": sum(1 for i in incs if i.rule == "app_down" and str(a.id) in (i.fingerprint or ""))})
    servers = [s for d in host for s in d.servers]
    known = [s.monthly_cost_usd for s in servers if s.monthly_cost_usd]
    return {"apps": rows, "servers": len(servers), "monthly_cost": round(sum(known), 2) if known else None,
            "cost_complete": len(known) == len(servers)}


# --------------------------------------------------------------------------- rendering


def _n(v, suffix="") -> str:
    return "-" if v is None else f"{v}{suffix}"


def _money(v) -> str:
    return "-" if v is None else f"${v:,.2f}"


def _dt(v) -> str:
    v = _aware(v)
    return v.strftime("%d %b %H:%M") if isinstance(v, datetime) else "-"


def _mins(m: float | None) -> str:
    if m is None:
        return "-"
    return f"{m:.0f} min" if m < 120 else f"{m / 60:.1f} h"


def _change(v: float | None) -> str:
    return "" if v is None else f" ({'+' if v >= 0 else ''}{v})"


def sections(r: dict) -> list[dict]:
    s = r["summary"]
    out = [{"title": "Summary", "kv": [
        ("Period", r["period"]["label"] + (" (month to date)" if r["period"]["partial"] else "")),
        ("Sites / servers", f"{s['sites']} / {s['servers']}"),
        ("Monitoring coverage", _n(s["availability_pct"], "% of the month the servers reported in")),
        ("Incidents", f"{s['incidents']} ({s['critical']} critical)"),
        ("Typical response", f"acknowledged in {_mins(s['median_minutes_to_acknowledge'])}, resolved in {_mins(s['median_minutes_to_resolve'])}"),
        ("Backups", f"{s['backups_ok_sites']} of {s['backup_sites']} sites backed up and verified"),
        ("Monthly infrastructure cost", _money(s["monthly_cost"])),
        ("Possible saving", f"{_money(s['saving_same_provider'])}/month resizing; {_money(s['saving_best_provider'])}/month at the best price compared"),
    ]}]
    if r["recommendations"]:
        out.append({"title": "Recommendations", "bullets": r["recommendations"]})
    out.append({"title": "Utilisation", "text": "Averages and 95th percentiles of hourly values; change against the previous month in brackets.",
                "table": (["Server", "Site", "Size", "Coverage", "CPU avg", "CPU p95", "Memory avg", "Memory p95", "Disk peak", "Disk forecast"],
                          [[x["hostname"], x["site"], x["size"], _n((x["month"] or {}).get("coverage_pct"), "%"),
                            _n((x["month"] or {}).get("cpu_avg"), "%") + _change(x["change"]["cpu_avg"]),
                            _n((x["month"] or {}).get("cpu_p95"), "%") + _change(x["change"]["cpu_p95"]),
                            _n((x["month"] or {}).get("mem_avg"), "%") + _change(x["change"]["mem_avg"]),
                            _n((x["month"] or {}).get("mem_p95"), "%"),
                            _n((x["month"] or {}).get("disk_max"), "%") + _change(x["change"]["disk_max"]),
                            (f"90% in ~{x['disk_forecast']['days_to_90']} days" if x["disk_forecast"] and x["disk_forecast"]["days_to_90"] is not None
                             else ("stable" if x["disk_forecast"] else "-"))]
                           for x in r["servers"]])})
    out.append({"title": "Incidents", "text": "No incidents this month." if not r["incidents"] else None,
                "table": (["Opened", "What", "Where", "Severity", "Duration", "Resolved"],
                          [[_dt(i["opened_at"]), i["what"], i["target"], i["severity"], _mins(i["duration_minutes"]),
                            i["resolution"] or i["status"]] for i in r["incidents"]]) if r["incidents"] else None})
    out.append({"title": "Backups", "table": (["Site", "Database backups", "Verified", "Offsite confirmed", "Failed checks", "Latest", "Restore test"],
                                              [[b["site"], b["database_backups"], b["verified_ok"], b["offsite_confirmed"], b["failed_checks"],
                                                _dt(b["latest"]), ("passed" if b["restore_test"]["ok"] else "failed") if b["restore_test"] else "-"]
                                               for b in r["backups"]]) if r["backups"] else None,
                "text": None if r["backups"] else "No backup data from the monitoring agent this month."})
    sec = r.get("security") or {"sites": []}
    if sec["sites"]:
        out.append({"title": "Security",
                    "text": f"{sec['patch_runs']} patch run(s) and {sec['hardening_runs']} hardening run(s) this month, each approved; "
                            f"{sec['security_incidents']} security incident(s). Score from the last security scan (0-100).",
                    "table": (["Site", "Last scan", "Score", "Change", "Critical", "High", "Security updates waiting"],
                              [[x["site"], _dt(x["scanned_at"]), f"{_n(x['score'])} ({x['grade'] or '-'})",
                                _change(None if x["score"] is None or x["previous_score"] is None else x["score"] - x["previous_score"]).strip() or "-",
                                x["critical"], x["high"], x["security_updates"]] for x in sec["sites"]])})
    sh = r.get("shield")
    if sh:
        out.append({"title": "Shield: security overview",
                    "text": f"{sh['exposure_scans_month']} external port scan(s) and {sh['code_checks_month']} code check(s) "
                            "this month. Scores 0-100 (higher is better), as of the report date.",
                    "kv": [("Shield score", _n(sh["score"])), ("Servers and sites", _n(sh["servers"])),
                           ("Exposure to the internet", _n(sh["exposure"])), ("Code checks", _n(sh["code"])),
                           ("Open critical / high findings", f"{sh['critical']} / {sh['high']}")]})
    host = r.get("hosting") or {"apps": []}
    if host["apps"] or host.get("servers"):
        cost = (f" Hosting servers: {host['servers']}, {_money(host['monthly_cost'])} a month"
                + ("" if host["cost_complete"] else " (some costs not entered)") + ".") if host.get("servers") else ""
        out.append({"title": "Hosted apps",
                    "text": "Web apps on hosting servers: deploys this month (each health-checked before it went live)."
                            + cost,
                    "table": (["App", "Domains", "Status", "Deploys", "Rollbacks", "Failed", "Down incidents"],
                              [[a["app"], ", ".join(a["domains"]), a["status"], a["deploys"], a["rollbacks"], a["failed"],
                                a["down_incidents"]] for a in host["apps"]]) if host["apps"] else None})
    out.append({"title": "Changes", "text": "No changes this month." if not r["changes"] else None,
                "table": (["When", "Site", "What", "Result"], [[_dt(c["at"]), c["site"], c["what"], c["result"]] for c in r["changes"]])
                if r["changes"] else None})
    o = r["optimization"]
    out.append({"title": "Costs and right-sizing",
                "text": "Prices: " + (", ".join(o["prices_from"]) or "none cached") + ". On-demand list prices before tax and discounts.",
                "table": (["Server", "Now", "Findings", "Recommended", "Cost now", "Same provider", "Best price"],
                          [[x["hostname"], f"{x['current']['vcpu']} vCPU / {x['current']['ram_gb']} GB",
                            ", ".join(x["flags"]), f"{x['recommended']['vcpu']} vCPU / {x['recommended']['ram_gb']} GB" if x["recommended"] else "keep",
                            _money(x["current_monthly"]),
                            f"{x['same_provider']['sku']} {_money(x['same_provider']['monthly'])}" if x["same_provider"] else "-",
                            f"{x['cheapest']['label']} {x['cheapest']['sku']} {_money(x['cheapest']['monthly'])}" if x["cheapest"] else "-"]
                           for x in o["servers"]])})
    if o["providers"]:
        out.append({"title": "The whole environment on each provider",
                    "table": (["Provider", "Region", "Monthly", "Saving vs now"],
                              [[p["label"] + (" (entered prices)" if p["entered"] else ""), p["region"], _money(p["monthly"]),
                                _money(p["saving"])] for p in o["providers"]])})
    return [{k: v for k, v in sec.items() if v is not None} for sec in out]


def _title(r: dict) -> tuple[str, str]:
    return (f"Monthly report: {r['client']['name']}, {r['period']['label']}",
            f"Generated {r['generated_at']:%Y-%m-%d %H:%M} UTC by Launchpad (8848 Digital LLP)")


def to_markdown(r: dict) -> str:
    return report.render_markdown(*_title(r), sections(r))


def to_pdf(r: dict) -> bytes:
    return report.render_pdf(*_title(r), sections(r))


def recent_months(now: datetime | None = None, count: int = 12) -> list[str]:
    m = trends.month_start(now or utcnow())
    out = []
    for _ in range(count):
        out.append(m.strftime("%Y-%m"))
        m = trends.prev_month(m)
    return out

