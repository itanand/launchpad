"""Cost optimization (Phase 9): measured usage -> oversized / idle / undersized flags, a right-sized
spec, and the monthly saving, on the same provider and on the cheapest provider.

Defensible by construction: every recommendation shows the measurements (average, p95, max, window
and sample count) and the rule that fired. Rules (tune here):
- CPU right-size targets p95 at 60% of the new size; RAM targets p95 at 70%.
- Oversized: CPU p95 < 40% or RAM p95 < 50% of what's provisioned, and a smaller shape exists.
- Idle: CPU p95 < 5% and average network < 5 KB/s over the window.
- Undersized (a risk, never a saving): CPU p95 > 85% or RAM p95 > 90%.
- Disk is only flagged (shrinking a disk means migrating it), never counted in savings.
- Never below the company minimums; production servers never below the runbook recommendation.
- Less than 24 hours of samples: no recommendation (low confidence); a week or more: high confidence.

Usage comes from the monitoring agent's hourly rollups (last 30 days) when there are at least 24 hours of
them, else from the latest SSH usage run (sysstat). Phase 12 adds entered price lists (Contabo, bare metal)
and a whole-environment comparison per provider.
"""

import math
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import Deployment, Environment, Run, RunKind, RunStatus, RunStep, RunStepStatus, Server
from app.models.base import utcnow
from app.models.pricing import PriceCatalog
from app.services import ansible_run, deploy, preflight, secrets, ssh_keys
from app.services.masking import Masker
from app.services.pricing.estimate import nearest
from app.services.pricing import ALL_LABELS as LABELS
from app.services.sizing import RAM_SHAPES, VCPU_SHAPES

REPORT_TASK = "Launchpad usage report"
USAGE_DAYS = 14
CPU_TARGET, RAM_TARGET = 0.60, 0.70
MIN_SAMPLES = 144  # 24 h of 10-minute sysstat samples


# --------------------------------------------------------------------------- parsing


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return s[k]


def _stats(values: list[float]) -> dict:
    if not values:
        return {"avg": None, "p95": None, "max": None, "samples": 0}
    return {"avg": round(sum(values) / len(values), 1), "p95": round(_pct(values, 0.95), 1),
            "max": round(max(values), 1), "samples": len(values)}


def parse_sar(text: str) -> dict:
    """Parse `sadf -d` output sections (@@cpu / @@mem / @@net) into series."""
    cpu, mem, times = [], [], []
    net: dict[str, float] = defaultdict(float)
    section, cols = None, []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("@@"):
            section, cols = line[2:], []
            continue
        if not line:
            continue
        if line.startswith("#"):
            cols = [c.strip() for c in line.lstrip("#").split(";")]
            continue
        parts = line.split(";")
        if not cols or len(parts) != len(cols):
            continue
        row = dict(zip(cols, parts, strict=False))
        try:
            if section == "cpu" and row.get("CPU") in ("-1", "all"):
                cpu.append(100.0 - float(row["%idle"]))
                times.append(row.get("timestamp", ""))
            elif section == "mem":
                free, used = float(row["kbmemfree"]), float(row["kbmemused"])
                avail = float(row.get("kbavail", free))
                total = free + used
                if total:
                    mem.append(100.0 * (1 - avail / total))
            elif section == "net":
                net[row.get("timestamp", "")] += float(row["rxkB/s"]) + float(row["txkB/s"])
        except (KeyError, ValueError):
            continue
    return {"cpu": cpu, "mem": mem, "net": list(net.values()), "first": min(times) if times else None,
            "last": max(times) if times else None}


def parse_node(text: str) -> dict:
    """Since-boot averages from node_exporter counters (fallback when there's no sysstat history)."""
    idle = total = rx = tx = 0.0
    vals: dict[str, float] = {}
    fs_size = fs_avail = None
    for line in (text or "").splitlines():
        try:
            name, value = line.rsplit(" ", 1)
            v = float(value)
        except ValueError:
            continue
        if name.startswith("node_cpu_seconds_total"):
            total += v
            if 'mode="idle"' in name:
                idle += v
        elif name.startswith("node_network_receive_bytes_total"):
            rx += v
        elif name.startswith("node_network_transmit_bytes_total"):
            tx += v
        elif name.startswith("node_filesystem_size_bytes") and 'mountpoint="/"' in name:
            fs_size = v
        elif name.startswith("node_filesystem_avail_bytes") and 'mountpoint="/"' in name:
            fs_avail = v
        else:
            vals[name.split("{")[0]] = v
    uptime = vals.get("node_time_seconds", 0) - vals.get("node_boot_time_seconds", 0)
    out = {"uptime_days": round(uptime / 86400, 1) if uptime > 0 else None}
    if total:
        out["cpu_avg_since_boot"] = round(100 * (1 - idle / total), 1)
    if uptime > 0:
        out["net_avg_kbps_since_boot"] = round((rx + tx) / 1024 / uptime, 2)
    if vals.get("node_memory_MemTotal_bytes"):
        out["mem_now"] = round(100 * (1 - vals.get("node_memory_MemAvailable_bytes", 0) / vals["node_memory_MemTotal_bytes"]), 1)
    if fs_size:
        out["disk_used_pct"] = round(100 * (1 - (fs_avail or 0) / fs_size), 1)
    return out


