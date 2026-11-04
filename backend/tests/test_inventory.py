import copy

import pytest
import yaml

from app.core.config import get_settings
from app.services import inventory
from app.services.inventory import UploadError, parse_upload, validate_inventory


def server(hostname="erp-01", roles=("web", "app", "db"), **kw):
    s = {
        "hostname": hostname,
        "public_ip": kw.pop("public_ip", "203.0.113.10"),
        "private_ip": kw.pop("private_ip", None),
        "roles": list(roles),
        "vcpu": 2,
        "ram_gb": 8,
        "disk_gb": 80,
    }
    s.update(kw)
    return s


def inv(tier=1, servers=None, **kw):
    data = {
        "name": "Acme",
        "site_name": "erp.acme.example",
        "frappe_version": "version-15",
        "apps": [{"name": "erpnext"}],
        "backup": {"enabled": True, "s3_bucket": "acme-backups"},
        "tier": tier,
        "servers": servers if servers is not None else [server()],
    }
    data.update(kw)
    return data


def tier2():
    return [
        server("app-01", ("web", "app"), private_ip="10.0.0.10"),
        server("db-01", ("db",), public_ip="203.0.113.11", private_ip="10.0.0.20"),
    ]


def tier3(apps=1):
    servers = [server("web-01", ("web",), private_ip="10.0.0.5")]
    servers += [server(f"app-0{i}", ("app",), public_ip=f"203.0.113.{20 + i}", private_ip=f"10.0.0.{10 + i}") for i in range(1, apps + 1)]
    servers += [server("db-01", ("db",), public_ip="203.0.113.30", private_ip="10.0.0.30")]
    return servers


def messages(result):
    return " | ".join(f"{e.loc}: {e.message}" for e in result.errors)


# ------------------------------------------------------------------ valid layouts

@pytest.mark.parametrize("tier,servers", [(1, [server()]), (2, tier2()), (3, tier3()), (3, tier3(apps=3))])
def test_valid_layouts(tier, servers):
    spec, result = validate_inventory(inv(tier, servers))
    assert result.valid, messages(result)
    assert spec is not None


def test_normalisation():
    spec, result = validate_inventory(inv(servers=[server("ERP-01", roles=("db", "web", "app"))], site_name="ERP.Acme.Example."))
    assert result.valid
    assert spec.site_name == "erp.acme.example"
    assert spec.servers[0].hostname == "erp-01"
    assert [r.value for r in spec.servers[0].roles] == ["web", "app", "db"]
    assert spec.servers[0].ssh_user == "ubuntu"


# ------------------------------------------------------------------ tier rules

def test_tier1_rejects_two_servers():
    _, r = validate_inventory(inv(1, tier2()))
    assert not r.valid
    assert "Tier 1 needs 1 server running everything" in messages(r)
    assert "You have 2 servers" in messages(r)


def test_tier1_needs_all_roles():
    _, r = validate_inventory(inv(1, [server(roles=("web", "app"))]))
    assert "Give this server all three roles" in messages(r)
    assert r.errors[0].loc == "servers[0].roles"


def test_tier2_needs_db_server():
    servers = tier2()
    servers[1]["roles"] = ["web", "app"]
    _, r = validate_inventory(inv(2, servers))
    assert not r.valid
    assert "You need one of each" in messages(r)


def test_tier2_rejects_mixed_roles():
    servers = tier2()
    servers[1]["roles"] = ["app", "db"]
    _, r = validate_inventory(inv(2, servers))
    assert "either 'web + app' or 'db' only" in messages(r)
    assert r.errors[0].loc == "servers[1].roles"


def test_tier2_requires_private_ips():
    servers = tier2()
    servers[1]["private_ip"] = None
    _, r = validate_inventory(inv(2, servers))
    assert r.errors[0].loc == "servers[1].private_ip"
    assert "needs a private IP" in r.errors[0].message


def test_tier3_one_role_each_and_counts():
    servers = tier3()
    servers[0]["roles"] = ["web", "app"]
    _, r = validate_inventory(inv(3, servers))
    assert "exactly one role" in messages(r)

    servers = tier3()
    servers.append(server("db-02", ("db",), public_ip="203.0.113.99", private_ip="10.0.0.99"))
    _, r = validate_inventory(inv(3, servers))
    assert "2 database servers; need exactly 1" in messages(r)

    servers = [s for s in tier3() if s["roles"] != ["app"]]
    _, r = validate_inventory(inv(3, servers))
    assert "Add at least one app server" in messages(r)


def test_tier3_multiple_app_servers_warns_about_shared_files():
    _, r = validate_inventory(inv(3, tier3(apps=2)))
    assert r.valid
    assert any("shared files" in w.message for w in r.warnings)


# ------------------------------------------------------------------ resources

def test_resources_below_minimum_rejected_with_clear_message():
    _, r = validate_inventory(inv(servers=[server(ram_gb=1, disk_gb=20)]))
    assert not r.valid
    msgs = messages(r)
    assert "erp-01 has 1 GB RAM; every server needs at least 2 GB" in msgs
    assert "erp-01 has 20 GB disk; every server needs at least 24 GB" in msgs


def test_exact_minimums_pass_with_ram_warning():
    _, r = validate_inventory(inv(servers=[server(vcpu=1, ram_gb=2, disk_gb=24)]))
    assert r.valid, messages(r)
    assert any("4 GB or more is recommended" in w.message for w in r.warnings)


def test_zero_vcpu_rejected():
    _, r = validate_inventory(inv(servers=[server(vcpu=0)]))
    assert not r.valid
    assert r.errors[0].loc == "servers[0].vcpu"


# ------------------------------------------------------------------ field rules

