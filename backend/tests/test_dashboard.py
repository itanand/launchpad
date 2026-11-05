"""Dashboard summary: counts, attention items (approval / failed install), health and recent runs."""

from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment, runner  # noqa: F401  (fixture)


def test_summary_counts_attention_and_health(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    empty = client.get("/api/dashboard/summary", headers=h).json()
    assert empty["counts"]["deployments"] == 0 and empty["attention"] == []

    dep = ready_deployment(client, db, h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert s["counts"]["deployments"] == 1 and s["counts"]["servers"] == 1 and s["by_tier"]["1"] == 1
    assert [a["kind"] for a in s["attention"]] == ["approval"] and s["attention"][0]["run_id"] == plan["id"]

    runner.fail_in = "bench"
    client.post(f"/api/runs/{plan['id']}/approve", headers=h)
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert [a["kind"] for a in s["attention"]] == ["failed_install"]
    assert "Python, Node.js" in s["attention"][0]["text"]
    assert s["recent_runs"][0]["kind"] == "execute" and s["runs_7d"]["failed"] == 1
    assert len(s["pricing"]) == 5

    runner.fail_in = None
    plan2 = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    client.post(f"/api/runs/{plan2['id']}/approve", headers=h)
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert s["counts"]["reports"] == 1
    assert s["health"]["unverified"] == 1  # verification queued, not run in tests
    assert all(a["kind"] != "failed_install" for a in s["attention"])
