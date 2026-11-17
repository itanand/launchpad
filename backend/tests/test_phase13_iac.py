"""Phase 13 infrastructure as code: cloud accounts, stack validation, rendering (static code + generated
values only), plan -> approval -> apply with a fake Terraform, outputs into deployments, destroy."""

import io
import json
import re
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Client, Deployment, Intake, Secret
from app.models.base import utcnow
from app.models.iac import InfraRun, InfraStack
from app.models.pricing import PriceCatalog
from app.schemas.intake import IntakeSpec
from app.services import crypto, iac, sizing
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client

AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
TF = get_settings().terraform_dir


@pytest.fixture
def setup(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    assert client.get(f"/api/clients/{c['id']}/ssh-key", headers=h).json()["public_key"]  # made with the client
    r = client.post(f"/api/clients/{c['id']}/cloud-accounts", headers=h, json=aws_account())
    assert r.status_code == 201, r.text
    return {"h": h, "client": c, "account": r.json()}


def aws_account(**kw):
    return {"provider": "aws", "name": "acme-prod", "default_region": "ap-south-1",
            "auth": {"access_key_id": "AKIAIOSFODNN7EXAMPLE"},
            "state": {"bucket": "acme-terraform-state", "region": "ap-south-1"}, "secret": AWS_SECRET, **kw}


def stack_body(setup, **kw):
    return {"client_id": setup["client"]["id"], "name": "erp-prod", "cloud_account_id": setup["account"]["id"], "tier": 2,
            "region": "ap-south-1", "environment": "staging", "site_name": "erp.acme.example",
            "ssh_cidrs": ["203.0.113.10/32"],
            "servers": [{"hostname": "erp-app-01", "roles": ["web", "app"], "instance_type": "t3.large", "vcpu": 2, "ram_gb": 8, "disk_gb": 60},
                        {"hostname": "erp-db-01", "roles": ["db"], "instance_type": "r6i.large", "vcpu": 2, "ram_gb": 16, "disk_gb": 100}],
            **kw}


class FakeTerraform:
    """Stands in for the terraform binary: records calls and environments, writes the plan file."""

    def __init__(self, changes=None, fail=None, echo_secret=False):
        self.calls, self.envs, self.fail, self.echo = [], [], fail or set(), echo_secret
        self.changes = changes if changes is not None else [
            {"address": "module.frappe.aws_instance.server[\"erp-app-01\"]", "type": "aws_instance", "change": {"actions": ["create"]}},
            {"address": "module.frappe.aws_vpc.this", "type": "aws_vpc", "change": {"actions": ["create"]}},
            {"address": "module.frappe.data.aws_ami.ubuntu", "type": "aws_ami", "change": {"actions": ["read"]}},
        ]

    def __call__(self, args, cwd: Path, env, on_line, timeout):
        cmd = args[1]
        self.calls.append(args[1:])
        self.envs.append(dict(env))
        assert (cwd / "terraform.tfvars.json").exists() and (cwd / "modules/frappe_stack/main.tf").exists()
        if cmd in self.fail:
            on_line(f"Error: {cmd} went wrong")
            return 1
        if self.echo and cmd not in ("show", "output"):
            on_line(f"debug: AWS_SECRET_ACCESS_KEY={env.get('AWS_SECRET_ACCESS_KEY')} key {env.get('AWS_SECRET_ACCESS_KEY')}")
        if cmd == "plan":
            (cwd / "tfplan").write_bytes(b"PLANFILE-" + ("destroy" if "-destroy" in args else "apply").encode())
            on_line("Plan: 2 to add, 0 to change, 0 to destroy.")
            return 2 if self.changes else 0
        if cmd == "show":
            on_line(json.dumps({"resource_changes": self.changes}))
        if cmd == "apply":
            assert (cwd / "tfplan").read_bytes().startswith(b"PLANFILE-")
            on_line("Apply complete!")
        if cmd == "output":
            on_line(json.dumps({"servers": {"value": {
                "erp-app-01": {"id": "i-1", "public_ip": "198.51.100.10", "private_ip": "10.40.0.10"},
                "erp-db-01": {"id": "i-2", "public_ip": "198.51.100.11", "private_ip": "10.40.0.11"}}},
                "dns_fqdn": {"value": ""}}))
        return 0


def latest_run(db, stack_id, kind):
    db.expire_all()
    return db.scalar(select(InfraRun).where(InfraRun.stack_id == uuid.UUID(stack_id), InfraRun.kind == kind).order_by(InfraRun.created_at.desc()))


def plan_and_run(client, db, h, stack_id, tf, mode="apply"):
    r = client.post(f"/api/infra/stacks/{stack_id}/plan?mode={mode}", headers=h)
    assert r.status_code == 201, r.text
    run = db.get(InfraRun, uuid.UUID(r.json()["id"]))
    iac.execute(db, run, runner=tf)
    db.expire_all()
    return db.get(InfraRun, run.id)


# --------------------------------------------------------------------------- the Terraform code itself


def test_roots_and_modules_agree_and_versions_are_pinned_once():
    v = json.loads((TF / "versions.json").read_text())
    for p in ("aws", "azure", "gcp"):
        assert (TF / "roots" / p / "variables.tf").read_text() == (TF / "modules" / p / "variables.tf").read_text()
        root = (TF / "roots" / p / "main.tf").read_text()
        assert f'version = "{v["providers"][p]["version"]}"' in root and f'source  = "{v["providers"][p]["source"]}"' in root
        module = (TF / "modules" / p / "main.tf").read_text()
        # Every variable the root passes is declared, and the module outputs what Launchpad reads.
        for var in re.findall(r"= var\.(\w+)", root.split('module "frappe"')[1]):
            assert f'variable "{var}"' in (TF / "modules" / p / "variables.tf").read_text()
        assert 'output "servers"' in (TF / "modules" / p / "outputs.tf").read_text()
        assert "0.0.0.0/0" not in module.split("ssh")[1].split("}")[0]  # SSH rule never open to the world
    dockerfile = (TF.parent / "backend" / "Dockerfile").read_text()
    assert f"TERRAFORM_VERSION={v['terraform']}" in dockerfile


# --------------------------------------------------------------------------- cloud accounts


def test_cloud_accounts_validate_and_never_return_secrets(client, db, setup):
    h, cid = setup["h"], setup["client"]["id"]
    acc = setup["account"]
    assert acc["secret_set"] and AWS_SECRET not in json.dumps(acc)
    stored = db.scalar(select(Secret).where(Secret.name == f"cloud_account:{acc['id']}"))
    assert AWS_SECRET.encode() not in stored.ciphertext and crypto.decrypt(stored.ciphertext) == AWS_SECRET

    bad = [
        (aws_account(name="x1", auth={"access_key_id": "nope"}), "access_key_id"),
        (aws_account(name="x2", secret="short"), "too short"),
        (aws_account(name="x3", secret=None), "Enter the secret"),
        (aws_account(name="acme-prod"), "already has"),
        ({**aws_account(name="g1"), "provider": "gcp", "auth": {"project_id": "acme-erp-1"}, "state": {"bucket": "acme-tf"},
          "secret": '{"type": "authorized_user"}'}, "service account"),
        ({**aws_account(name="g2"), "provider": "gcp", "auth": {"project_id": "acme-erp-1"}, "state": {"bucket": "acme-tf"},
          "secret": json.dumps({"type": "service_account", "project_id": "other-proj", "private_key": "k", "client_email": "a@b"})}, "belongs to"),
        ({**aws_account(name="z1"), "provider": "azure", "auth": {"tenant_id": "x"}, "state": {}}, "tenant_id"),
        (aws_account(name="w1", provider="digitalocean"), "provider"),
    ]
    for body, msg in bad:
        r = client.post(f"/api/clients/{cid}/cloud-accounts", headers=h, json=body)
        assert r.status_code == 422 and msg in r.text, (msg, r.text)

    gkey = {"type": "service_account", "project_id": "acme-erp-1", "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
            "private_key_id": "kid123", "client_email": "launchpad@acme-erp-1.iam.gserviceaccount.com"}
    r = client.post(f"/api/clients/{cid}/cloud-accounts", headers=h, json={
        "provider": "gcp", "name": "acme-gcp", "default_region": "asia-south1", "auth": {"project_id": "acme-erp-1"},
        "state": {"bucket": "acme-tf-state"}, "secret": json.dumps(gkey)})
    assert r.status_code == 201 and r.json()["auth"]["client_email"].startswith("launchpad@") and "PRIVATE KEY" not in r.text

    # Update without a secret keeps it; the change is audited without values.
    r = client.put(f"/api/cloud-accounts/{acc['id']}", headers=h, json={**aws_account(default_region="ap-south-2"), "secret": None})
    assert r.status_code == 200 and r.json()["default_region"] == "ap-south-2"
    assert crypto.decrypt(db.scalar(select(Secret).where(Secret.name == f"cloud_account:{acc['id']}")).ciphertext) == AWS_SECRET
    actions = set(db.scalars(select(AuditLog.action)))
    assert {"cloud_account.created", "cloud_account.updated"} <= actions
    assert AWS_SECRET not in json.dumps([a.details for a in db.scalars(select(AuditLog))])


# --------------------------------------------------------------------------- stacks


def test_stack_validation(client, setup):
    h = setup["h"]
    cases = [
        ({"tier": 1}, "Tier 1 needs"),
        ({"servers": [stack_body(setup)["servers"][0], {**stack_body(setup)["servers"][0], "roles": ["db"]}]}, "used twice"),
        ({"ssh_cidrs": ["0.0.0.0/0"]}, "whole internet"),
        ({"ssh_cidrs": []}, "allowed to SSH"),
        ({"network_cidr": "8.8.0.0/16"}, "private IPv4"),
        ({"dns": {"zone": "other.example"}}, "isn't inside the zone"),
        ({"name": "Bad Name!"}, "lowercase"),
        ({"servers": [{**stack_body(setup)["servers"][0], "disk_gb": 10}, stack_body(setup)["servers"][1]]}, "greater than or equal"),
        ({"cloud_account_id": str(uuid.uuid4())}, "cloud accounts"),
    ]
    for kw, msg in cases:
        r = client.post("/api/infra/stacks/validate", headers=h, json=stack_body(setup, **kw))
        assert r.status_code == 200 and not r.json()["valid"] and msg in r.text, (kw, r.text)
        r = client.post("/api/infra/stacks", headers=h, json=stack_body(setup, **kw))
        assert r.status_code == 422, (kw, r.text)
    r = client.post("/api/infra/stacks/validate", headers=h, json=stack_body(setup))
    assert r.json() == {"valid": True, "errors": []}
    r = client.post("/api/infra/stacks", headers=h, json=stack_body(setup))
    assert r.status_code == 201 and r.json()["status"] == "draft" and r.json()["state_key"].startswith("launchpad/acme/erp-prod-")
    assert client.post("/api/infra/stacks", headers=h, json=stack_body(setup)).status_code == 422  # same name


def test_render_writes_only_values_and_no_secrets(client, db, setup, monkeypatch):
    monkeypatch.setattr(get_settings(), "iac_ssh_allowed_cidrs", "43.204.144.207")
    st = client.post("/api/infra/stacks", headers=setup["h"], json=stack_body(setup, dns={"zone": "acme.example"})).json()
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    c = db.get(Client, stack.client_id)
    files = iac.render(stack, c)
    assert set(files) >= {"main.tf", "variables.tf", "modules/frappe_stack/main.tf", "terraform.tfvars.json", "backend.hcl"}
    for name in files:  # everything except the two value files is the repo's static code, byte for byte
        if name not in ("terraform.tfvars.json", "backend.hcl"):
            src = TF / ("modules/aws/" + name.split("/")[-1] if name.startswith("modules/") else f"roots/aws/{name}")
            assert files[name] == src.read_text(encoding="utf-8")
    v = json.loads(files["terraform.tfvars.json"])
    assert v["name"] == "lp-erp-prod" and v["ssh_user"] == "ubuntu" and v["ssh_public_key"].startswith("ssh-ed25519 ")
    assert v["ssh_cidrs"] == ["203.0.113.10/32", "43.204.144.207/32"]
    assert v["servers"]["erp-db-01"] == {"roles": ["db"], "instance_type": "r6i.large", "disk_gb": 100}
    assert v["web_server"] == "erp-app-01" and v["dns_record"] == "erp.acme.example" and v["dns_zone"] == "acme.example"
    assert 'use_lockfile = true' in files["backend.hcl"] and stack.state_key in files["backend.hcl"]
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/infra/stacks/{st['id']}/terraform.zip", headers=setup["h"]).content))
    names = z.namelist()
    assert "erp-prod/README.md" in names and "erp-prod/.gitignore" in names
    everything = "".join(z.read(n).decode() for n in names) + json.dumps(files)
    assert AWS_SECRET not in everything and "AKIAIOSFODNN7EXAMPLE" not in everything
    assert db.scalar(select(AuditLog).where(AuditLog.action == "infra.code_downloaded")) is not None


def test_gcp_and_azure_specifics(client, db, setup):
    h, cid = setup["h"], setup["client"]["id"]
    gkey = {"type": "service_account", "project_id": "acme-erp-1", "private_key": "pk", "client_email": "a@acme-erp-1.iam.gserviceaccount.com"}
    g = client.post(f"/api/clients/{cid}/cloud-accounts", headers=h, json={
        "provider": "gcp", "name": "gcp", "default_region": "asia-south1", "auth": {"project_id": "acme-erp-1"},
        "state": {"bucket": "acme-tf-state"}, "secret": json.dumps(gkey)}).json()
    body = stack_body(setup, name="erp-gcp", cloud_account_id=g["id"], region="asia-south1", dns={"zone": "acme.example"})
    assert "managed zone" in client.post("/api/infra/stacks/validate", headers=h, json=body).text
    body["dns"]["zone_ref"] = "acme-zone"
    st = client.post("/api/infra/stacks", headers=h, json=body).json()
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    v = iac.tfvars(stack, db.get(Client, stack.client_id))
    assert v["project"] == "acme-erp-1" and all(re.fullmatch(r"[a-z0-9_-]+", x) for x in v["tags"].values())
    assert iac.backend_hcl(stack).startswith('bucket = "acme-tf-state"') and ".tfstate" not in iac.backend_hcl(stack)
    env = iac.provider_env(stack.account, json.dumps(gkey), stack.region)
    assert set(env) == {"GOOGLE_CREDENTIALS", "GOOGLE_PROJECT"}

    a = client.post(f"/api/clients/{cid}/cloud-accounts", headers=h, json={
        "provider": "azure", "name": "az", "default_region": "centralindia",
        "auth": {"tenant_id": str(uuid.uuid4()), "subscription_id": str(uuid.uuid4()), "client_id": str(uuid.uuid4())},
        "state": {"resource_group": "tfstate-rg", "storage_account": "acmetfstate", "container": "tfstate"},
        "secret": "azure-client-secret-value-123"}).json()
    st = client.post("/api/infra/stacks", headers=h, json=stack_body(setup, name="erp-az", cloud_account_id=a["id"], region="centralindia",
                                                                      servers=[{**s, "instance_type": "Standard_D2s_v5"} for s in stack_body(setup)["servers"]])).json()
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    assert "use_azuread_auth     = true" in iac.backend_hcl(stack)
    assert set(iac.provider_env(stack.account, "s", stack.region)) == {"ARM_CLIENT_ID", "ARM_CLIENT_SECRET", "ARM_TENANT_ID", "ARM_SUBSCRIPTION_ID"}


# --------------------------------------------------------------------------- plan -> approve -> apply


def test_plan_approve_apply_flow(client, db, setup, admin):
    h = setup["h"]
    st = client.post("/api/infra/stacks", headers=h, json=stack_body(setup)).json()
    tf = FakeTerraform(echo_secret=True)
    plan = plan_and_run(client, db, h, st["id"], tf)
    assert plan.status == "succeeded", plan.error_summary
    assert [c[0] for c in tf.calls] == ["init", "plan", "show"] and "-backend-config=backend.hcl" in tf.calls[0]
    env = tf.envs[0]
    assert env["AWS_SECRET_ACCESS_KEY"] == AWS_SECRET and env["TF_IN_AUTOMATION"] == "1"
    assert not {"DATABASE_URL", "JWT_SECRET_KEY", "SECRETS_ENCRYPTION_KEY"} & set(env)  # clean environment
    assert AWS_SECRET not in plan.log and "********" in plan.log
    assert plan.changes["summary"] == {"add": 2, "change": 0, "destroy": 0, "replace": 0, "total": 2}  # the data read isn't a change
    assert plan.plan_blob and b"PLANFILE" not in plan.plan_blob.encode()
    assert db.get(InfraStack, uuid.UUID(st["id"])).status == "planned"

    view = client.get(f"/api/infra/stacks/{st['id']}", headers=h).json()
    assert view["approvable"]["run_id"] == str(plan.id) and view["approvable"]["needs_admin"] is None

    # Changing the stack after the plan makes the plan unapprovable.
    body = stack_body(setup)
    body["servers"][1]["disk_gb"] = 120
    client.put(f"/api/infra/stacks/{st['id']}", headers=h, json=body)
    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=h)
    assert r.status_code == 409 and "changed after this plan" in r.text
    plan = plan_and_run(client, db, h, st["id"], FakeTerraform())

    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=h)
    assert r.status_code == 201, r.text
    apply = db.get(InfraRun, uuid.UUID(r.json()["id"]))
    assert apply.approved_by_id and apply.plan_run_id == plan.id
    assert client.post(f"/api/infra/runs/{plan.id}/approve", headers=h).status_code == 409  # once only
    tf2 = FakeTerraform()
    iac.execute(db, apply, runner=tf2)
    db.expire_all()
    apply, plan = db.get(InfraRun, apply.id), db.get(InfraRun, plan.id)
    assert apply.status == "succeeded", apply.error_summary
    assert [c[0] for c in tf2.calls] == ["init", "apply", "output"] and tf2.calls[1][-1] == "tfplan"
    assert plan.plan_blob is None  # a saved plan is applied once
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    assert stack.status == "applied" and stack.outputs["servers"]["erp-db-01"]["private_ip"] == "10.40.0.11"
    assert {"infra.plan_started", "infra.approved"} <= set(db.scalars(select(AuditLog.action)))

    # The deployment wizard is pre-filled with the built servers; creating it links the stack.
    pre = client.get(f"/api/infra/stacks/{st['id']}/deployment-prefill", headers=h).json()
    servers = pre["data"]["servers"]
    assert servers[0]["public_ip"] == "198.51.100.10" and servers[1]["private_ip"] == "10.40.0.11"
    dep = client.post("/api/deployments", headers=h, json={
        "client_id": setup["client"]["id"], "name": "ERP", "site_name": "erp.acme.example", "frappe_version": "version-15",
        "tier": 2, "ssl_email": "ops@acme.example", "servers": servers, "infra_stack_id": st["id"]})
    assert dep.status_code == 201, dep.text
    db.expire_all()
    assert db.get(InfraStack, uuid.UUID(st["id"])).deployment_id == uuid.UUID(dep.json()["id"])

    # A later apply that moves an IP updates the deployment's server.
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    stack.outputs = {"servers": {"erp-db-01": {"public_ip": "198.51.100.99", "private_ip": "10.40.0.11"}}}
    assert iac.sync_deployment(db, stack) == ["erp-db-01 public_ip: 198.51.100.11 -> 198.51.100.99"]