@pytest.mark.parametrize(
    "patch,loc,fragment",
    [
        ({"frappe_version": "version-14"}, "frappe_version", "not supported"),
        ({"site_name": "localhost"}, "site_name", "full domain name"),
        ({"site_name": "-bad.example.com"}, "site_name", "not valid"),
        ({"tier": 4}, "tier", ""),
        ({"apps": [{"name": "hrms"}]}, "apps[0].name", "Frappe HR needs ERPNext"),
        ({"apps": [{"name": "acme_custom"}]}, "apps[0]", "needs both a repo URL and a branch"),
        ({"apps": [{"name": "erpnext"}, {"name": "erpnext"}]}, "apps[1].name", "listed twice"),
        ({"backup": {"s3_bucket": "Bad_Bucket"}}, "backup.s3_bucket", "S3 bucket names"),
        ({"unexpected": 1}, "unexpected", ""),
    ],
)
def test_field_errors_are_located(patch, loc, fragment):
    _, r = validate_inventory(inv(**patch))
    assert not r.valid
    assert any(e.loc == loc and fragment in e.message for e in r.errors), messages(r)


def test_server_field_errors():
    bad = [
        server(public_ip="999.1.1.1"),
        server("erp-02", public_ip="203.0.113.50", private_ip="8.8.8.8"),
        server("erp_03", public_ip="203.0.113.51"),
        server("erp-04", public_ip=None, private_ip=None),
        server("erp-05", public_ip="203.0.113.52", ssh_user="Bad User"),
    ]
    _, r = validate_inventory(inv(1, bad))
    msgs = messages(r)
    assert "not a valid IP address" in msgs
    assert "is a public address" in msgs
    assert "'erp_03' is not valid" in msgs
    assert "needs a public or private IP" in msgs
    assert "not a valid Linux user name" in msgs


def test_duplicate_hostnames_and_ips():
    servers = tier2()
    servers[1]["hostname"] = "app-01"
    servers[1]["private_ip"] = "10.0.0.10"
    _, r = validate_inventory(inv(2, servers))
    msgs = messages(r)
    assert "hostname app-01 is already used by server 1" in msgs
    assert "private ip 10.0.0.10 is already used" in msgs


def test_custom_app_with_repo_and_branch_ok():
    apps = [{"name": "erpnext"}, {"name": "acme_custom", "repo": "https://github.com/acme/acme_custom", "branch": "main"}]
    _, r = validate_inventory(inv(apps=apps))
    assert r.valid, messages(r)


# ------------------------------------------------------------------ uploads + templates

def test_parse_csv_roles_and_blanks():
    csv_text = "hostname,public_ip,private_ip,ssh_port,ssh_user,roles,vcpu,ram_gb,disk_gb,environment\n" \
               "erp-01,203.0.113.10,,22,ubuntu,web;app;db,2,8,80,production\n\n"
    data = parse_upload("servers.csv", csv_text.encode())
    assert data["servers"] == [{
        "hostname": "erp-01", "public_ip": "203.0.113.10", "ssh_port": "22", "ssh_user": "ubuntu",
        "roles": ["web", "app", "db"], "vcpu": "2", "ram_gb": "8", "disk_gb": "80", "environment": "production",
    }]
    _, r = validate_inventory(inv(servers=data["servers"]))
    assert r.valid, messages(r)


@pytest.mark.parametrize(
    "name,content,fragment",
    [
        ("x.csv", b"hostname,cpu\n", "Unknown CSV column(s): cpu"),
        ("x.csv", b"hostname,roles\n", "Missing CSV column(s): vcpu"),
        ("x.csv", b"hostname,roles,vcpu,ram_gb,disk_gb\n", "no server rows"),
        ("x.yaml", b"servers: [\n", "Invalid YAML"),
        ("x.yaml", b"name: only\n", "must contain a `servers:` list"),
        ("x.txt", b"hello", "Upload a .yaml"),
        ("x.yaml", b"\xff\xfe", "UTF-8"),
        ("x.yaml", b"a" * (300 * 1024), "larger than 256 KB"),
    ],
)
def test_bad_uploads(name, content, fragment):
    with pytest.raises(UploadError, match=fragment.replace("(", r"\(").replace(")", r"\)").replace(".", r"\.")):
        parse_upload(name, content)


def test_yaml_list_is_servers():
    data = parse_upload("s.yml", yaml.safe_dump([server()]).encode())
    assert data == {"servers": [server()]}


@pytest.mark.parametrize("tier", [1, 2, 3])
def test_templates_are_valid(tier):
    """Shipped templates must always pass validation."""
    tdir = get_settings().templates_dir
    full = parse_upload(f"tier{tier}.yaml", (tdir / f"tier{tier}.yaml").read_bytes())
    _, r = validate_inventory(full)
    assert r.valid, messages(r)
    assert full["tier"] == tier

    servers = parse_upload(f"tier{tier}.csv", (tdir / f"tier{tier}.csv").read_bytes())["servers"]
    data = copy.deepcopy(full)
    data["servers"] = servers
    _, r = validate_inventory(data)
    assert r.valid, messages(r)


def test_tier_layout_text_exists_for_each_tier():
    assert set(inventory.TIER_LAYOUTS) == {1, 2, 3}


def test_production_below_runbook_recommendation_warns():
    _, r = validate_inventory(inv(servers=[server(vcpu=2, ram_gb=8, disk_gb=30, environment="production")]))
    assert r.valid
    msg = [w.message for w in r.warnings if w.loc == "servers[0]"]
    assert msg and "2 vCPU (recommended 4)" in msg[0] and "30 GB disk (recommended 40)" in msg[0]
    _, r = validate_inventory(inv(servers=[server(vcpu=2, ram_gb=8, disk_gb=30, environment="staging")]))
    assert not [w for w in r.warnings if w.loc == "servers[0]"]
