"""Maintenance windows per client (Phase 16, docs/decisions.md D29).

A client can agree weekly windows, for example "Saturday 22:00, 4 hours" in its own time zone. Approved changes on
production (installs and resumes, day-2 changes, migrations, hardening) then start only inside a window: approved
outside one, the run waits for the next window (queued with that start time) and refuses to start if the window has
closed by the time a worker picks it up. An admin can override, which is recorded on the run and in the audit log.

Patch runs keep their own downtime window, recorded on each approval (D27). Rollbacks of a migration are exempt: they
are the way out of a failed cutover. A client without windows has no restriction.
"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.models import Client, Deployment, Run, User, UserRole
from app.models.base import utcnow

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MIN_MINUTES, MAX_MINUTES = 30, 720
MAX_WINDOWS = 14
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class WindowError(Exception):
    pass


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def validate(windows: list[dict], tz: str) -> list[dict]:
    """Clean and check the windows a user entered. Raises WindowError."""
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise WindowError(f"Unknown time zone {tz!r}. Use a name like Asia/Kolkata or UTC") from None
    if len(windows) > MAX_WINDOWS:
        raise WindowError(f"At most {MAX_WINDOWS} windows")
    out = []
    for i, w in enumerate(windows, 1):
        days = sorted({int(d) for d in w.get("days") or []})
        if not days or any(d < 0 or d > 6 for d in days):
            raise WindowError(f"Window {i}: pick at least one day")
        start = str(w.get("start") or "")
        if not HHMM.match(start):
            raise WindowError(f"Window {i}: the start must be HH:MM (24-hour)")
        minutes = int(w.get("minutes") or 0)
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise WindowError(f"Window {i}: the length must be {MIN_MINUTES}-{MAX_MINUTES} minutes")
        out.append({"days": days, "start": start, "minutes": minutes})
    return out


def describe(client: Client) -> list[str]:
    return [f"{', '.join(DAY_NAMES[d][:3] for d in w['days'])} {w['start']} for {w['minutes'] // 60} h {w['minutes'] % 60:02d} min "
            f"({client.timezone or 'UTC'})" for w in client.maintenance_windows or []]


def _occurrences(client: Client, around: datetime, days_back: int = 1, days_ahead: int = 8):
    """(start, end) of every window occurrence near `around`, in UTC."""
    tz = zone(client.timezone)
    local = around.astimezone(tz)
    for w in client.maintenance_windows or []:
        hh, mm = (int(x) for x in w["start"].split(":"))
        for offset in range(-days_back, days_ahead + 1):
            day = (local + timedelta(days=offset)).date()
            if day.weekday() not in w["days"]:
                continue
            start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            yield start.astimezone(around.tzinfo), (start + timedelta(minutes=w["minutes"])).astimezone(around.tzinfo)


def current(client: Client, now: datetime) -> tuple[datetime, datetime] | None:
    for start, end in sorted(_occurrences(client, now)):
        if start <= now < end:
            return start, end
    return None


def next_window(client: Client, now: datetime) -> tuple[datetime, datetime] | None:
    upcoming = sorted((s, e) for s, e in _occurrences(client, now) if s > now)
    return upcoming[0] if upcoming else None


def applies(dep: Deployment) -> bool:
    from app.services import deploy  # noqa: PLC0415 — deploy imports this module

    return deploy.requires_admin(dep) and bool(dep.client.maintenance_windows)


def gate(dep: Deployment, user: User, override: bool = False, now: datetime | None = None) -> dict:
    """At approval: what to record on the run (mw_start/mw_end, mw_waits, mw_override). Raises WindowError.

    Keys start with mw_ so they never mix with a patch run's own downtime window (window_start/window_minutes, D27)."""
    now = now or utcnow()
    if not applies(dep):
        return {}
    if override:
        if user.role != UserRole.admin:
            raise WindowError("Only an admin can run a production change outside the client's maintenance window")
        return {"mw_override": True}
    cur = current(dep.client, now)
    if cur:
        start, end = cur
        return {"mw_start": start.isoformat(), "mw_end": end.isoformat()}
    nxt = next_window(dep.client, now)
    if nxt is None:
        raise WindowError("The client has no maintenance window in the next week. Check the windows on the client page")
    start, end = nxt
    return {"mw_start": start.isoformat(), "mw_end": end.isoformat(), "mw_waits": True}


def eta_of(run: Run) -> datetime | None:
    """When to queue an approved run: the window's start if it was approved outside the window, else now (None)."""
    params = run.params or {}
    return datetime.fromisoformat(params["mw_start"]) if params.get("mw_waits") and params.get("mw_start") else None


def check_at_start(run: Run, now: datetime | None = None) -> str | None:
    """At execution: an error message if the run must not start now, else None."""
    params = run.params or {}
    if params.get("mw_override") or not params.get("mw_start"):
        return None
    now = now or utcnow()
    start = datetime.fromisoformat(params["mw_start"])
    end = datetime.fromisoformat(params["mw_end"])
    if now < start - timedelta(minutes=1):
        return f"The maintenance window starts at {start.isoformat()}; the run waits for it"
    if now >= end:
        return "The maintenance window ended before the run could start. Approve it again for the next window"
    return None
