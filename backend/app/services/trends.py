"""Utilisation trends (Phase 12), from the monitoring agent's hourly rollups.

- monitoring_usage(): the last N days of one server in the shape optimize.analyze() takes, so servers
  watched by the agent (including existing setups Launchpad didn't build) get right-sizing without an
  SSH usage run. Percentiles are over hourly averages (sysstat runs use 10-minute averages).
- refresh(): per-server monthly aggregates, kept in server_monthly_usage forever (rollups are purged
  after MONITORING_ROLLUP_RETENTION_DAYS). Runs in the hourly monitoring maintenance, before the purge.
- disk_forecast(): a straight-line fit of the daily disk peak over the last 30 days, with the days left
  until 90% and 100%. Only when there are at least 7 days of data and the disk is actually growing.
"""

import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MetricRollup, MetricSample, Server, ServerMonthlyUsage
from app.models.base import utcnow

FORECAST_DAYS = 30
FORECAST_MIN_DAYS = 7


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def month_start(dt: datetime) -> datetime:
    dt = _aware(dt).astimezone(UTC)
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month(m: datetime) -> datetime:
    return (m.replace(day=28) + timedelta(days=4)).replace(day=1)


def prev_month(m: datetime) -> datetime:
    return (m - timedelta(days=1)).replace(day=1)


def parse_month(text: str | None, now: datetime | None = None) -> datetime:
    """"2026-10" -> 2026-10-01T00:00Z. Empty: the previous full month."""
    if not text:
        return prev_month(month_start(now or utcnow()))
    try:
        y, m = text.split("-")
        return datetime(int(y), int(m), 1, tzinfo=UTC)
    except (ValueError, TypeError):
        raise ValueError("month must look like 2026-10") from None


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))]


def _r(v: float | None, n: int = 1) -> float | None:
    return round(v, n) if v is not None else None


def _avg(vals: list[float]) -> float | None:
    return sum(vals) / len(vals) if vals else None


def _rollups(db: Session, server_id: uuid.UUID, start: datetime, end: datetime) -> list[MetricRollup]:
    return list(db.scalars(select(MetricRollup).where(MetricRollup.server_id == server_id, MetricRollup.hour >= start,
                                                      MetricRollup.hour < end).order_by(MetricRollup.hour)))


def _stats(values: list[float], peak: list[float] | None = None) -> dict:
    if not values:
        return {"avg": None, "p95": None, "max": None, "samples": 0}
    return {"avg": _r(_avg(values)), "p95": _r(pct(values, 0.95)), "max": _r(max(peak or values)), "samples": len(values)}


# --------------------------------------------------------------------------- usage for right-sizing


def monitoring_usage(db: Session, server: Server, days: int = 30, now: datetime | None = None) -> dict | None:
    """Usage over the last `days` days from the agent's hourly rollups, or None without any."""
    now = now or utcnow()
    rows = _rollups(db, server.id, now - timedelta(days=days), now)
    if not rows:
        return None
    cpu = [r.cpu_avg for r in rows if r.cpu_avg is not None]
    mem = [r.mem_avg for r in rows if r.mem_avg is not None]
    net = [((r.net_rx_avg or 0) + (r.net_tx_avg or 0)) / 1024 for r in rows if r.net_rx_avg is not None or r.net_tx_avg is not None]
    latest = db.scalar(select(MetricSample).where(MetricSample.server_id == server.id).order_by(MetricSample.collected_at.desc()))
    disk_size = latest.disk_total_gb if latest is not None else None
    disk_pct = next((r.disk_max for r in reversed(rows) if r.disk_max is not None), None)
    first, last = _aware(rows[0].hour), _aware(rows[-1].hour)
    return {
        "source": "monitoring agent",
        "window_hours": len(cpu),
        "window_days": round(len(cpu) / 24, 1),
        "from": first.isoformat(timespec="minutes"), "to": (last + timedelta(hours=1)).isoformat(timespec="minutes"),
        "cpu": _stats(cpu, [r.cpu_max for r in rows if r.cpu_max is not None]),
        "mem": _stats(mem, [r.mem_max for r in rows if r.mem_max is not None]),
        "net_kbps": {"avg": _r(_avg(net), 2), "p95": _r(pct(net, 0.95), 2), "max": _r(max(net), 2) if net else None,
                     "samples": len(net)},
        "node": {},
        "measured_vcpu": 0,
        "measured_ram_gb": round((latest.mem_total_mb or 0) / 1024, 1) if latest is not None and latest.mem_total_mb else 0,
        "disk_size_gb": _r(disk_size),
        "disk_used_gb": _r(disk_size * disk_pct / 100) if disk_size and disk_pct is not None else None,
    }


# --------------------------------------------------------------------------- monthly aggregates