def test_admin_needed_for_production_replace_and_destroy(client, db, setup, admin):
    h, ah = setup["h"], auth_headers(client, admin.email)
    st = client.post("/api/infra/stacks", headers=h, json=stack_body(setup, environment="production")).json()
    plan = plan_and_run(client, db, h, st["id"], FakeTerraform())
    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=h)
    assert r.status_code == 409 and "production stack" in r.text and "Only an admin" in r.text

    st2 = client.post("/api/infra/stacks", headers=h, json=stack_body(setup, name="erp-uat")).json()
    replace = [{"address": "module.frappe.aws_instance.server[\"erp-db-01\"]", "type": "aws_instance", "change": {"actions": ["delete", "create"]}}]
    plan = plan_and_run(client, db, h, st2["id"], FakeTerraform(changes=replace))
    assert plan.changes["summary"]["replace"] == 1
    assert "replaces existing" in client.post(f"/api/infra/runs/{plan.id}/approve", headers=h).text
    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=ah)
    assert r.status_code == 201
    iac.execute(db, db.get(InfraRun, uuid.UUID(r.json()["id"])), runner=FakeTerraform())

    # Nothing to change: not approvable.
    plan = plan_and_run(client, db, h, st2["id"], FakeTerraform(changes=[]))
    assert plan.status == "succeeded" and "Nothing to change" in client.post(f"/api/infra/runs/{plan.id}/approve", headers=ah).text

    # Destroy: engineers can't plan it; deleting an applied stack is refused until it's destroyed.
    assert "Only an admin" in client.post(f"/api/infra/stacks/{st2['id']}/plan?mode=destroy", headers=h).text
    assert client.delete(f"/api/infra/stacks/{st2['id']}", headers=ah).status_code == 409
    gone = [{"address": "module.frappe.aws_vpc.this", "type": "aws_vpc", "change": {"actions": ["delete"]}}]
    plan = plan_and_run(client, db, ah, st2["id"], FakeTerraform(changes=gone), mode="destroy")
    assert plan.mode == "destroy" and plan.changes["summary"]["destroy"] == 1
    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=ah)
    tf = FakeTerraform()
    iac.execute(db, db.get(InfraRun, uuid.UUID(r.json()["id"])), runner=tf)
    db.expire_all()
    stack = db.get(InfraStack, uuid.UUID(st2["id"]))
    assert stack.status == "destroyed" and stack.outputs == {} and [c[0] for c in tf.calls] == ["init", "apply"]
    assert client.delete(f"/api/infra/stacks/{st2['id']}", headers=ah).status_code == 204


