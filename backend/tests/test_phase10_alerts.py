"""Phase 10 alerts and incidents: thresholds (per scope, validated, audited), evaluation of server, Frappe and
backup rules, deduplication, escalation, auto-resolve, reopen, manual actions, notifications, and the
central dashboard overview."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import AuditLog, Deployment, FrappeBackup, FrappeBench, FrappeSite, MetricSample
from app.models.alerting import Incident, IncidentEvent
from app.models.base import utcnow
from app.services import alerts, integrations, monitoring, notify
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment


@pytest.fixture
def env(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    server = dep.servers[0]
    agent = monitoring.register(db, server, None)
    agent.last_heartbeat_at = utcnow()
    db.commit()
    return {"h": h, "dep": dep, "server": server, "agent": agent, "client_id": dep.client_id}


def add_samples(db, server, now, minutes=10, **values):
    base = {"cpu_pct": 20.0, "mem_used_pct": 40.0, "disk_used_pct": 30.0,
            "services": {"mariadb": {"up": True}, "redis": {"up": True}, "nginx": {"up": True}, "supervisor": {"up": True}}}
    base.update(values)
    for m in range(minutes):
        db.add(MetricSample(server_id=server.id, collected_at=now - timedelta(minutes=m, seconds=5), received_at=now, **base))
    db.commit()


def clear_samples(db):
    db.query(MetricSample).delete()
    db.commit()


def incidents(db, rule=None):
    q = select(Incident)
    if rule:
        q = q.where(Incident.rule == rule)
    return db.scalars(q).all()


def events(db, inc):
    return [e.kind for e in db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id).order_by(IncidentEvent.at))]


def run(db, now):
    db.expire_all()
    return alerts.evaluate(db, now, enqueue=False)


# --------------------------------------------------------------------------- server rules + lifecycle


def test_cpu_incident_dedups_escalates_resolves_and_reopens(db, env):
    now = utcnow()
    add_samples(db, env["server"], now, cpu_pct=88.0)
    r = run(db, now)
    assert r["opened"] == 1
    inc = incidents(db, "cpu")[0]
    assert inc.severity == "warning" and inc.status == "open" and inc.threshold == 85 and "CPU 88%" in inc.title
    assert inc.evidence["samples"] and inc.evidence["window_minutes"] == 10

    # Same condition again: no new incident, occurrences counted.
    run(db, now + timedelta(seconds=60))
    assert len(incidents(db, "cpu")) == 1 and incidents(db, "cpu")[0].occurrences == 2

    # Escalates to critical: same incident, an event, a notification queued.
    clear_samples(db)
    add_samples(db, env["server"], now, cpu_pct=99.0)
    res = alerts.apply(db, alerts.findings(db, now), now)
    db.commit()
    inc = incidents(db, "cpu")[0]
    assert inc.severity == "critical" and inc.peak_severity == "critical"
    assert ("escalated" in events(db, inc)) and (inc.id, "escalated") in res["notify"]

    # Clears: resolved automatically.
    clear_samples(db)
    add_samples(db, env["server"], now, cpu_pct=10.0)
    assert run(db, now)["resolved"] == 1
    inc = incidents(db, "cpu")[0]
    assert inc.status == "resolved" and inc.resolution == "auto"

    # Comes back within 30 min: the same incident reopens.
    clear_samples(db)
    add_samples(db, env["server"], now + timedelta(minutes=5), cpu_pct=97.0)
    assert run(db, now + timedelta(minutes=5))["reopened"] == 1
    assert len(incidents(db, "cpu")) == 1
    inc = incidents(db, "cpu")[0]
    assert inc.status == "open" and inc.reopen_count == 1 and "reopened" in events(db, inc)

    # Resolved, then back after the reopen window: a new incident.
    later = now + timedelta(minutes=10)
    clear_samples(db)
    add_samples(db, env["server"], later, cpu_pct=10.0)
    run(db, later)
    much_later = later + timedelta(minutes=45)
    clear_samples(db)
    add_samples(db, env["server"], much_later, cpu_pct=97.0)
    env["agent"].last_heartbeat_at = much_later
    db.commit()
    run(db, much_later)
    assert len(incidents(db, "cpu")) == 2


def test_no_data_leaves_incident_open_and_disabled_rule_resolves(client, db, env, admin):
    now = utcnow()
    add_samples(db, env["server"], now, disk_used_pct=93.0)
    run(db, now)
    inc = incidents(db, "disk")[0]
    assert inc.severity == "critical"

    clear_samples(db)
    run(db, now)  # unknown: no samples in 15 min
    assert incidents(db, "disk")[0].status == "open"

    ah = auth_headers(client, admin.email)
    r = client.put("/api/alerts/rules", json={"rules": {"disk": {"enabled": False}}}, headers=ah)
    assert r.status_code == 200, r.text
    run(db, now)
    inc = incidents(db, "disk")[0]
    assert inc.status == "resolved" and "No longer evaluated" in db.scalars(select(IncidentEvent.message).where(
        IncidentEvent.incident_id == inc.id, IncidentEvent.kind == "resolved")).first()


def test_service_down_needs_every_sample_in_window(db, env):
    now = utcnow()
    down = {"mariadb": {"up": True}, "redis": {"up": False, "error": "refused"}, "nginx": {"up": True}, "supervisor": {"up": True}}
    add_samples(db, env["server"], now, minutes=3, services=down)
    run(db, now)
    inc = incidents(db, "service_down")
    assert len(inc) == 1 and inc[0].severity == "critical" and inc[0].title == "redis down on erp-01"
    assert inc[0].fingerprint.endswith(":redis")

    # One good sample inside the window clears it.
    db.add(MetricSample(server_id=env["server"].id, collected_at=now, received_at=now,
                        services={**down, "redis": {"up": True}}))
    db.commit()
    run(db, now)
    assert incidents(db, "service_down")[0].status == "resolved"


def test_agent_heartbeat(db, env):
    now = utcnow()
    env["agent"].last_heartbeat_at = now - timedelta(minutes=20)
    db.commit()
    run(db, now)
    inc = incidents(db, "agent_heartbeat")[0]
    assert inc.severity == "critical" and "20 min" in inc.title

    # Never reported: no alert. Revoked agent: incident resolved as no longer evaluated.
    monitoring.revoke(db, env["agent"], None)
    db.commit()
    run(db, now)
    assert incidents(db, "agent_heartbeat")[0].status == "resolved"


# --------------------------------------------------------------------------- Frappe + backup rules


def test_frappe_and_backup_rules(db, env):
    now = utcnow()
    srv, dep = env["server"], env["dep"]
    db.add(FrappeBench(server_id=srv.id, deployment_id=dep.id, collected_at=now - timedelta(minutes=1),
                       queues=[{"name": "default", "queued": 650, "running": 0, "failed": 2}], workers=[],
                       failed_jobs=[], long_running=[], errors=[]))
    db.add(FrappeSite(deployment_id=dep.id, server_id=srv.id, site_name="erp.acme.example", collected_at=now,
                      scheduler={"disabled": True}, error_log={"last_hour": 12, "last_day": 30, "latest": []},
                      scheduled_job_failures={"last_day": 0},
                      backup_info={"local_bytes": 0, "local_count": 0, "checker": {}, "offsite": {}}))
    db.commit()
    run(db, now)
    by_rule = {i.rule: i for i in incidents(db)}
    assert by_rule["workers"].severity == "critical"
    assert by_rule["queue_backlog"].severity == "critical" and by_rule["queue_backlog"].value == 650
    assert by_rule["scheduler"].severity == "critical" and "enable-scheduler" in by_rule["scheduler"].detail
    assert by_rule["app_errors"].severity == "warning"
    assert by_rule["backups"].severity == "critical" and "Database backup" in by_rule["backups"].title
    assert "failed_jobs" not in by_rule and "scheduled_job_failures" not in by_rule
    assert by_rule["backups"].site_id is not None

    # A stale probe: Frappe rules go unknown (incidents stay), the probe rule fires.
    later = now + timedelta(minutes=40)
    env["agent"].last_heartbeat_at = later
    db.commit()
    run(db, later)
    by_rule = {i.rule: i for i in incidents(db)}
    assert by_rule["workers"].status == "open"
    assert by_rule["frappe_probe"].severity == "warning"


# --------------------------------------------------------------------------- thresholds API


def test_rules_scopes_validation_and_audit(client, db, env, admin):
    h, cid = env["h"], str(env["client_id"])
    # Engineers can't change all-clients rules, but can change their client's.
    assert client.put("/api/alerts/rules", json={"rules": {"cpu": {"warn": 70, "crit": 80}}}, headers=h).status_code == 403
    for bad, msg in (({"warn": 90, "crit": 80}, "above"), ({"warn": 50, "crit": 120}, "between"),
                     ({"warn": None, "crit": None}, "turn the rule off"), ({"warn": 50, "crit": 80, "window_minutes": 500}, "window")):
        r = client.put("/api/alerts/rules", json={"client_id": cid, "rules": {"cpu": bad}}, headers=h)
        assert r.status_code == 422 and msg in r.json()["detail"], r.text
    assert client.put("/api/alerts/rules", json={"client_id": cid, "rules": {"nope": {}}}, headers=h).status_code == 422

    r = client.put("/api/alerts/rules", json={"client_id": cid, "rules": {"cpu": {"enabled": True, "warn_enabled": True, "warn": 95, "crit": 99, "window_minutes": 5}}}, headers=h)
    assert r.status_code == 200 and r.json()["changed"] == ["cpu"]
    cpu = next(x for x in r.json()["rules"] if x["key"] == "cpu")
    assert cpu["source"] == "client" and cpu["effective"]["crit"] == 99
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "alert.rules_updated"))
    assert entry.details["changes"][0]["after"]["crit"] == 99 and entry.details["changes"][0]["before"] is None

    # The client threshold applies: 97% CPU isn't an incident for this client.
    now = utcnow()
    add_samples(db, env["server"], now, cpu_pct=97.0)
    run(db, now)
    assert incidents(db, "cpu")[0].severity == "warning"

    # Admin sets all clients; the client's own row still wins until reset.
    ah = auth_headers(client, admin.email)
    client.put("/api/alerts/rules", json={"rules": {"cpu": {"warn": 50, "crit": 60}}}, headers=ah)
    got = client.get(f"/api/alerts/rules?client_id={cid}", headers=h).json()["rules"]
    assert next(x for x in got if x["key"] == "cpu")["source"] == "client"
    client.put("/api/alerts/rules", json={"client_id": cid, "rules": {"cpu": None}}, headers=h)
    got = client.get(f"/api/alerts/rules?client_id={cid}", headers=h).json()["rules"]
    assert next(x for x in got if x["key"] == "cpu")["source"] == "all clients"
    # State rules ignore threshold input.
    r = client.put("/api/alerts/rules", json={"rules": {"workers": {"enabled": True, "warn": 3}}}, headers=ah)
    assert r.status_code == 200 and next(x for x in r.json()["rules"] if x["key"] == "workers")["effective"]["warn"] is None


# --------------------------------------------------------------------------- incidents API


def test_incident_api_ack_note_resolve_and_reopen(client, db, env):
    h = env["h"]
    now = utcnow()
    add_samples(db, env["server"], now, mem_used_pct=98.0)
    run(db, now)
    lst = client.get("/api/incidents", headers=h).json()
    assert lst["total"] == 1 and lst["counts"]["critical"] == 1
    iid = lst["incidents"][0]["id"]
    assert lst["incidents"][0]["hostname"] == "erp-01" and lst["incidents"][0]["rule_label"] == "Memory usage"

    r = client.post(f"/api/incidents/{iid}/acknowledge", json={"note": "Looking"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "acknowledged" and r.json()["acknowledged_by"] == "engineer@8848digital.com"
    assert client.post(f"/api/incidents/{iid}/acknowledge", json={}, headers=h).status_code == 409
    assert client.post(f"/api/incidents/{iid}/notes", json={"note": " "}, headers=h).status_code == 422
    r = client.post(f"/api/incidents/{iid}/notes", json={"note": "Restarted the long worker"}, headers=h)
    assert [e["kind"] for e in r.json()["events"]] == ["opened", "acknowledged", "note"]
    assert r.json()["evidence"]["samples"]

    # Still acknowledged while it keeps firing.
    run(db, now + timedelta(seconds=60))
    assert client.get(f"/api/incidents/{iid}", headers=h).json()["status"] == "acknowledged"

    r = client.post(f"/api/incidents/{iid}/resolve", json={"note": "Fixed"}, headers=h)
    assert r.json()["status"] == "resolved" and r.json()["resolution"] == "manual"
    assert client.get("/api/incidents?status=resolved", headers=h).json()["total"] == 1
    # Resolved while the condition still holds: the next evaluation reopens it.
    run(db, now + timedelta(seconds=120))
    assert client.get(f"/api/incidents/{iid}", headers=h).json()["status"] == "open"

    actions = set(db.scalars(select(AuditLog.action)))
    assert {"incident.acknowledged", "incident.note_added", "incident.resolved"} <= actions
    assert client.get("/api/incidents?status=bogus", headers=h).status_code == 422
    assert client.get(f"/api/incidents/{uuid.uuid4()}", headers=h).status_code == 404


def test_evaluate_endpoint_queues_notifications(client, db, env, monkeypatch):
    from app.workers import tasks

    sent = []
    monkeypatch.setattr(tasks, "enqueue_notification", lambda iid, kind: sent.append(kind))
    add_samples(db, env["server"], utcnow(), disk_used_pct=95.0)
    r = client.post("/api/alerts/evaluate", headers=env["h"])
    assert r.status_code == 200 and r.json()["opened"] == 1 and sent == ["opened"]


# --------------------------------------------------------------------------- notifications


def test_notifications_respect_severity_mask_secrets_and_record_events(client, db, env, admin, monkeypatch):
    ah = auth_headers(client, admin.email)
    hook = "https://hooks.slack.com/services/T000/B000/supersecretwebhook"
    client.put("/api/integrations", json={"values": {"SLACK_WEBHOOK_URL": hook, "ALERT_EMAIL_TO": "ops@example.com",
                                                     "SMTP_HOST": "smtp.example.com", "SMTP_PASSWORD": "smtp-pass-123"}}, headers=ah)
    assert client.put("/api/integrations", json={"values": {"ALERT_NOTIFY_MIN_SEVERITY": "loud"}}, headers=ah).status_code == 422

    calls = []

    def fake_slack(cfg, subject, body):
        calls.append(("slack", subject, body))
        raise RuntimeError(f"POST {cfg['slack_webhook']} failed")

    def fake_email(cfg, subject, body):
        calls.append(("email", subject, body))
        return "email to 1 recipient(s)"

    monkeypatch.setattr(notify, "_send_slack", fake_slack)
    monkeypatch.setattr(notify, "_send_email", fake_email)

    now = utcnow()
    add_samples(db, env["server"], now, cpu_pct=88.0)  # warning
    run(db, now)
    inc = incidents(db, "cpu")[0]
    assert notify.notify_incident(db, inc.id, "opened") == []  # below the default (critical)
    assert notify.notify_incident(db, inc.id, "resolved") == []  # never notified, so no resolution message

    client.put("/api/integrations", json={"values": {"ALERT_NOTIFY_MIN_SEVERITY": "warning"}}, headers=ah)
    res = notify.notify_incident(db, inc.id, "opened")
    assert {r["channel"]: r["ok"] for r in res} == {"email": True, "slack": False}
    failed = next(r for r in res if r["channel"] == "slack")
    assert "supersecretwebhook" not in failed["detail"] and "********" in failed["detail"]
    kinds = events(db, inc)
    assert "notified" in kinds and "notify_failed" in kinds
    stored = " ".join(db.scalars(select(IncidentEvent.message)).all())
    assert "supersecretwebhook" not in stored and "smtp-pass-123" not in stored
    subject = calls[0][1]
    assert subject.startswith("[Launchpad] New WARNING: CPU") and "smtp-pass-123" not in calls[0][2]

    # Now notified, so the resolution goes out too.
    assert len(notify.notify_incident(db, inc.id, "resolved")) == 2

    # Test endpoint: audited, results returned.
    r = client.post("/api/alerts/test-notification", json={}, headers=env["h"])
    assert r.status_code == 200 and len(r.json()["results"]) == 2
    assert db.scalar(select(AuditLog).where(AuditLog.action == "alert.test_sent")) is not None
    # Secret reads for sending are audited.
    assert db.scalar(select(AuditLog).where(AuditLog.action == "secret.accessed")) is not None


def test_no_channels_configured_sends_nothing(db, env):
    assert notify.deliver(db, env["client_id"], None, "test") == []
    assert integrations.value(db, "ALERT_NOTIFY_MIN_SEVERITY") == "critical"


# --------------------------------------------------------------------------- dashboard overview


def test_overview(client, db, env):
    now = utcnow()
    srv, dep = env["server"], env["dep"]
    add_samples(db, srv, now, minutes=20, cpu_pct=99.0)
    db.add(FrappeBench(server_id=srv.id, deployment_id=dep.id, collected_at=now,
                       queues=[{"name": "default", "queued": 3, "running": 1, "failed": 0}],
                       workers=[{"name": "w1", "state": "busy"}, {"name": "w2", "state": "idle"}], failed_jobs=[], long_running=[], errors=[]))
    db.add(FrappeSite(deployment_id=dep.id, server_id=srv.id, site_name="erp.acme.example", collected_at=now,
                      scheduler={"last_run_at": now.isoformat()}, error_log={"last_hour": 0, "last_day": 0}))
    db.commit()
    run(db, now)
    r = client.get("/api/monitoring/overview", headers=env["h"])
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["totals"]["servers"] == 1 and o["totals"]["agents"] == {"online": 1}
    assert o["totals"]["incidents"]["critical"] >= 1
    s = o["servers"][0]
    assert s["hostname"] == "erp-01" and s["incidents"]["worst"] == "critical" and s["latest"]["cpu_pct"] == 99.0
    assert len(s["spark"]["cpu"]) == 36 and s["spark"]["cpu"][-1] == 99.0
    b = o["benches"][0]
    assert b["workers"] == 2 and b["busy"] == 1 and b["queued"] == 3 and b["schedulers"][0]["status"] == "ok"
    assert o["sites"][0]["site_name"] == "erp.acme.example" and o["backups"][0]["status"] == "unknown"
    assert o["incidents"][0]["severity"] == "critical"
    other = client.get(f"/api/monitoring/overview?client_id={uuid.uuid4()}", headers=env["h"]).json()
    assert other["totals"]["servers"] == 0 and other["incidents"] == []


def test_backup_evidence_with_files_is_stored(db, env):
    """Backup evidence carries file times (datetimes); it must still store as JSON."""
    now = utcnow()
    srv, dep = env["server"], env["dep"]
    site = FrappeSite(deployment_id=dep.id, server_id=srv.id, site_name="erp.acme.example", collected_at=now,
                      backup_info={"local_bytes": 10, "local_count": 1, "checker": {}, "offsite": {}})
    db.add(site)
    db.flush()
    db.add(FrappeBackup(site_id=site.id, name="old-database.sql.gz", kind="database", taken_at=now - timedelta(days=5), bytes=1000))
    db.commit()
    run(db, now)
    inc = incidents(db, "backups")[0]
    assert inc.severity == "critical" and inc.evidence["latest"][0]["name"] == "old-database.sql.gz"
    assert isinstance(inc.evidence["latest"][0]["taken_at"], str)
