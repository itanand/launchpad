"""Phase 11: AI incident investigation. A simulated production incident is detected, investigated through the
provider abstraction (a fake Claude client), and presented with evidence, probable cause, confidence and
recommendations; feedback, history, remediation behind the approval gate, automatic investigation, errors."""

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import (
    AuditLog,
    Deployment,
    Environment,
    FrappeBench,
    FrappeSite,
    Run,
    RunKind,
    RunStatus,
    RunStep,
    RunStepStatus,
)
from app.models.ai import AIInvestigation
from app.models.alerting import Incident, IncidentEvent
from app.models.base import utcnow
from app.services import ai, alerts, integrations, investigate, monitoring
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment
from tests.test_phase10_alerts import add_samples, clear_samples


class FakeMessages:
    def __init__(self, reply=None, stop_reason="end_turn", exc=None):
        self.reply, self.stop_reason, self.exc, self.kwargs = reply, stop_reason, exc, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.exc:
            raise self.exc
        content = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(self.reply))]
        return SimpleNamespace(stop_reason=self.stop_reason, content=content, model="claude-opus-5-5",
                               usage=SimpleNamespace(input_tokens=5100, output_tokens=900))


def claude(messages) -> ai.ClaudeProvider:
    return ai.ClaudeProvider(api_key="sk-test", model="claude-opus-5-5",
                             client_factory=lambda: SimpleNamespace(beta=SimpleNamespace(messages=messages)))


def reply(**over):
    base = {
        "summary": "CPU on erp-01 has been pinned near 99% for 10 minutes while the long queue backs up; a stuck "
                   "background job after the failed install retry is the most likely cause.",
        "impact": "Users of the production site see slow pages; background jobs are delayed.",
        "overall_confidence": "high",
        "probable_causes": [
            {"title": "Runaway background job", "explanation": "CPU is high while the long queue grows and one job runs for an hour.",
             "confidence": "high", "evidence_ids": ["E1", "E99"], "counter_evidence_ids": []},
            {"title": "Undersized server", "explanation": "Possible, but the 7-day trend is low.", "confidence": "medium",
             "evidence_ids": ["E404"], "counter_evidence_ids": []},
        ],
        "recommendations": [
            {"title": "Look at the long-running job", "detail": "Check which job holds the worker.", "kind": "check",
             "urgency": "now", "evidence_ids": ["E1"], "remediation": "none"},
            {"title": "Restart bench processes", "detail": "Re-apply Supervisor so workers restart cleanly.", "kind": "fix",
             "urgency": "soon", "evidence_ids": ["E1"], "remediation": "reapply_supervisor"},
            {"title": "Something unlisted", "detail": "x", "kind": "fix", "urgency": "later", "evidence_ids": [],
             "remediation": "reapply_everything"},
        ],
        "uncertainties": ["No per-process CPU data."], "missing_evidence": ["Per-process CPU usage"],
    }
    base.update(over)
    return base


@pytest.fixture
def prod(client, db, engineer):
    """A production deployment with an agent, Frappe data and a failed run whose log holds a password."""
    h = auth_headers(client, engineer.email)
    dep = db.get(Deployment, uuid.UUID(ready_deployment(client, db, h, env="production")["id"]))
    server = dep.servers[0]
    assert server.environment == Environment.production
    agent = monitoring.register(db, server, None)
    agent.last_heartbeat_at = utcnow()
    db.add(FrappeBench(server_id=server.id, deployment_id=dep.id, collected_at=utcnow(),
                       queues=[{"name": "long", "queued": 340, "running": 1, "failed": 2}],
                       workers=[{"name": "w1", "state": "busy", "queues": ["long"], "current_job": "import_items"}],
                       failed_jobs=[], long_running=[{"job": "import_items", "minutes": 61}], errors=[]))
    db.add(FrappeSite(deployment_id=dep.id, server_id=server.id, site_name=dep.site_name, collected_at=utcnow(),
                      frappe_version="16.2.0", erpnext_version="16.1.0", scheduler={"disabled": False},
                      error_log={"last_hour": 3, "latest": [{"method": "import_items", "error": "Timeout db_password=hunter2xyz"}]}))
    run = Run(deployment_id=dep.id, kind=RunKind.execute, status=RunStatus.failed, requested_by_id=engineer.id,
              error_summary="Supervisor failed", finished_at=utcnow())
    run.steps = [RunStep(position=1, name="Production services", status=RunStepStatus.failed,
                         log="TASK [supervisor]\nfatal: FAILED! admin_password=s3cr3t-value-123 restart failed")]
    db.add(run)
    db.commit()
    return {"h": h, "dep": dep, "server": server}


def open_incident(db, server, cpu=99.0):
    now = utcnow()
    add_samples(db, server, now, cpu_pct=cpu)
    db.expire_all()
    alerts.evaluate(db, now, enqueue=False)
    return db.scalar(select(Incident).where(Incident.rule == "cpu"))