def compute_month(db: Session, server_id: uuid.UUID, month: datetime, now: datetime | None = None) -> ServerMonthlyUsage | None:
    """(Re)compute one server-month from rollups. Returns None (and leaves any stored row) if no rollups."""
    now = now or utcnow()
    end = min(next_month(month), now)
    rows = _rollups(db, server_id, month, end)
    if not rows:
        return None
    cpu = [r.cpu_avg for r in rows if r.cpu_avg is not None]
    mem = [r.mem_avg for r in rows if r.mem_avg is not None]
    disk = [r.disk_max for r in rows if r.disk_max is not None]
    net = [((r.net_rx_avg or 0) + (r.net_tx_avg or 0)) / 1024 for r in rows]
    down: dict[str, int] = {}
    for r in rows:
        for k, v in (r.service_down or {}).items():
            down[k] = down.get(k, 0) + int(v or 0)
    row = db.scalar(select(ServerMonthlyUsage).where(ServerMonthlyUsage.server_id == server_id, ServerMonthlyUsage.month == month))
    if row is None:
        row = ServerMonthlyUsage(server_id=server_id, month=month)
        db.add(row)
    row.hours = len(rows)
    row.hours_in_period = max(1, int((end - month).total_seconds() // 3600))
    row.cpu_avg, row.cpu_p95 = _r(_avg(cpu)), _r(pct(cpu, 0.95))
    row.cpu_max = _r(max((r.cpu_max for r in rows if r.cpu_max is not None), default=None))
    row.mem_avg, row.mem_p95 = _r(_avg(mem)), _r(pct(mem, 0.95))
    row.disk_max, row.disk_last = _r(max(disk) if disk else None), _r(disk[-1] if disk else None)
    row.net_avg_kbps = _r(_avg(net), 2)
    row.service_down = down
    row.updated_at = utcnow()
    return row


def refresh(db: Session, now: datetime | None = None) -> int:
    """Recompute this month and last month for every server with rollups in that range. Idempotent."""
    now = now or utcnow()
    this = month_start(now)
    last = prev_month(this)
    ids = set(db.scalars(select(MetricRollup.server_id).where(MetricRollup.hour >= last).distinct()))
    n = 0
    for sid in ids:
        for m in (last, this):
            if compute_month(db, sid, m, now) is not None:
                n += 1
    return n


def month_out(r: ServerMonthlyUsage) -> dict:
    return {"month": month_start(r.month).strftime("%Y-%m"), "hours": r.hours, "hours_in_period": r.hours_in_period,
            "coverage_pct": round(100 * r.hours / r.hours_in_period, 1) if r.hours_in_period else None,
            "cpu_avg": r.cpu_avg, "cpu_p95": r.cpu_p95, "cpu_max": r.cpu_max, "mem_avg": r.mem_avg, "mem_p95": r.mem_p95,
            "disk_max": r.disk_max, "disk_last": r.disk_last, "net_avg_kbps": r.net_avg_kbps, "service_down": r.service_down or {}}


def months(db: Session, server_id: uuid.UUID, count: int = 12, until: datetime | None = None) -> list[dict]:
    """Stored monthly rows, oldest first, up to and including `until`'s month."""
    q = select(ServerMonthlyUsage).where(ServerMonthlyUsage.server_id == server_id)
    if until is not None:
        q = q.where(ServerMonthlyUsage.month <= month_start(until))
    rows = list(db.scalars(q.order_by(ServerMonthlyUsage.month.desc()).limit(count)))
    return [month_out(r) for r in reversed(rows)]


# --------------------------------------------------------------------------- disk forecast


def disk_forecast(db: Session, server: Server, now: datetime | None = None) -> dict | None:
    now = now or utcnow()
    rows = _rollups(db, server.id, now - timedelta(days=FORECAST_DAYS), now)
    daily: dict[str, float] = {}
    for r in rows:
        if r.disk_max is not None:
            day = _aware(r.hour).strftime("%Y-%m-%d")
            daily[day] = max(daily.get(day, 0.0), r.disk_max)
    if len(daily) < FORECAST_MIN_DAYS:
        return None
    days = sorted(daily)
    x0 = datetime.fromisoformat(days[0])
    xs = [(datetime.fromisoformat(d) - x0).days for d in days]
    ys = [daily[d] for d in days]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / var if var else 0.0
    current = ys[-1]
    latest = db.scalar(select(MetricSample).where(MetricSample.server_id == server.id).order_by(MetricSample.collected_at.desc()))
    size = (latest.disk_total_gb if latest is not None else None) or server.disk_gb
    out = {"days_of_data": len(days), "current_pct": round(current, 1), "growth_pct_per_day": round(slope, 3),
           "growth_gb_per_month": round(slope * 30 * size / 100, 1) if size else None, "days_to_90": None, "days_to_full": None}
    if slope > 0.01:
        out["days_to_90"] = max(0, int((90 - current) / slope)) if current < 90 else 0
        out["days_to_full"] = max(0, int((100 - current) / slope))
    return out