def summarize_usage(report: dict) -> dict:
    sar = parse_sar(str(report.get("sar") or ""))
    node = parse_node(str(report.get("node") or ""))
    disk_size = disk_used = None
    parts = str(report.get("df") or "").split()
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        disk_size, disk_used = int(parts[0]) / 1024**3, int(parts[1]) / 1024**3
    cpu, mem, net = _stats(sar["cpu"]), _stats(sar["mem"]), _stats(sar["net"])
    return {
        "source": "sysstat" if cpu["samples"] else ("node_exporter" if node.get("cpu_avg_since_boot") is not None else "none"),
        "window_days": round(cpu["samples"] / 144, 1) if cpu["samples"] else node.get("uptime_days"),
        "from": sar["first"], "to": sar["last"],
        "cpu": cpu, "mem": mem, "net_kbps": net, "node": node,
        "measured_vcpu": int(float(report.get("vcpus") or 0)), "measured_ram_gb": round(float(report.get("memtotal_mb") or 0) / 1024, 1),
        "disk_size_gb": round(disk_size, 1) if disk_size else None, "disk_used_gb": round(disk_used, 1) if disk_used else None,
    }


# --------------------------------------------------------------------------- rules


def _down(value: float, shapes: list[int]) -> int:
    return next((s for s in shapes if s >= value), shapes[-1])


def analyze(server: Server, usage: dict) -> dict:
    """Flags + recommended spec for one server. Never recommends less than the floors."""
    vcpu, ram, disk = server.vcpu or usage.get("measured_vcpu") or 1, server.ram_gb or round(usage.get("measured_ram_gb") or 2), server.disk_gb
    prod = server.environment == Environment.production
    floor_v = standards.RECOMMENDED_PRODUCTION["vcpu"] if prod else standards.MIN_VCPU
    floor_r = standards.RECOMMENDED_PRODUCTION["ram_gb"] if prod else standards.MIN_RAM_GB
    cpu, mem = usage.get("cpu", {}), usage.get("mem", {})
    flags, notes = [], []
    # Hours of data: the agent reports it; sysstat has one sample per 10 minutes.
    hours = usage["window_hours"] if usage.get("window_hours") is not None else (cpu.get("samples") or 0) * 24 / MIN_SAMPLES
    if hours < 24:
        return {"flags": ["insufficient_data"], "confidence": "low", "current": {"vcpu": vcpu, "ram_gb": ram, "disk_gb": disk},
                "recommended": None, "notes": ["Less than 24 hours of usage data. Check again after a few days."]}

    new_v, new_r = vcpu, ram
    if cpu["p95"] > 85:
        flags.append("undersized_cpu")
        notes.append(f"CPU p95 {cpu['p95']}%: add vCPU before the next growth step.")
    elif cpu["p95"] < 40:
        new_v = max(floor_v, _down(vcpu * cpu["p95"] / 100 / CPU_TARGET, VCPU_SHAPES))
        if new_v < vcpu:
            flags.append("oversized_cpu")
            notes.append(f"CPU p95 {cpu['p95']}% of {vcpu} vCPU → {new_v} vCPU keeps p95 under {int(CPU_TARGET * 100)}%.")
    if mem.get("samples"):
        if mem["p95"] > 90:
            flags.append("undersized_ram")
            notes.append(f"Memory p95 {mem['p95']}%: add RAM.")
        elif mem["p95"] < 50:
            new_r = max(floor_r, _down(ram * mem["p95"] / 100 / RAM_TARGET, RAM_SHAPES))
            if new_r < ram:
                flags.append("oversized_ram")
                notes.append(f"Memory p95 {mem['p95']}% of {ram} GB → {new_r} GB keeps p95 under {int(RAM_TARGET * 100)}%.")
    net = usage.get("net_kbps", {})
    if cpu["p95"] < 5 and (net.get("avg") or 0) < 5:
        flags.append("idle")
        notes.append(f"Idle: CPU p95 {cpu['p95']}% and {net.get('avg') or 0} KB/s average network. Consider retiring or consolidating it.")
    used = usage.get("disk_used_gb")
    if disk and used is not None and used < 0.25 * disk and disk > 2 * standards.MIN_DISK_GB:
        flags.append("oversized_disk")
        notes.append(f"Disk {used:.0f} of {disk} GB used. Smaller disks need a migration, so this isn't counted in savings.")
    if prod and (new_v, new_r) != (vcpu, ram) and (new_v == floor_v or new_r == floor_r):
        notes.append("Production floor: not below the runbook recommendation (4 vCPU / 8 GB).")
    return {"flags": flags or ["right_sized"], "confidence": "high" if hours >= 7 * 24 else "medium",
            "current": {"vcpu": vcpu, "ram_gb": ram, "disk_gb": disk},
            "recommended": {"vcpu": new_v, "ram_gb": new_r, "disk_gb": disk} if (new_v, new_r) != (vcpu, ram) else None,
            "notes": notes}