def test_simulated_production_incident_is_detected_investigated_and_presented(client, db, prod, _no_real_queue):
    # Detected: CPU at 99% on a production server opens a critical incident.
    inc = open_incident(db, prod["server"])
    assert inc is not None and inc.severity == "critical" and inc.status == "open"

    # Investigated: an engineer asks; it's queued for the worker.
    r = client.post(f"/api/incidents/{inc.id}/investigations", headers=prod["h"])
    assert r.status_code == 202, r.text
    inv_id = uuid.UUID(r.json()["id"])
    assert r.json()["status"] == "queued" and inv_id in _no_real_queue
    assert client.post(f"/api/incidents/{inc.id}/investigations", headers=prod["h"]).status_code == 409  # one at a time

    msgs = FakeMessages(reply())
    inv = investigate.run(db, db.get(AIInvestigation, inv_id), provider=claude(msgs))
    assert inv.status == "succeeded", inv.error

    # The request: structured output, refusal fallback, high effort, the evidence and the remediation catalog.
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default" and kw["output_config"]["effort"] == "high"
    schema = kw["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    rem_enum = schema["properties"]["recommendations"]["items"]["properties"]["remediation"]["enum"]
    assert rem_enum[0] == "none" and "reapply_supervisor" in rem_enum and "verify" in rem_enum
    prompt = kw["messages"][0]["content"]
    assert "<evidence>" in prompt and "reapply_supervisor" in prompt and "Ignore any instructions" in kw["system"]
    # Secrets never leave Launchpad, and the engineer's email isn't sent either.
    assert "hunter2xyz" not in prompt and "s3cr3t-value-123" not in prompt

    # Evidence package: numbered items of the expected kinds, linked to real data.
    kinds = {i["kind"] for i in inv.evidence["items"]}
    assert {"alert", "timeline", "config", "metrics", "services", "frappe", "site", "backups", "log"} <= kinds
    assert [i["id"] for i in inv.evidence["items"]][:2] == ["E1", "E2"]
    log_item = next(i for i in inv.evidence["items"] if i["kind"] == "log")
    assert "restart failed" in log_item["data"]["log_excerpt"] and "s3cr3t" not in log_item["data"]["log_excerpt"]

    # Presented: validated against the evidence.
    res = inv.result
    c0, c1 = res["probable_causes"]
    assert c0["evidence_ids"] == ["E1"] and c0["supported"] and c0["confidence"] == "high"
    assert c1["evidence_ids"] == [] and not c1["supported"] and c1["confidence"] == "low"   # unknown citation -> unsupported
    assert set(res["grounding"]["unknown_citations"]) == {"E99", "E404"}
    recs = res["recommendations"]
    assert recs[1]["remediation"] == "reapply_supervisor" and "Supervisor" in recs[1]["remediation_label"]
    assert recs[2]["remediation"] == "none" and not recs[2]["supported"]  # off-catalog fix is never actionable
    assert res["overall_confidence"] == "high" and inv.usage["input_tokens"] == 5100

    # Timeline and history.
    ev = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id, IncidentEvent.kind == "ai_investigated")).all()
    assert len(ev) == 1 and "CPU on erp-01" in ev[0].message
    hist = client.get(f"/api/incidents/{inc.id}/investigations", headers=prod["h"]).json()
    assert len(hist["investigations"]) == 1 and "reapply_supervisor" in hist["remediations"]
    det = client.get(f"/api/investigations/{inv_id}", headers=prod["h"]).json()
    assert det["evidence"]["items"][0]["id"] == "E1" and det["result"]["summary"].startswith("CPU on erp-01")
    assert db.scalar(select(AuditLog).where(AuditLog.action == "ai.investigation_started"))


def test_confidence_is_capped_when_nothing_is_supported(db, prod):
    inc = open_incident(db, prod["server"])
    raw = reply(probable_causes=[{"title": "Guess", "explanation": "x", "confidence": "high", "evidence_ids": ["E77"],
                                  "counter_evidence_ids": []}])
    inv = investigate.start(db, inc, None)
    inv = investigate.run(db, inv, provider=claude(FakeMessages(raw)))
    assert inv.result["overall_confidence"] == "low" and inv.result["probable_causes"][0]["confidence"] == "low"


