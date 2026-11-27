"""Incident notifications: email (SMTP) and Slack (incoming webhook).

Settings come from integration settings (per client, then all clients, then .env), group "Alert
notifications". The SMTP password and Slack webhook URL are secrets: encrypted, write-only in the UI,
every read audited, and masked out of anything stored (errors included).

What's sent: opened, escalated and reopened incidents at or above ALERT_NOTIFY_MIN_SEVERITY, and the
resolution of any incident that was notified. Each attempt is an incident timeline event (notified /
notify_failed), so the timeline shows who was told and when. Messages carry the title, target, value
and a link to the incident; never credentials.
"""

import smtplib
import ssl
import uuid
from email.message import EmailMessage

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Client
from app.models.alerting import Incident, IncidentEvent
from app.models.base import utcnow
from app.services import integrations
from app.services.masking import Masker

TIMEOUT = 15
RANK = {"warning": 1, "critical": 2}
KIND_TEXT = {"opened": "New", "escalated": "Escalated", "reopened": "Reopened", "resolved": "Resolved", "test": "Test"}


def _cfg(db: Session, client_id: uuid.UUID | None, masker: Masker) -> dict:
    v = lambda k, p=None: integrations.value(db, k, client_id, purpose=p)  # noqa: E731
    password = v("SMTP_PASSWORD", "alert email")
    webhook = v("SLACK_WEBHOOK_URL", "alert to Slack")
    masker.add(password)
    masker.add(webhook)
    return {
        "email_to": [x.strip() for x in (v("ALERT_EMAIL_TO") or "").split(",") if x.strip()],
        "smtp_host": v("SMTP_HOST"), "smtp_port": int(v("SMTP_PORT") or 587), "smtp_username": v("SMTP_USERNAME"),
        "smtp_password": password, "smtp_from": v("SMTP_FROM"), "smtp_security": (v("SMTP_SECURITY") or "starttls").lower(),
        "slack_webhook": webhook, "min_severity": (v("ALERT_NOTIFY_MIN_SEVERITY") or "critical").lower(),
    }


def _link(incident_id: uuid.UUID | None) -> str:
    from app.services.monitoring import public_url  # noqa: PLC0415

    base = public_url()
    return f"{base}/incidents/{incident_id}" if base and incident_id else ""


def _message(inc: Incident | None, kind: str, client_name: str | None) -> tuple[str, str]:
    if inc is None:
        return "[Launchpad] Test notification", "Alert notifications from Launchpad reach this channel."
    sev = inc.severity.upper()
    subject = f"[Launchpad] {KIND_TEXT.get(kind, kind)} {'' if kind == 'resolved' else sev + ': '}{inc.title}"
    lines = [inc.title, "", f"Client: {client_name or '-'}", f"Target: {inc.target}", f"Severity: {inc.severity}",
             f"Status: {inc.status}", f"Opened: {inc.opened_at:%Y-%m-%d %H:%M} UTC"]
    if inc.detail:
        lines += ["", inc.detail]
    link = _link(inc.id)
    if link:
        lines += ["", link]
    return subject, "\n".join(lines)


def _send_email(cfg: dict, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, cfg["smtp_from"] or cfg["smtp_username"], ", ".join(cfg["email_to"])
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg["smtp_security"] == "ssl":
        server = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], timeout=TIMEOUT, context=ctx)
    else:
        server = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=TIMEOUT)
    with server:
        if cfg["smtp_security"] == "starttls":
            server.starttls(context=ctx)
        if cfg["smtp_username"] and cfg["smtp_password"]:
            server.login(cfg["smtp_username"], cfg["smtp_password"])
        server.send_message(msg)
    return f"email to {len(cfg['email_to'])} recipient(s)"


def _send_slack(cfg: dict, subject: str, body: str) -> str:
    url = cfg["slack_webhook"]
    if not url.startswith("https://"):
        raise ValueError("The Slack webhook URL must start with https://")
    r = httpx.post(url, json={"text": f"*{subject}*\n{body}"}, timeout=TIMEOUT)
    if r.status_code >= 300:
        raise ValueError(f"Slack answered {r.status_code}: {r.text[:200]}")
    return "Slack"


def channels(cfg: dict) -> list[tuple[str, callable]]:
    out = []
    if cfg["email_to"] and cfg["smtp_host"]:
        out.append(("email", _send_email))
    if cfg["slack_webhook"]:
        out.append(("slack", _send_slack))
    return out


def deliver(db: Session, client_id: uuid.UUID | None, inc: Incident | None, kind: str) -> list[dict]:
    """Send to every configured channel. Returns [{channel, ok, detail}] with secrets masked."""
    masker = Masker()
    cfg = _cfg(db, client_id, masker)
    client = db.get(Client, client_id) if client_id else None
    subject, body = _message(inc, kind, client.name if client else None)
    results = []
    for name, fn in channels(cfg):
        try:
            results.append({"channel": name, "ok": True, "detail": fn(cfg, subject, body)})
        except Exception as exc:  # noqa: BLE001 - any delivery failure is recorded, never raised
            results.append({"channel": name, "ok": False, "detail": masker(f"{type(exc).__name__}: {exc}")[:500]})
    return results


def should_notify(db: Session, inc: Incident, kind: str, min_severity: str) -> bool:
    if kind == "resolved":
        # Tell the channel it's over only if it was told it started.
        return db.scalar(select(IncidentEvent.id).where(IncidentEvent.incident_id == inc.id, IncidentEvent.kind == "notified").limit(1)) is not None
    return RANK.get(inc.severity, 0) >= RANK.get(min_severity, 2)


def notify_incident(db: Session, incident_id: uuid.UUID, kind: str) -> list[dict]:
    inc = db.get(Incident, incident_id)
    if inc is None:
        return []
    min_sev = (integrations.value(db, "ALERT_NOTIFY_MIN_SEVERITY", inc.client_id) or "critical").lower()
    if not should_notify(db, inc, kind, min_sev):
        return []
    results = deliver(db, inc.client_id, inc, kind)
    for r in results:
        db.add(IncidentEvent(incident_id=inc.id, at=utcnow(), kind="notified" if r["ok"] else "notify_failed",
                             severity=inc.severity, message=f"{kind}: {r['detail']}", evidence={"channel": r["channel"]}))
    db.commit()
    return results


def send_new_location(db: Session, to: list[str], account: str, where: str, ip: str, at: str, agent: str) -> str:
    """Phase 20A: tell a user (and the admins, for an admin account) about a sign-in from a new place."""
    masker = Masker()
    cfg = _cfg(db, None, masker)
    if not cfg["smtp_host"]:
        return "no SMTP configured"
    cfg = {**cfg, "email_to": to}
    from app.services.monitoring import public_url  # noqa: PLC0415

    base = public_url()
    body = "\n".join([
        f"Your Launchpad account {account} was signed in to from a new place.", "",
        f"Where: {where}", f"IP address: {ip or '-'}", f"When: {at} UTC", f"Browser: {agent[:200] or '-'}", "",
        "If this was you, you don't need to do anything.",
        "If it wasn't: open Your account, sign out everywhere, change your password and check two-factor sign-in.",
        *([f"{base}/account"] if base else []),
    ])
    try:
        return _send_email(cfg, f"[Launchpad] New sign-in to {account} from {where}", body)
    except Exception as exc:  # noqa: BLE001
        return masker(f"failed: {type(exc).__name__}: {exc}")[:300]