def _catalogs(db: Session) -> list[PriceCatalog]:
    return [c for c in db.scalars(select(PriceCatalog).where(PriceCatalog.status == "ok")) if c.items]


def current_cost(server: Server, cats: list[PriceCatalog]) -> tuple[float | None, str]:
    if server.monthly_cost_usd:
        return server.monthly_cost_usd, "entered"
    if server.provider == "bare_metal":
        return None, "unknown: enter this server's monthly cost (hardware, colocation, power, bandwidth)"
    for c in cats:
        if c.provider == server.provider and (not server.region or c.region == server.region):
            item = next((i for i in c.items if i["sku"] == server.instance_type), None)
            if item:
                return item["monthly"], f"{LABELS.get(c.provider, c.provider)} list price for {item['sku']}"
    return None, "unknown: enter the monthly cost or the provider + instance type"


def savings(server: Server, rec: dict, cats: list[PriceCatalog]) -> dict:
    cur, basis = current_cost(server, cats)
    spec = rec["recommended"] or rec["current"]
    out = {"current_monthly": cur, "current_basis": basis, "same_provider": None, "cheapest": None}
    options = []
    for c in cats:
        inst = nearest(c.items, spec["vcpu"], spec["ram_gb"])
        if inst:
            options.append({"provider": c.provider, "label": LABELS.get(c.provider, c.provider), "region": c.region,
                            "sku": inst["sku"], "monthly": round(inst["monthly"], 2)})
    if server.provider:
        same = [o for o in options if o["provider"] == server.provider and (not server.region or o["region"] == server.region)]
        if same and rec["recommended"]:
            out["same_provider"] = min(same, key=lambda o: o["monthly"])
    if options:
        out["cheapest"] = min(options, key=lambda o: o["monthly"])
    for key in ("same_provider", "cheapest"):
        o = out[key]
        if o and cur:
            o["saving"] = round(cur - o["monthly"], 2)
    return out


# --------------------------------------------------------------------------- report


def latest_usage(db: Session, dep: Deployment) -> Run | None:
    return db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.usage, Run.status == RunStatus.succeeded)
                     .order_by(Run.created_at.desc()))


def provider_comparison(servers: list[dict], cats: list[PriceCatalog]) -> list[dict]:
    """What the whole environment would cost on each priced provider/region, right-sized where we recommend it."""
    current = sum(s["savings"]["current_monthly"] or 0 for s in servers)
    known = all(s["savings"]["current_monthly"] for s in servers)
    out = []
    for c in cats:
        total, lines = 0.0, []
        for s in servers:
            a = s["analysis"]
            spec = a.get("recommended") or a.get("current") or {}
            inst = nearest(c.items, spec["vcpu"], spec["ram_gb"]) if spec.get("vcpu") and spec.get("ram_gb") else None
            if not inst:
                total = None
                break
            total += inst["monthly"]
            lines.append({"hostname": s["hostname"], "sku": inst["sku"], "monthly": round(inst["monthly"], 2)})
        if total is None:
            continue
        out.append({"provider": c.provider, "label": LABELS.get(c.provider, c.provider), "region": c.region,
                    "entered": bool((c.meta or {}).get("manual")), "monthly": round(total, 2), "servers": lines,
                    "saving": round(current - total, 2) if known and current else None})
    return sorted(out, key=lambda o: o["monthly"])