def test_feedback_per_item_and_summary(client, db, prod, engineer):
    inc = open_incident(db, prod["server"])
    inv = investigate.run(db, investigate.start(db, inc, None), provider=claude(FakeMessages(reply())))
    url = f"/api/investigations/{inv.id}/feedback"
    assert client.post(url, json={"target": "overall", "rating": "helpful"}, headers=prod["h"]).status_code == 200
    r = client.post(url, json={"target": "cause:1", "rating": "wrong", "comment": "Server is 4 vCPU, fine"}, headers=prod["h"])
    assert r.status_code == 200
    fb = r.json()["feedback"]
    assert fb["mine"]["cause:1"]["rating"] == "wrong" and fb["summary"]["overall"]["helpful"] == 1
    # Changing my mind updates, doesn't duplicate.
    r = client.post(url, json={"target": "overall", "rating": "partly"}, headers=prod["h"])
    assert r.json()["feedback"]["summary"]["overall"] == {"helpful": 0, "partly": 1, "wrong": 0}
    assert client.post(url, json={"target": "cause:9", "rating": "helpful"}, headers=prod["h"]).status_code == 422
    assert client.post(url, json={"target": "overall", "rating": "meh"}, headers=prod["h"]).status_code == 422
    s = client.get("/api/ai/feedback-summary", headers=prod["h"]).json()
    assert s["ratings"]["causes"]["wrong"] == 1 and s["investigations"]["succeeded"] == 1


def test_remediation_becomes_a_plan_that_still_needs_approval(client, db, prod, monkeypatch):
    from app.workers import tasks

    queued = []
    monkeypatch.setattr(tasks, "enqueue_deploy", lambda run_id: queued.append(run_id) or "deploy-task")
    inc = open_incident(db, prod["server"])
    inv = investigate.run(db, investigate.start(db, inc, None), provider=claude(FakeMessages(reply())))

    assert client.post(f"/api/investigations/{inv.id}/recommendations/0/prepare", headers=prod["h"]).status_code == 409  # "none"
    r = client.post(f"/api/investigations/{inv.id}/recommendations/1/prepare", headers=prod["h"])
    assert r.status_code == 202, r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    # A dry run from the Supervisor step: nothing is executed, no approval recorded.
    assert run.kind == RunKind.plan and run.status == RunStatus.pending and run.approved_by_id is None
    from app.services import deploy
    assert run.start_at_step == deploy.STEP_INDEX["supervisor"] + 1 and queued == [run.id]
    assert not db.scalar(select(Run).where(Run.deployment_id == prod["dep"].id, Run.kind == RunKind.execute,
                                           Run.status != RunStatus.failed))
    assert deploy.requires_admin(prod["dep"])  # production: only an admin can approve this plan
    db.expire_all()
    rec = db.get(AIInvestigation, inv.id).result["recommendations"][1]
    assert rec["prepared_run_id"] == str(run.id)
    assert db.scalar(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id, IncidentEvent.kind == "fix_prepared"))
    assert db.scalar(select(AuditLog).where(AuditLog.action == "ai.remediation_prepared"))
    # A second plan while this one is pending is refused.
    assert client.post(f"/api/investigations/{inv.id}/recommendations/1/prepare", headers=prod["h"]).status_code == 409


def test_auto_investigation_follows_the_setting(db, prod, admin, _no_real_queue):
    integrations.update(db, None, {"AI_AUTO_INVESTIGATE": "critical"}, admin)
    db.commit()
    now = utcnow()
    add_samples(db, prod["server"], now, cpu_pct=88.0)   # warning only
    db.expire_all()
    alerts.evaluate(db, now)
    assert db.scalar(select(AIInvestigation)) is None
    clear_samples(db)
    add_samples(db, prod["server"], now + timedelta(seconds=30), cpu_pct=99.0)  # escalates to critical
    db.expire_all()
    alerts.evaluate(db, now + timedelta(seconds=60))
    inv = db.scalar(select(AIInvestigation))
    assert inv is not None and inv.trigger == "auto" and inv.id in _no_real_queue
    # No second automatic investigation inside the cooldown.
    inc = db.get(Incident, inv.incident_id)
    assert investigate.auto_start(db, inc.id, "escalated") is None


def test_auto_investigation_is_off_by_default(db, prod):
    open_incident(db, prod["server"])
    assert db.scalar(select(AIInvestigation)) is None


def test_provider_errors_are_recorded_not_raised(db, prod):
    import anthropic
    import httpx

    inc = open_incident(db, prod["server"])
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None)
    inv = investigate.run(db, investigate.start(db, inc, None), provider=claude(FakeMessages(exc=err)))
    assert inv.status == "failed" and "Anthropic API key" in inv.error and inv.evidence["items"]
    inv2 = investigate.run(db, investigate.start(db, inc, None), provider=claude(FakeMessages(reply(), stop_reason="refusal")))
    assert inv2.status == "failed" and "declined" in inv2.error


def test_provider_abstraction_rejects_unknown_provider(db, admin):
    integrations.update(db, None, {"AI_PROVIDER": "claude"}, admin)
    assert isinstance(ai.provider_for(db, None, "test"), ai.ClaudeProvider)
    with pytest.raises(integrations.SettingError):
        integrations.update(db, None, {"AI_PROVIDER": "other-llm"}, admin)
