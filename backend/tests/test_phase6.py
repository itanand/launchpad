"""Phase 6: Tier 2 and Tier 3 plans/installs (extra vars, inventory groups, primary app server)."""

from pathlib import Path

import yaml

from app.core.config import get_settings
from app.services import deploy
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment, runner  # noqa: F401  (fixture)
from tests.test_inventory import tier3


def test_tier3_multi_app_vars_and_inventory(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h, tier=3, servers=tier3(apps=3))
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert plan.status_code == 202, plan.text
    call = runner.calls[-1]
    assert call["playbook"].endswith("tier3.yml")
    ev_ = call["extravars"]
    assert ev_["lp_shared_files"] is True
    assert ev_["lp_primary_app_ip"] == "10.0.0.11"
    assert ev_["lp_secondary_app_ips"] == ["10.0.0.12", "10.0.0.13"]
    assert ev_["lp_app_private_ips"] == ["10.0.0.11", "10.0.0.12", "10.0.0.13"]
    assert ev_["lp_web_private_ips"] == ["10.0.0.5"]
    assert ev_["lp_db_host"] == ev_["lp_db_bind_address"] == "10.0.0.30"
    assert ev_["lp_db_login_scope"] == "%"
    assert ev_["lp_site_url"] == f"https://{dep['site_name']}"
    hosts = call["inventory"]["all"]["hosts"]
    assert hosts["app-01"]["lp_primary_app"] is True
    assert hosts["app-02"]["lp_primary_app"] is False and hosts["web-01"]["lp_primary_app"] is False
    assert hosts["app-02"]["lp_private_ip"] == "10.0.0.12"
    groups = call["inventory"]["all"]["children"]
    assert list(groups["web"]["hosts"]) == ["web-01"] and len(groups["app"]["hosts"]) == 3


def test_tier3_single_app_has_no_shared_files(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h, tier=3, servers=tier3(apps=1))
    client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    ev_ = runner.calls[-1]["extravars"]
    assert ev_["lp_shared_files"] is False and ev_["lp_secondary_app_ips"] == []
    assert ev_["lp_db_login_scope"] == "10.0.0.11"


def test_tier3_production_needs_admin(client, db, admin, engineer, runner):  # noqa: F811
    eh = auth_headers(client, engineer.email)
    servers = [{**s, "environment": "production"} for s in tier3(apps=2)]
    dep = ready_deployment(client, db, eh, tier=3, servers=servers)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=eh).json()
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=eh).status_code == 403
    ah = auth_headers(client, admin.email)
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=ah).status_code == 202


def _plays(name: str) -> list[dict]:
    return yaml.safe_load((Path(get_settings().ansible_dir) / "playbooks" / name).read_text(encoding="utf-8"))


def test_playbooks_cover_every_step_and_role_tags_match_steps():
    """Every role in the tier playbooks maps to a step and is tagged with that step's key (resume)."""
    steps = {k for k, _ in deploy.STEPS}
    for name in ("tier1.yml", "tier2.yml", "tier3.yml"):
        for play in _plays(name):
            for r in play.get("roles", []):
                step = deploy.ROLE_STEP.get(r["role"], r["role"])
                assert step in steps, (name, r["role"])
                assert r.get("tags") == [step], (name, r["role"], r.get("tags"))
            assert play.get("any_errors_fatal", True) is True or name == "tier1.yml"
    tier3_roles = [r["role"] for p in _plays("tier3.yml") for r in p.get("roles", [])]
    for role in ("web_proxy", "shared_files", "mariadb_client", "backups", "monitoring"):
        assert role in tier3_roles
    roles_dir = Path(get_settings().ansible_dir) / "roles"
    for role in set(tier3_roles):
        assert (roles_dir / role / "tasks" / "main.yml").exists(), role


def test_bench_path_includes_sbin():
    """bench finds nginx through the PATH; without /usr/sbin, `bench setup production` dies on `sudo None -t`."""
    tasks = (Path(get_settings().ansible_dir) / "roles" / "bench" / "tasks" / "main.yml").read_text(encoding="utf-8")
    path_line = next(line for line in tasks.splitlines() if line.strip().startswith("PATH:"))
    assert ":/usr/sbin:" in path_line