def server_usage(db: Session, s: Server, usage_by_host: dict, now: datetime | None = None) -> dict | None:
    """Agent data (last 30 days) when there's at least a day of it; else the latest SSH usage run."""
    from app.services import trends  # noqa: PLC0415

    mon = trends.monitoring_usage(db, s, days=30, now=now)
    if mon and mon["window_hours"] >= 24:
        return mon
    return usage_by_host.get(s.hostname) or mon


def client_report(db: Session, client_id: uuid.UUID, now: datetime | None = None) -> dict:
    cats = _catalogs(db)
    deps = db.scalars(select(Deployment).where(Deployment.client_id == client_id).order_by(Deployment.created_at)).all()
    out_deps, totals = [], {"current": 0.0, "same_provider": 0.0, "cheapest": 0.0, "known": 0}
    for dep in deps:
        run = latest_usage(db, dep)
        usage_by_host = {s["hostname"]: s["usage"] for s in (run.result or {}).get("servers", [])} if run else {}
        servers = []
        for s in sorted(dep.servers, key=lambda x: x.hostname):
            usage = server_usage(db, s, usage_by_host, now)
            rec = analyze(s, usage) if usage else {"flags": ["no_data"], "confidence": "none", "recommended": None,
                                                   "current": {"vcpu": s.vcpu, "ram_gb": s.ram_gb, "disk_gb": s.disk_gb},
                                                   "notes": ["No usage yet: install the monitoring agent or collect usage."]}
            sav = savings(s, rec, cats)
            if sav["current_monthly"]:
                totals["known"] += 1
                totals["current"] += sav["current_monthly"]
                totals["same_provider"] += max(0.0, (sav["same_provider"] or {}).get("saving") or 0)
                totals["cheapest"] += max(0.0, (sav["cheapest"] or {}).get("saving") or 0)
            servers.append({"id": str(s.id), "hostname": s.hostname, "roles": list(s.roles), "environment": s.environment.value,
                            "provider": s.provider, "region": s.region, "instance_type": s.instance_type,
                            "monthly_cost_usd": s.monthly_cost_usd, "usage": usage, "analysis": rec, "savings": sav})
        out_deps.append({"id": str(dep.id), "site_name": dep.site_name, "tier": dep.tier, "status": dep.status.value,
                         "usage_run": {"id": str(run.id), "finished_at": run.finished_at} if run else None, "servers": servers})
    all_servers = [s for d in out_deps for s in d["servers"]]
    return {"generated_at": utcnow(), "deployments": out_deps,
            "providers": provider_comparison(all_servers, cats) if all_servers else [],
            "totals": {k: round(v, 2) if isinstance(v, float) else v for k, v in totals.items()},
            "prices_from": sorted({f"{LABELS.get(c.provider, c.provider)} {c.region} ({c.fetched_at:%Y-%m-%d}"
                                   + (", entered" if (c.meta or {}).get("manual") else "") + ")" for c in cats if c.fetched_at})}


def _money(v) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"