def test_failures_end_cleanly(client, db, setup):
    h = setup["h"]
    st = client.post("/api/infra/stacks", headers=h, json=stack_body(setup)).json()
    run = plan_and_run(client, db, h, st["id"], FakeTerraform(fail={"init"}))
    assert run.status == "failed" and "terraform init failed" in run.error_summary and "init went wrong" in run.error_summary
    assert db.get(InfraStack, uuid.UUID(st["id"])).status == "draft"

    plan = plan_and_run(client, db, h, st["id"], FakeTerraform())
    r = client.post(f"/api/infra/runs/{plan.id}/approve", headers=h)
    apply = db.get(InfraRun, uuid.UUID(r.json()["id"]))
    iac.execute(db, apply, runner=FakeTerraform(fail={"apply"}))
    db.expire_all()
    assert db.get(InfraRun, apply.id).status == "failed" and db.get(InfraStack, uuid.UUID(st["id"])).status == "failed"
    # A run is refused while another is active.
    client.post(f"/api/infra/stacks/{st['id']}/plan", headers=h)
    assert "already running" in client.post(f"/api/infra/stacks/{st['id']}/plan", headers=h).text
    # An apply without a recorded approval is refused by the executor itself.
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    rogue = InfraRun(stack_id=stack.id, kind="apply", mode="apply", status="approved", changes={}, log="")
    db.add(rogue)
    db.commit()
    iac.execute(db, rogue, runner=FakeTerraform())
    assert rogue.status == "failed" and "no recorded approval" in rogue.error_summary