def test_sudoers_setup_runs_on_every_app_server():
    """`bench setup sudoers` needs certbot installed and must not sit in the secondary-only block."""
    ansible_dir = Path(get_settings().ansible_dir)
    assert "certbot" in yaml.safe_load((ansible_dir / "versions.yml").read_text(encoding="utf-8"))["common"]["production_packages"]
    tasks = yaml.safe_load((ansible_dir / "roles" / "supervisor" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    production = next(t for t in tasks if t["name"] == "Bench production setup")["block"]
    assert any("bench setup sudoers" in str(t.get("ansible.builtin.command")) for t in production)


def _supervisor_tasks():
    path = Path(get_settings().ansible_dir) / "roles" / "supervisor" / "tasks" / "main.yml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_supervisor_gate_fails_when_status_output_is_empty():
    """A crashed supervisor prints nothing on stdout; the site step must not start after that."""
    production = next(t for t in _supervisor_tasks() if t["name"] == "Bench production setup")["block"]
    gate = next(t for t in production if t["name"].startswith("Fail with the process list"))
    assert any("length) == 0" in str(cond) for cond in gate["when"])
    assert "stderr" in gate["ansible.builtin.fail"]["msg"]
    assert "lp_bench_status" in gate["ansible.builtin.fail"]["msg"]


def test_supervisor_role_repairs_pkg_resources_before_installing():
    names = [t["name"] for t in _supervisor_tasks()]
    assert names.index("Restore pkg_resources for supervisor") < names.index(
        "Install production services (nginx, supervisor, fail2ban, ansible; runbook)")
    assert names.index("Restart supervisor now that it can start") > names.index("Ensure nginx and supervisor are running")


def test_production_steps_run_in_order():
    """bench setup supervisor must come first, or bench's first setup production doesn't load the config."""
    production = next(t for t in _supervisor_tasks() if t["name"] == "Bench production setup")["block"]
    names = [t["name"] for t in production]
    index = lambda prefix: next(i for i, n in enumerate(names) if n.startswith(prefix))  # noqa: E731
    assert index("Generate the nginx config") < index("Generate the supervisor config") < index("Set up production")
    assert index("Set up production") < index("Restart nginx after production setup")
    assert index("Set up production") < index("Ensure Redis and supervisor are running")
    for name in ("Generate the nginx config", "Generate the supervisor config"):
        assert "--yes" in production[index(name)]["ansible.builtin.command"]["cmd"]


def test_lets_encrypt_is_non_interactive_and_resumable():
    path = Path(get_settings().ansible_dir) / "roles" / "nginx_ssl" / "tasks" / "main.yml"
    tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
    ssl_block = next(t for t in tasks if t["name"] == "Let's Encrypt on this server (Tier 1/2)")["block"]
    setup = next(t for t in ssl_block if t["name"] == "Let's Encrypt setup")
    issue = setup["block"][0]["ansible.builtin.command"]
    # Bench asks before overwriting nginx.conf; a guard on the certificate alone can't resume after that.
    assert issue["stdin"].startswith("y")
    assert "creates" not in issue
    assert any("Renew lets-encrypt every month" in str(cond) for cond in setup["when"])
    # Bench stops nginx first, so a failure mustn't leave it stopped.
    assert setup["always"][0]["ansible.builtin.service"] == {"name": "nginx", "state": "started"}


def test_frappe_user_gets_passwordless_sudo():
    path = Path(get_settings().ansible_dir) / "roles" / "common" / "tasks" / "main.yml"
    tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
    copy = next(t for t in tasks if "passwordless sudo" in t["name"])["ansible.builtin.copy"]
    assert "NOPASSWD:ALL" in copy["content"]
    assert "visudo" in copy["validate"]
    # Must sort after bench's /etc/sudoers.d/frappe, and sudo skips names with a dot.
    name = copy["dest"].rsplit("/", 1)[1].replace("{{ lp_c.frappe_user }}", "frappe")
    assert name > "frappe" and "." not in name


def test_node_is_on_the_system_path_for_socketio():
    """Supervisor runs `bench socketio`, which needs node on the PATH; nvm's directory isn't."""
    production = next(t for t in _supervisor_tasks() if t["name"] == "Bench production setup")["block"]
    names = [t["name"] for t in production]
    link = production[names.index("Put Node.js and Yarn on the system PATH")]
    assert "node" in link["loop"] and link["ansible.builtin.file"]["dest"] == "/usr/local/bin/{{ item }}"
    assert names.index("Put Node.js and Yarn on the system PATH") < next(i for i, n in enumerate(names) if n.startswith("Set up production"))


def test_processes_are_repaired_once_before_the_install_fails():
    production = next(t for t in _supervisor_tasks() if t["name"] == "Bench production setup")["block"]
    names = [t["name"] for t in production]
    assert names.index("Wait until every bench process is RUNNING") < names.index("Repair the bench processes")
    assert names.index("Repair the bench processes") < names.index("Note the latest bench process status")
    assert names.index("Note the latest bench process status") < next(i for i, n in enumerate(names) if n.startswith("Fail with"))
    repair = production[names.index("Repair the bench processes")]["block"]
    commands = [str(t.get("ansible.builtin.command", {}).get("cmd")) for t in repair]
    assert commands[:4] == ["bench setup supervisor --user {{ lp_c.frappe_user }} --yes", "bench setup redis",
                            "supervisorctl reload", "bench restart"]
    # Regenerating would undo the shared-Redis binding and the secondary's scheduler removal.
    for task in repair[:2]:
        assert "lp_shared_redis" in task["when"] and "lp_secondary" in task["when"]