def to_markdown(rep: dict, client_name: str) -> str:
    t = rep["totals"]
    lines = [f"# Cost optimization report: {client_name}", "",
             f"Generated {rep['generated_at']:%Y-%m-%d %H:%M} UTC by Launchpad (8848 Digital LLP).", "",
             f"- Current monthly cost (servers with a known cost: {t['known']}): **{_money(t['current'])}**",
             f"- Potential saving, resizing on the same provider: **{_money(t['same_provider'])}/month**",
             f"- Potential saving, best price on any compared provider: **{_money(t['cheapest'])}/month**", "",
             "Prices: " + (", ".join(rep["prices_from"]) or "none cached") + ". On-demand list prices, before tax and discounts.", ""]
    for d in rep["deployments"]:
        when = d["usage_run"]["finished_at"] if d["usage_run"] else None
        lines += [f"## {d['site_name']} (Tier {d['tier']})", "",
                  f"Usage collected: {when:%Y-%m-%d %H:%M} UTC" if isinstance(when, datetime) else "Usage collected: never", "",
                  "| Server | Now | CPU avg / p95 | Memory avg / p95 | Findings | Recommended | Current $/mo | Same provider | Cheapest |",
                  "|---|---|---|---|---|---|---:|---|---|"]
        for s in d["servers"]:
            u, a, sv = s["usage"] or {}, s["analysis"], s["savings"]
            cpu, mem = u.get("cpu") or {}, u.get("mem") or {}
            rec = a.get("recommended")
            sp, ch = sv.get("same_provider"), sv.get("cheapest")
            rec_txt = "{} vCPU / {} GB".format(rec["vcpu"], rec["ram_gb"]) if rec else "keep"
            sp_txt = "{} {} (save {})".format(sp["sku"], _money(sp["monthly"]), _money(sp.get("saving"))) if sp else "-"
            ch_txt = "{} {} {}".format(ch["label"], ch["sku"], _money(ch["monthly"])) if ch else "-"
            lines.append(
                f"| {s['hostname']} | {a['current']['vcpu']} vCPU / {a['current']['ram_gb']} GB | "
                f"{cpu.get('avg', '-')}% / {cpu.get('p95', '-')}% | {mem.get('avg', '-')}% / {mem.get('p95', '-')}% | "
                f"{', '.join(a['flags'])} | {rec_txt} | {_money(sv['current_monthly'])} | {sp_txt} | {ch_txt} |")
        lines.append("")
        for s in d["servers"]:
            if s["analysis"]["notes"]:
                u = s["usage"] or {}
                lines += [f"**{s['hostname']}**: " + " ".join(s["analysis"]["notes"])
                          + (f" (window {u.get('window_days')} days, {u.get('cpu', {}).get('samples', 0)} samples, "
                             f"from {u.get('source')})" if u else ""), ""]
    if rep.get("providers"):
        lines += ["## The whole environment on each provider", "",
                  "Right-sized where recommended, otherwise the current size; nearest instance per server.", "",
                  "| Provider | Region | Monthly | Saving vs now |", "|---|---|---:|---:|"]
        for p in rep["providers"]:
            lines.append(f"| {p['label']}{' (entered prices)' if p['entered'] else ''} | {p['region']} | {_money(p['monthly'])} | "
                         f"{_money(p['saving'])} |")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- usage runs


def create_run(db: Session, dep: Deployment, user) -> Run:
    run = Run(deployment_id=dep.id, kind=RunKind.usage, status=RunStatus.pending, requested_by_id=user.id if user else None)
    run.steps = [RunStep(position=1, name="Collect usage (sysstat, node_exporter)")]
    db.add(run)
    db.flush()
    return run


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    dep, step = run.deployment, run.steps[0]
    run.status, run.started_at = RunStatus.running, utcnow()
    step.status, step.started_at = RunStepStatus.running, utcnow()
    db.commit()
    masker, reports, lines = Masker(), {}, []

    def on_event(event: dict) -> None:
        data = event.get("event_data", {}) or {}
        if event.get("event") == "playbook_on_task_start":
            lines.append(f"TASK [{data.get('task', '')}]")
        if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
            reports[data.get("host")] = (data.get("res") or {}).get("msg", {})
            lines.append(f"ok: [{data.get('host')}] usage report received")
        elif event.get("event") in ("runner_on_failed", "runner_on_unreachable"):
            lines.append(masker(event.get("stdout") or ""))

    try:
        key = ssh_keys.private_key_secret(db, dep.client_id)
        if key is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key, purpose=f"usage run {run.id}")
        masker.add(private_key)
        db.commit()
        playbook = str(get_settings().ansible_dir / "playbooks" / "usage.yml")
        outcome = runner(playbook, deploy.build_inventory(dep), private_key, extravars={"lp_usage_days": USAGE_DAYS},
                         on_event=on_event, timeout=900)
        del private_key
        servers = []
        for s in sorted(dep.servers, key=lambda x: x.hostname):
            rep = reports.get(s.hostname)
            entry = {"hostname": s.hostname, "address": preflight.ssh_address(s), "usage": summarize_usage(rep) if rep else None}
            if not rep:
                entry["error"] = preflight._ssh_hint(outcome.unreachable.get(s.hostname, ""), s) if s.hostname in outcome.unreachable else "No report"  # noqa: SLF001
            servers.append(entry)
        run.result = {"servers": servers, "days": USAGE_DAYS}
        ok = all(e["usage"] for e in servers)
        run.status = RunStatus.succeeded if ok else RunStatus.failed
        run.error_summary = None if ok else "; ".join(f"{e['hostname']}: {e.get('error')}" for e in servers if not e["usage"])[:1000]
        step.status = RunStepStatus.succeeded if ok else RunStepStatus.failed
    except Exception as exc:  # noqa: BLE001
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status, run.error_summary = RunStatus.failed, msg[:1000]
        step.status, step.error_message = RunStepStatus.failed, msg[:1000]
    finally:
        step.log = "\n".join(lines)
        run.finished_at = step.finished_at = utcnow()
        db.commit()
    return run