def test_stack_from_intake_uses_price_catalog(client, db, setup):
    spec = IntakeSpec(total_users=20, concurrent_users=10, modules=["accounting"], data_volume_gb=2, yearly_growth_gb=2,
                      background_jobs="low")
    rec = sizing.recommend(spec)
    i = Intake(client_id=uuid.UUID(setup["client"]["id"]), name="Acme ERP", data=spec.model_dump(), recommendation=rec)
    db.add(i)
    db.add(PriceCatalog(provider="aws", region="ap-south-1", status="ok", fetched_at=utcnow(), storage={}, meta={},
                        items=[{"sku": "t3.medium", "vcpu": 2, "ram_gb": 4, "monthly": 30, "disk_included_gb": 0},
                               {"sku": "m6i.xlarge", "vcpu": 4, "ram_gb": 16, "monthly": 140, "disk_included_gb": 0},
                               {"sku": "t3.xlarge", "vcpu": 4, "ram_gb": 16, "monthly": 120, "disk_included_gb": 0}]))
    db.commit()
    r = client.get(f"/api/infra/stacks/from-intake?intake={i.id}&account={setup['account']['id']}", headers=setup["h"])
    assert r.status_code == 200, r.text
    pre = r.json()
    assert pre["priced"] and pre["tier"] == rec["recommended_tier"] and pre["name"] == "acme-erp"
    s = pre["servers"][0]
    assert s["instance_type"] in ("t3.medium", "t3.xlarge") and s["disk_gb"] >= 24


def test_a_run_whose_worker_died_stops_blocking(client, db, setup):
    from datetime import timedelta  # noqa: PLC0415

    st = client.post("/api/infra/stacks", headers=setup["h"], json=stack_body(setup)).json()
    stack = db.get(InfraStack, uuid.UUID(st["id"]))
    db.add(InfraRun(stack_id=stack.id, kind="plan", mode="apply", status="running", changes={}, log="",
                    started_at=utcnow() - timedelta(hours=3)))
    db.commit()
    r = client.post(f"/api/infra/stacks/{st['id']}/plan", headers=setup["h"])
    assert r.status_code == 201, r.text
    db.expire_all()
    dead = db.scalar(select(InfraRun).where(InfraRun.stack_id == stack.id, InfraRun.status == "failed"))
    assert dead is not None and "worker stopped" in dead.error_summary
