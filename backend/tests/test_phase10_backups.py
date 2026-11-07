"""Phase 10 backup intelligence: the checker and restore test scripts (they run on client servers),
ingestion, health rules, retention, and the restore test's approval and evaluation."""

import gzip
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, FrappeBackup, FrappeSite, Run, RunKind, RunStatus, Secret
from app.models.base import utcnow
from app.services import ansible_run, backups, crypto, deploy, monitoring, restore_test
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment, runner  # noqa: F401  (fixture)

ANSIBLE = Path(get_settings().ansible_dir)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


checker = _load("lp_backup_check", ANSIBLE / "roles" / "monitoring" / "files" / "lp_backup_check.py")
script = _load("lp_restore_test", ANSIBLE / "roles" / "restore_test" / "files" / "lp_restore_test.py")

SITE = "erp.example.com"
GOOD_DUMP = (b"-- begin frappe metadata\n\nCREATE TABLE `tabDocType` (\n);\nINSERT INTO `tabUser` VALUES ('CREATE TABLE `fake`');\n"
             b"\nCREATE TABLE `tabUser` (\n);\n-- Dump completed on 2026-11-07\n")


def make_dump(folder: Path, name="20261107_020000-erp_example_com-database.sql.gz", body=GOOD_DUMP) -> Path:
    path = folder / name
    with gzip.open(path, "wb") as f:
        f.write(body)
    return path


def make_tar(folder: Path, name, members=("files/a.txt", "files/b.txt")) -> Path:
    path = folder / name
    with tarfile.open(path, "w") as tar:
        for m in members:
            info = tarfile.TarInfo(m)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"abc"))
    return path


# --------------------------------------------------------------------------- file names


@pytest.mark.parametrize(("name", "kind", "partial", "encrypted"), [
    ("20261107_020000-erp_x_com-database.sql.gz", "database", False, False),
    ("20261107_020000-erp_x_com-partial-database.sql.gz", "database", True, False),
    ("20261107_020000-erp_x_com-database-enc.sql.gz", "database", False, True),
    ("20261107_020000-erp_x_com-files.tar", "public_files", False, False),
    ("20261107_020000-erp_x_com-files.tgz", "public_files", False, False),
    ("20261107_020000-erp_x_com-private-files.tar", "private_files", False, False),
    ("20261107_020000-erp_x_com-private-files-enc.tar", "private_files", False, True),
    ("20261107_020000-erp_x_com-site_config_backup.json", "config", False, False),
    # A site name that contains a kind's word.
    ("20261107_020000-my-files_com-database.sql.gz", "database", False, False),
    ("20261107_020000-my-database_com-files.tar", "public_files", False, False),
])
def test_classifies_frappes_backup_names(name, kind, partial, encrypted):
    assert checker.classify(name) == {"kind": kind, "partial": partial, "encrypted": encrypted}


def test_ignores_other_files():
    assert checker.classify("notes.txt") is None
    assert checker.classify("database.sql.gz") is None


def test_partial_backup_is_never_the_newest_full_one(tmp_path):
    make_dump(tmp_path, "20261106_020000-s-database.sql.gz")
    newer = make_dump(tmp_path, "20261107_020000-s-partial-database.sql.gz")
    os.utime(newer, (newer.stat().st_atime, newer.stat().st_mtime + 1000))
    files = checker.list_backups(tmp_path)
    assert files[0]["partial"] is True
    assert checker.newest(files, "database")["name"] == "20261106_020000-s-database.sql.gz"


# --------------------------------------------------------------------------- integrity


def test_good_dump_verifies_and_counts_only_real_tables(tmp_path):
    r = checker.verify_database(make_dump(tmp_path))
    assert r["status"] == "ok" and r["tables"] == 2 and r["uncompressed_bytes"] == len(GOOD_DUMP)


def test_truncated_gzip_fails(tmp_path):
    path = make_dump(tmp_path)
    path.write_bytes(path.read_bytes()[:-12])
    assert checker.verify_database(path)["status"] == "failed"


def test_corrupt_gzip_fails(tmp_path):
    path = tmp_path / "x-database.sql.gz"
    path.write_bytes(b"this is not gzip at all")
    assert checker.verify_database(path)["status"] == "failed"


def test_dump_without_frappe_tables_fails(tmp_path):
    r = checker.verify_database(make_dump(tmp_path, body=b"-- header\n\nCREATE TABLE `other` (\n);\n-- Dump completed\n"))
    assert r["status"] == "failed" and "tabDocType" in r["detail"]


def test_dump_without_completion_marker_only_warns(tmp_path):
    assert checker.verify_database(make_dump(tmp_path, body=GOOD_DUMP.replace(b"-- Dump completed on 2026-11-07\n", b"")))["status"] == "warn"


def test_table_spanning_a_read_chunk_is_counted_once(tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "CHUNK", 7)
    assert checker.verify_database(make_dump(tmp_path))["tables"] == 2


def test_tar_verifies_and_truncated_tar_fails(tmp_path):
    good = make_tar(tmp_path, "x-files.tar")
    r = checker.verify_tar(good)
    assert r["status"] == "ok" and r["files"] == 2 and r["uncompressed_bytes"] == 6
    bad = tmp_path / "y-files.tar"
    bad.write_bytes(good.read_bytes()[:600])
    assert checker.verify_tar(bad)["status"] == "failed"


def test_config_check_never_returns_its_contents(tmp_path):
    path = tmp_path / "x-site_config_backup.json"
    path.write_text(json.dumps({"db_password": "hunter2-secret"}))
    assert "hunter2" not in json.dumps(checker.verify_config(path))
    path.write_text("{broken: hunter2-secret")
    r = checker.verify_config(path)
    assert r["status"] == "failed" and "hunter2" not in json.dumps(r)


def test_encrypted_file_is_skipped_not_read(tmp_path):
    entry = {"name": "missing-database-enc.sql.gz", "kind": "database", "encrypted": True}
    assert checker.verify_file(tmp_path, entry)["status"] == "skipped"


def test_unchanged_file_is_not_read_again(tmp_path, monkeypatch):
    make_dump(tmp_path)
    files = checker.list_backups(tmp_path)
    first = checker.verify_site(tmp_path, files, {}, 1000.0)
    monkeypatch.setattr(checker, "verify_file", lambda *_: pytest.fail("read again"))
    assert checker.verify_site(tmp_path, files, first, 2000.0) == first


def test_changed_file_is_read_again_and_removed_files_are_forgotten(tmp_path):
    path = make_dump(tmp_path)
    first = checker.verify_site(tmp_path, checker.list_backups(tmp_path), {"gone.tar": {"status": "ok"}}, 1000.0)
    assert "gone.tar" not in first
    path.write_bytes(path.read_bytes()[:-12])
    second = checker.verify_site(tmp_path, checker.list_backups(tmp_path), first, 2000.0)
    assert second[path.name]["status"] == "failed"


# --------------------------------------------------------------------------- offsite + the probe's view


CFG = {"site": SITE, "s3_bucket": "b", "s3_prefix": "acme/erp", "access_key_id": "AKIAKEY", "secret_access_key": "SECRETKEY"}


def test_offsite_not_configured_for_other_sites_or_without_keys():
    assert checker.offsite_status({}, SITE, [], 0.0) == {"configured": False}
    assert checker.offsite_status(CFG, "other.example.com", [], 0.0) == {"configured": False}
    assert checker.offsite_status({**CFG, "s3_bucket": ""}, SITE, [], 0.0) == {"configured": False}


def test_offsite_reports_what_is_in_the_bucket_without_keys():
    objects = [{"name": "1-s-database.sql.gz", "bytes": 10, "modified": 1000.0},
               {"name": "2-s-database.sql.gz", "bytes": 20, "modified": 2000.0},
               {"name": "3-s-partial-database.sql.gz", "bytes": 1, "modified": 3000.0}]
    r = checker.offsite_status(CFG, SITE, [{"name": "2-s-database.sql.gz"}], 5000.0, list_objects=lambda _: objects)
    assert r["latest"]["database"]["name"] == "2-s-database.sql.gz"  # not the partial one
    assert r["files"] == {"2-s-database.sql.gz": 20} and r["objects"] == 3 and r["bytes"] == 31
    assert "SECRETKEY" not in json.dumps(r) and "AKIAKEY" not in json.dumps(r)


def test_offsite_failure_is_reported():
    def boom(_):
        raise RuntimeError("AccessDenied")

    r = checker.offsite_status(CFG, SITE, [], 0.0, list_objects=boom)
    assert r["configured"] is True and "AccessDenied" in r["error"]


def _bench(tmp_path, site=SITE) -> Path:
    bench = tmp_path / "frappe-bench"
    folder = bench / "sites" / site / "private" / "backups"
    folder.mkdir(parents=True)
    (bench / "sites" / site / "site_config.json").write_text('{"db_name": "_abc"}')
    return bench


def test_checker_main_then_probe_section(tmp_path, monkeypatch):
    bench = _bench(tmp_path)
    folder = checker.backup_dir(str(bench), SITE)
    dump = make_dump(folder)
    make_tar(folder, "20261107_020000-erp_example_com-files.tar")
    make_tar(folder, "20261107_020000-erp_example_com-private-files.tar")
    (folder / "20261107_020000-erp_example_com-site_config_backup.json").write_text('{"db_password": "hunter2-secret"}')
    monkeypatch.setattr(checker, "read_backup_config", lambda *_: {})
    assert checker.main(str(bench)) == 0
    state = checker.read_json(checker.state_dir(str(bench)) / "backup_check.json")
    section = checker.site_section(str(bench), SITE, state, {"site": SITE, "ok": True, "finished_at": "t", "error": None, "s3": "x"})
    by = {f["kind"]: f for f in section["files"]}
    assert set(by) == {"database", "public_files", "private_files", "config"}
    assert by["database"]["integrity"] == "ok" and by["database"]["tables"] == 2
    assert by["database"]["offsite"] == "not_configured"
    assert section["last_run"]["ok"] is True and section["local_count"] == 4
    assert "hunter2" not in json.dumps(section) and "hunter2" not in json.dumps(state)
    # A file replaced after the check is pending again, not "verified".
    dump.write_bytes(dump.read_bytes() + b"x")
    again = {f["kind"]: f for f in checker.site_section(str(bench), SITE, state, {})["files"]}
    assert again["database"]["integrity"] == "pending" and "last_run" not in checker.site_section(str(bench), SITE, state, {})


def test_file_offsite_states():
    entry = {"name": "f", "bytes": 5, "mtime": 1000.0}
    later, earlier = checker.iso(2000.0), checker.iso(500.0)
    assert checker._file_offsite(entry, {}) == "not_configured"
    assert checker._file_offsite(entry, {"configured": True, "error": "x"}) == "unknown"
    assert checker._file_offsite(entry, {"configured": True, "files": {"f": 5}, "checked_at": later}) == "confirmed"
    assert checker._file_offsite(entry, {"configured": True, "files": {"f": 6}, "checked_at": later}) == "mismatch"
    assert checker._file_offsite(entry, {"configured": True, "files": {}, "checked_at": later}) == "missing"
    # Not uploaded yet when the bucket was listed: not a failure.
    assert checker._file_offsite(entry, {"configured": True, "files": {}, "checked_at": earlier}) == "unknown"


# --------------------------------------------------------------------------- restore test script


class FakeDb:
    """Records every statement. `fail_on` raises on a statement containing it."""

    log: list = []
    tables = ["tabDocType", "tabUser", "tabInstalled Application"]
    load_error = None
    fail_on = None
    leftovers = False

    def __init__(self, folder, host, user, password):
        self.user = user

    def query(self, sql):
        FakeDb.log.append((self.user, sql))
        if FakeDb.fail_on and FakeDb.fail_on in sql:
            raise RuntimeError("boom " + FakeDb.fail_on)
        if "information_schema.schemata" in sql:
            return [["lp_rt_aaaaaa"], ["_livedb"]] if FakeDb.leftovers else []
        if "mysql.user" in sql:
            return [["lp_rt_aaaaaa", "localhost"], ["root", "localhost"]] if FakeDb.leftovers else []
        if "SELECT table_name" in sql:
            return [[t] for t in FakeDb.tables]
        if "`tabInstalled Application`" in sql:
            return [["frappe", "16.0.0"]]
        if "COUNT(*) FROM information_schema" in sql:
            return [["2"]]
        if "COUNT(*)" in sql:
            return [["1"]]
        return []

    def load(self, database, dump):
        FakeDb.log.append((self.user, f"LOAD {database}"))
        if FakeDb.load_error:
            raise RuntimeError(FakeDb.load_error)


@pytest.fixture
def fake_db(monkeypatch):
    for k, v in {"log": [], "load_error": None, "fail_on": None, "leftovers": False, "tables": FakeDb.tables}.items():
        monkeypatch.setattr(FakeDb, k, v)
    # GNU tar isn't on every test machine: unpacking is covered by the file checks above and on real VMs.
    monkeypatch.setattr(script, "extract_files", lambda _d, entry, _w: {"name": entry["name"], "status": "ok", "files": 2, "expected": 2})
    return FakeDb


def settings(bench, **kw):
    return {"site": SITE, "bench_path": str(bench), "db_host": "localhost", "db_login_scope": "localhost", "db_root_password": "rootpw",
            "token": "abc123def456", "db_free_bytes": str(50 * 1024**3), **kw}


def _ready_bench(tmp_path):
    bench = _bench(tmp_path)
    folder = checker.backup_dir(str(bench), SITE)
    make_dump(folder)
    make_tar(folder, "20261107_020000-erp_example_com-files.tar")
    return bench


def test_restore_uses_a_throwaway_user_limited_to_the_scratch_database(tmp_path, fake_db):
    report = script.run(settings(_ready_bench(tmp_path)), db_class=FakeDb)
    scratch = "lp_rt_abc123def456"
    log = FakeDb.log
    assert report["import"]["ok"] is True and report["restored"]["administrator"] is True and report["cleanup"]["ok"] is True
    assert (scratch, f"LOAD {scratch}") in log  # imported as the throwaway user, never as root
    grants = [sql for _, sql in log if sql.startswith("GRANT")]
    assert grants == [f"GRANT ALL PRIVILEGES ON `{scratch}`.* TO '{scratch}'@'localhost'"]
    assert ("root", f"LOAD {scratch}") not in log
    assert report["live_tables"] == 2


def test_restore_never_drops_anything_but_scratch(tmp_path, fake_db):
    FakeDb.leftovers = True
    report = script.run(settings(_ready_bench(tmp_path)), db_class=FakeDb)
    drops = [sql for _, sql in FakeDb.log if sql.startswith("DROP")]
    assert "lp_rt_aaaaaa" in report["swept"]
    assert drops and all("lp_rt_" in sql for sql in drops)
    assert not any("_livedb" in sql or "'root'" in sql for sql in drops)


def test_restore_cleans_up_after_a_failed_import(tmp_path, fake_db):
    FakeDb.load_error = "ERROR 1064 at line 3"
    report = script.run(settings(_ready_bench(tmp_path)), db_class=FakeDb)
    assert report["import"]["ok"] is False and "1064" in report["import"]["error"]
    assert "restored" not in report and report["cleanup"]["ok"] is True
    assert FakeDb.log[-1][0] == "root"
    assert any(sql.startswith("DROP") or "information_schema.schemata" in sql for _, sql in FakeDb.log[-3:])
    assert not list(checker.state_dir(str(tmp_path / "frappe-bench")).glob("restore_test_*"))


def test_restore_refuses_before_changing_anything(tmp_path, fake_db):
    bench = _ready_bench(tmp_path)
    low = script.run(settings(bench, db_free_bytes="1000"), db_class=FakeDb)
    assert "Nothing was changed" in low["refused"] and FakeDb.log == []
    folder = checker.backup_dir(str(bench), SITE)
    next(folder.glob("*database*")).write_bytes(b"not gzip")
    bad = script.run(settings(bench), db_class=FakeDb)
    assert "damaged" in bad["refused"] and FakeDb.log == []


def test_restore_refuses_bad_settings_and_missing_backup(tmp_path, fake_db):
    bench = _bench(tmp_path)
    assert "No full database backup" in script.run(settings(bench), db_class=FakeDb)["refused"]
    assert script.run(settings(_bench(tmp_path / "x"), token="../../evil"), db_class=FakeDb)["refused"] == "Bad restore test settings"
    assert script.run(settings(bench, site="../other"), db_class=FakeDb)["refused"] == "Bad restore test settings"
    assert FakeDb.log == []


def test_restore_rejects_a_bad_login_scope(tmp_path, fake_db):
    report = script.run(settings(_ready_bench(tmp_path), db_login_scope="x' OR '1"), db_class=FakeDb)
    assert report["errors"] and report["cleanup"]["ok"] is True
    assert not any(sql.startswith("CREATE") for _, sql in FakeDb.log)


def test_restore_reports_when_cleanup_fails(tmp_path, fake_db):
    FakeDb.fail_on = "information_schema.schemata"
    report = script.run(settings(_ready_bench(tmp_path)), db_class=FakeDb)
    assert report["cleanup"]["ok"] is False and "boom" in report["cleanup"]["error"]


@pytest.fixture
def real_tar(monkeypatch):
    """The real tar, without `nice`, which Windows dev machines don't have."""
    if not shutil.which("tar"):
        pytest.skip("no tar")
    real = subprocess.run

    def run(argv, **kw):
        return real(argv[3:] if argv[0] == "nice" else argv, **kw)

    monkeypatch.setattr(script.subprocess, "run", run)


def test_extract_files_counts_what_landed_on_disk(tmp_path, real_tar):
    work = tmp_path / "work"
    work.mkdir()
    path = make_tar(tmp_path, "x-files.tar", members=("files/a.txt", "files/sub/b.txt", "files/sub/c.txt"))
    entry = {"name": path.name, "bytes": path.stat().st_size, "encrypted": False}
    r = script.extract_files(tmp_path, entry, work)
    assert r["status"] == "ok" and r["files"] == r["expected"] == 3
    assert list(work.iterdir()) == []  # the scratch copy is gone


def test_extract_files_reports_a_damaged_archive_and_skips_encrypted(tmp_path, real_tar):
    work = tmp_path / "work"
    work.mkdir()
    bad = tmp_path / "y-files.tar"
    bad.write_bytes(b"not a tar file at all" * 100)
    assert script.extract_files(tmp_path, {"name": bad.name, "bytes": 2100, "encrypted": False}, work)["status"] == "failed"
    assert script.extract_files(tmp_path, {"name": "z-files-enc.tar", "bytes": 1, "encrypted": True}, work)["status"] == "skipped"
    assert list(work.iterdir()) == []


def test_extract_files_skips_when_the_disk_is_too_small(tmp_path, real_tar, monkeypatch):
    monkeypatch.setattr(script.shutil, "disk_usage", lambda _: SimpleNamespace(free=1000))
    r = script.extract_files(tmp_path, {"name": "x-files.tar", "bytes": 1, "encrypted": False}, tmp_path)
    assert r["status"] == "skipped" and "GB" in r["detail"]


def _fake_client(monkeypatch, code):
    """Stand in for the mariadb client: a real process reading the stream on stdin."""
    real = subprocess.Popen
    monkeypatch.setattr(script.subprocess, "Popen", lambda _argv, **kw: real([sys.executable, "-c", code], **kw))


def test_load_streams_the_uncompressed_dump(tmp_path, monkeypatch):
    out = tmp_path / "received.sql"
    _fake_client(monkeypatch, f"import sys; open({str(out)!r}, 'wb').write(sys.stdin.buffer.read())")
    script.MariaDb(str(tmp_path), "localhost", "u", "p").load("db", make_dump(tmp_path))
    assert out.read_bytes() == GOOD_DUMP


def test_load_raises_the_clients_error(tmp_path, monkeypatch):
    _fake_client(monkeypatch, "import sys; sys.stdin.close(); sys.stderr.write('ERROR 1064 near x'); sys.exit(1)")
    body = GOOD_DUMP + os.urandom(1024) * 4096  # large enough that the writer hits the closed pipe
    with pytest.raises(RuntimeError, match="1064"):
        script.MariaDb(str(tmp_path), "localhost", "u", "p").load("db", make_dump(tmp_path, body=body))


def test_mariadb_options_file_is_private_and_password_not_on_the_command_line(tmp_path):
    db = script.MariaDb(str(tmp_path), "localhost", "root", 'p"w\\x')
    text = Path(db.options).read_text()
    assert 'password="p\\"w\\\\x"' in text
    assert not any("p\"w" in a for a in db._argv("-e", "SELECT 1"))
    if os.name == "posix":
        assert Path(db.options).stat().st_mode & 0o777 == 0o600


# --------------------------------------------------------------------------- evaluation


GOOD_REPORT = {
    "site": SITE,
    "backup": {"name": "x-database.sql.gz", "bytes": 1000, "taken_at": "2026-11-07T02:00:00+00:00"},
    "integrity": {"status": "ok", "detail": "2 tables", "tables": 2, "uncompressed_bytes": 5000},
    "disk": {"db_free_bytes": 10**11, "db_required_bytes": 10**9},
    "import": {"ok": True, "seconds": 12},
    "restored": {"tables": 2, "doctypes": 500, "users": 3, "administrator": True, "apps": [{"app": "frappe", "version": "16.0.0"}]},
    "live_tables": 2,
    "files": {"public_files": {"name": "a.tar", "status": "ok", "files": 2}, "private_files": {"name": "b.tar", "status": "ok", "files": 5}},
    "cleanup": {"ok": True},
    "errors": [],
}


def _statuses(report):
    return {c["id"]: c["status"] for c in restore_test.evaluate(report)}


def test_evaluate_good_report_passes():
    assert set(_statuses(GOOD_REPORT).values()) == {"pass"}


def test_evaluate_failures():
    assert _statuses({**GOOD_REPORT, "import": {"ok": False, "error": "1064"}})["rt_import"] == "fail"
    assert _statuses({**GOOD_REPORT, "restored": {**GOOD_REPORT["restored"], "administrator": False}})["rt_data"] == "fail"
    assert _statuses({**GOOD_REPORT, "restored": {**GOOD_REPORT["restored"], "tables": 1}})["rt_tables"] == "fail"
    assert _statuses({**GOOD_REPORT, "live_tables": 100})["rt_tables"] == "warn"
    assert _statuses({**GOOD_REPORT, "files": {"public_files": {"name": "a", "status": "failed", "detail": "x"}, "private_files": {"status": "missing"}}}) == {
        **_statuses(GOOD_REPORT), "rt_public_files": "fail", "rt_private_files": "warn"}
    assert _statuses({**GOOD_REPORT, "cleanup": {"ok": False, "error": "x"}})["rt_cleanup"] == "fail"
    assert _statuses({**GOOD_REPORT, "errors": ["boom"]})["rt_cleanup"] == "fail"


def test_evaluate_refused():
    disk = _statuses({"backup": GOOD_REPORT["backup"], "disk": {}, "refused": "needs 9 GB"})
    assert disk["rt_disk"] == "fail" and disk["rt_import"] == "skip"
    damaged = _statuses({"backup": GOOD_REPORT["backup"], "refused": "damaged"})
    assert damaged["rt_backup"] == "fail" and "rt_disk" not in damaged
    assert _statuses({"refused": "none"})["rt_backup"] == "fail"


def test_parse_report_handles_string_dict_and_failure():
    assert restore_test.parse_report({"rc": "0", "out": '{"a": 1}'})[0] == {"a": 1}
    assert restore_test.parse_report({"rc": "0", "out": {"a": 1}})[0] == {"a": 1}
    assert restore_test.parse_report({"rc": "0", "out": 'warning\n{"a": 1}'})[0] == {"a": 1}
    report, why = restore_test.parse_report({"rc": "1", "out": "", "err": "Traceback"})
    assert report is None and "Traceback" in why


# --------------------------------------------------------------------------- health rules


def _site(**info):
    return SimpleNamespace(backup_info=info or {"offsite": {"configured": False}, "checker": {"checked_at": utcnow().isoformat()}},
                           last_restore_test={}, site_name=SITE)


def _row(kind="database", hours=1, size=1000, integrity="ok", offsite="confirmed", partial=False, name=None, detail=None):
    return SimpleNamespace(name=name or f"{kind}-{hours}", kind=kind, partial=partial, encrypted=False, bytes=size,
                           taken_at=utcnow() - timedelta(hours=hours), integrity=integrity, integrity_detail=detail,
                           verified_at=None, stats={}, offsite=offsite, local_present=True)


def _full(**kw):
    return [_row("database", **kw), _row("public_files", **kw), _row("private_files", **kw), _row("config", **kw)]


def _health(rows, site=None, cfg=None):
    return {c["id"]: c for c in backups.checks(site or _site(), rows, cfg if cfg is not None else {"enabled": True, "frequency": "daily"})}


def test_not_reported_yet_is_no_data():
    site = SimpleNamespace(backup_info={}, last_restore_test={}, site_name=SITE)
    assert [c["status"] for c in backups.checks(site, [], {})] == ["unknown"]


def test_all_good():
    h = _health(_full())
    assert h["database"]["status"] == h["public_files"]["status"] == h["private_files"]["status"] == "ok"
    assert h["integrity"]["status"] == "ok"
    assert h["restore_test"]["status"] == "unknown"


def test_none_found_fails_unless_backups_are_off():
    assert _health([])["database"]["status"] == "fail"
    off = _health([], cfg={"enabled": False})
    assert off["database"]["status"] == "warn" and "off" in off["database"]["detail"]


@pytest.mark.parametrize(("frequency", "hours", "status"), [
    ("daily", 25, "ok"), ("daily", 27, "warn"), ("daily", 51, "fail"),
    ("twice_daily", 12, "ok"), ("twice_daily", 14, "warn"), ("twice_daily", 27, "fail"),
    ("weekly", 24 * 7, "ok"), ("weekly", 24 * 9, "warn"), ("weekly", 24 * 16, "fail"),
])
def test_age_limits_follow_the_schedule(frequency, hours, status):
    h = _health([_row("database", hours=hours)], cfg={"enabled": True, "frequency": frequency})
    assert h["database"]["status"] == status


def test_files_age_on_their_own():
    h = _health([_row("database"), _row("public_files", hours=100), _row("private_files")])
    assert h["database"]["status"] == "ok" and h["public_files"]["status"] == "fail" and h["private_files"]["status"] == "ok"


def test_partial_backup_does_not_count():
    assert _health([_row("database", partial=True)])["database"]["status"] == "fail"


def test_empty_file_fails():
    assert _health([_row("database", size=0)])["database"]["status"] == "fail"


def test_integrity_rules():
    assert _health(_full(integrity="failed", detail="CRC"))["integrity"]["status"] == "fail"
    assert "CRC" in _health(_full(integrity="failed", detail="CRC"))["integrity"]["detail"]
    assert _health(_full(integrity="warn"))["integrity"]["status"] == "warn"
    assert _health(_full(integrity="skipped"))["integrity"]["status"] == "warn"
    assert _health(_full(integrity="pending", hours=1))["integrity"]["status"] == "ok"  # the hourly check will get to it
    assert _health(_full(integrity="pending", hours=5))["integrity"]["status"] == "warn"


def test_stopped_checker_warns_even_if_old_results_look_good():
    site = _site(offsite={"configured": False}, checker={"checked_at": (utcnow() - timedelta(hours=8)).isoformat()})
    assert _health(_full(), site)["integrity"]["status"] == "warn"
    never = _site(offsite={"configured": False}, checker={})
    assert _health(_full(), never)["integrity"]["status"] == "warn"


def test_size_drop_warns():
    rows = [_row("database", hours=1, size=400, name="new"), _row("database", hours=25, size=1000, name="old")]
    assert _health(rows)["size_change"]["status"] == "warn"
    rows[0].bytes = 900
    assert _health(rows)["size_change"]["status"] == "ok"
    assert "size_change" not in _health(rows[:1])


def _offsite(**kw):
    latest = {"database": {"name": "d", "bytes": 5, "modified_at": kw.pop("at", utcnow().isoformat())}}
    return _site(checker={"checked_at": utcnow().isoformat()}, offsite={"configured": True, "target": "s3://b/p/", "objects": 3, "bytes": 9, "latest": latest, **kw})


def test_offsite_rules():
    assert _health(_full())["offsite"]["status"] == "warn"  # not configured
    assert _health(_full(), _offsite())["offsite"]["status"] == "ok"
    assert _health(_full(), _offsite(error="AccessDenied"))["offsite"]["status"] == "fail"
    assert _health(_full(), _offsite(latest={}))["offsite"]["status"] == "fail"
    assert _health(_full(), _offsite(at=(utcnow() - timedelta(hours=60)).isoformat()))["offsite"]["status"] == "fail"
    assert _health(_full(offsite="mismatch"), _offsite())["offsite"]["status"] == "fail"


def test_last_run_failure_fails():
    site = _site(offsite={}, checker={"checked_at": utcnow().isoformat()}, last_run={"ok": False, "finished_at": "t", "error": "upload failed"})
    h = _health(_full(), site)
    assert h["last_run"]["status"] == "fail" and "upload failed" in h["last_run"]["detail"]


def test_restore_test_rules():
    site = _site()
    site.last_restore_test = {"ok": True, "at": utcnow().isoformat(), "backup": "x"}
    assert _health(_full(), site)["restore_test"]["status"] == "ok"
    site.last_restore_test = {"ok": True, "at": (utcnow() - timedelta(days=91)).isoformat(), "backup": "x"}
    assert _health(_full(), site)["restore_test"]["status"] == "warn"
    site.last_restore_test = {"ok": False, "at": utcnow().isoformat(), "detail": "bad"}
    assert _health(_full(), site)["restore_test"]["status"] == "fail"


# --------------------------------------------------------------------------- end to end through the agent endpoint


def setup_agent(client, db, h):
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    server = dep.servers[0]
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    secret = db.scalar(select(Secret).where(Secret.name == f"monitoring_agent_token:{server.id}"))
    return dep, server, crypto.decrypt(secret.ciphertext)


def backup_section(**kw):
    now = utcnow().isoformat()
    file = {"name": "20261107-x-database.sql.gz", "kind": "database", "partial": False, "encrypted": False, "bytes": 1000, "taken_at": now,
            "integrity": "ok", "detail": "2 tables", "verified_at": now, "tables": 2, "uncompressed_bytes": 5000, "offsite": "confirmed"}
    return {"files": [file], "local_bytes": 1000, "local_count": 1, "checker": {"checked_at": now, "version": "1.0.0"},
            "offsite": {"configured": True, "target": "s3://b/p/", "checked_at": now, "objects": 1, "bytes": 1000,
                        "latest": {"database": {"name": file["name"], "bytes": 1000, "modified_at": now}}},
            "last_run": {"ok": True, "finished_at": now, "s3": "uploaded"}, **kw}


def probe(client, token, site_name, section):
    return client.post("/api/agent/report", json={"samples": [], "frappe": {"probe_version": "1.1.0", "sites": [{"site": site_name, "backups": section}]}},
                       headers={"Authorization": f"Bearer {token}"})


def test_report_is_stored_and_shown(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, server, token = setup_agent(client, db, h)
    assert probe(client, token, dep.site_name, backup_section()).status_code == 200
    view = client.get(f"/api/servers/{server.id}/frappe", headers=h).json()
    b = view["sites"][0]["backup"]
    assert b["latest"][0]["integrity"] == "ok" and b["latest"][0]["stats"]["tables"] == 2
    assert b["history"][0]["bytes"] == 1000 and b["local_count"] == 1
    statuses = {c["id"]: c["status"] for c in b["checks"]}
    assert statuses["database"] == "ok" and statuses["integrity"] == "ok" and statuses["offsite"] == "ok"
    assert statuses["public_files"] == "fail"  # none reported
    assert client.get("/api/monitoring/frappe", headers=h).json()["deployments"][0]["sites"][0]["backup"]["status"] == "fail"


def test_reporting_again_updates_not_duplicates_and_marks_removed_files(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, _, token = setup_agent(client, db, h)
    probe(client, token, dep.site_name, backup_section())
    probe(client, token, dep.site_name, backup_section())
    assert len(db.scalars(select(FrappeBackup)).all()) == 1
    probe(client, token, dep.site_name, backup_section(files=[]))
    db.expire_all()
    assert db.scalars(select(FrappeBackup)).one().local_present is False


def test_server_text_is_masked_and_a_malformed_section_keeps_the_rest(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, _, token = setup_agent(client, db, h)
    section = backup_section(last_run={"ok": False, "error": "failed: password=hunter2secret here"})
    probe(client, token, dep.site_name, section)
    db.expire_all()
    site = db.scalars(select(FrappeSite)).one()
    assert "hunter2secret" not in json.dumps(site.backup_info)
    assert probe(client, token, dep.site_name, {"files": "nonsense"}).status_code == 200
    db.expire_all()
    site = db.scalars(select(FrappeSite)).one()
    assert any("Bad backup report" in e for e in site.errors)
    assert len(db.scalars(select(FrappeBackup)).all()) == 1


def test_retention_keeps_files_still_on_the_server(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, _, token = setup_agent(client, db, h)
    old = (utcnow() - timedelta(days=400)).isoformat()
    now = utcnow().isoformat()
    base = {"partial": False, "encrypted": False, "bytes": 1, "integrity": "ok", "offsite": "unknown"}
    probe(client, token, dep.site_name, {"files": [{**base, "name": "gone", "kind": "database", "taken_at": old},
                                                   {**base, "name": "kept", "kind": "database", "taken_at": old}]})
    probe(client, token, dep.site_name, {"files": [{**base, "name": "kept", "kind": "database", "taken_at": old},
                                                   {**base, "name": "new", "kind": "database", "taken_at": now}]})
    monitoring.purge(db)
    db.commit()
    db.expire_all()
    assert {b.name for b in db.scalars(select(FrappeBackup))} == {"kept", "new"}


# --------------------------------------------------------------------------- restore test runs


def installed(db, dep, user):
    db.add(Run(deployment_id=dep.id, kind=RunKind.execute, status=RunStatus.succeeded, requested_by_id=user.id))
    db.commit()


@pytest.fixture
def queue(monkeypatch):
    from app.workers import tasks

    calls = []
    monkeypatch.setattr(tasks, "enqueue_restore_test", lambda run_id: calls.append(run_id) or "task-1")
    return calls


def test_start_records_the_approval_and_queues(client, db, engineer, queue):
    h = auth_headers(client, engineer.email)
    dep, _, _ = setup_agent(client, db, h)
    installed(db, dep, engineer)
    r = client.post(f"/api/deployments/{dep.id}/restore-tests", json={"site": dep.site_name}, headers=h)
    assert r.status_code == 202, r.text
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    assert run.kind == RunKind.restore_test and run.approved_by_id == engineer.id and run.approved_at is not None
    assert len(queue) == 1
    actions = {a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_id == str(run.id)))}
    assert {"run.approved", "run.started"} <= actions


def test_start_refusals(client, db, engineer, queue):
    h = auth_headers(client, engineer.email)
    dep, _, _ = setup_agent(client, db, h)
    url = f"/api/deployments/{dep.id}/restore-tests"
    assert client.post(url, json={}, headers=h).status_code == 409  # not installed yet
    installed(db, dep, engineer)
    assert client.post(url, json={"site": "other.example.com"}, headers=h).status_code == 409
    assert client.post(url, json={}, headers=h).status_code == 202
    assert client.post(url, json={}, headers=h).status_code == 409  # one at a time
    assert len(queue) == 1


def test_a_restore_test_blocks_a_plan(client, db, engineer, queue):
    h = auth_headers(client, engineer.email)
    dep, _, _ = setup_agent(client, db, h)
    installed(db, dep, engineer)
    client.post(f"/api/deployments/{dep.id}/restore-tests", json={}, headers=h)
    r = client.post(f"/api/deployments/{dep.id}/plan", headers=h)
    assert r.status_code == 409 and "restore test" in r.json()["detail"]


def test_production_needs_an_admin(client, db, admin, engineer, queue):
    from app.models import Environment

    h = auth_headers(client, engineer.email)
    dep, server, _ = setup_agent(client, db, h)
    installed(db, dep, engineer)
    server.environment = Environment.production
    db.commit()
    url = f"/api/deployments/{dep.id}/restore-tests"
    assert client.post(url, json={}, headers=h).status_code == 403
    assert client.post(url, json={}, headers=auth_headers(client, admin.email)).status_code == 202


def _fake_runner(report=None, secret_in_output=None, rc=0, status="successful"):
    def run(playbook, inventory, private_key, **kw):
        run.calls.append({"playbook": playbook, "extravars": kw["extravars"], "check": kw.get("check", False)})
        if report is not None:
            kw["on_event"]({"event": "runner_on_ok", "stdout": f"report {secret_in_output or ''}",
                            "event_data": {"task": restore_test.REPORT_TASK, "res": {"msg": {"rc": "0", "out": json.dumps(report), "err": ""}}}})
        out = ansible_run.PlaybookOutcome()
        out.rc, out.status = rc, status
        return out

    run.calls = []
    return run


def _started(client, db, engineer, queue):
    h = auth_headers(client, engineer.email)
    dep, _, token = setup_agent(client, db, h)
    installed(db, dep, engineer)
    probe(client, token, dep.site_name, backup_section())
    r = client.post(f"/api/deployments/{dep.id}/restore-tests", json={}, headers=h)
    return dep, db.get(Run, uuid.UUID(r.json()["id"]))


def test_execute_passes_records_on_the_site(client, db, engineer, queue):
    dep, run = _started(client, db, engineer, queue)
    deploy.ensure_credentials(db, dep, engineer)
    db.commit()
    fake = _fake_runner(GOOD_REPORT)
    restore_test.execute(db, run, runner=fake)
    assert run.status == RunStatus.succeeded and run.result["summary"]["passed"] is True
    extra = fake.calls[0]["extravars"]
    assert fake.calls[0]["playbook"].endswith("restore_test.yml") and fake.calls[0]["check"] is False
    assert extra["lp_site_name"] == dep.site_name and len(extra["lp_restore_token"]) == 12
    assert "lp_admin_password" not in extra and "lp_backup_secret_access_key" not in extra  # only what it needs
    db.expire_all()
    site = db.scalars(select(FrappeSite)).one()
    assert site.last_restore_test["ok"] is True and site.last_restore_test["run_id"] == str(run.id)


def test_execute_failure_is_recorded_and_secrets_are_masked(client, db, engineer, queue):
    dep, run = _started(client, db, engineer, queue)
    deploy.ensure_credentials(db, dep, engineer)
    db.commit()
    root = next(secret for secret in db.scalars(select(Secret).where(Secret.deployment_id == dep.id)) if secret.name == "mariadb_root_password")
    password = crypto.decrypt(root.ciphertext)
    report = {**GOOD_REPORT, "import": {"ok": False, "error": f"denied for {password}"}}
    restore_test.execute(db, run, runner=_fake_runner(report, secret_in_output=password))
    assert run.status == RunStatus.failed
    assert password not in json.dumps(run.result) and password not in run.steps[0].log
    db.expire_all()
    assert db.scalars(select(FrappeSite)).one().last_restore_test["ok"] is False


def test_execute_without_a_report_fails_cleanly(client, db, engineer, queue):
    dep, run = _started(client, db, engineer, queue)
    deploy.ensure_credentials(db, dep, engineer)
    db.commit()
    restore_test.execute(db, run, runner=_fake_runner(None, rc=2, status="failed"))
    assert run.status == RunStatus.failed and "no report" in run.error_summary


def test_execute_refuses_without_approval(client, db, engineer, queue):
    dep, run = _started(client, db, engineer, queue)
    run.approved_by_id = None
    db.commit()
    fake = _fake_runner(GOOD_REPORT)
    restore_test.execute(db, run, runner=fake)
    assert run.status == RunStatus.failed and fake.calls == [] and "approval" in run.error_summary


# --------------------------------------------------------------------------- Ansible files


def test_restore_role_keeps_the_password_out_of_logs():
    tasks = yaml.safe_load((ANSIBLE / "roles" / "restore_test" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    task = next(t for t in tasks if t["name"] == "Run the restore test")
    assert task["no_log"] is True and "stdin" in task["ansible.builtin.command"]
    assert "argv" in task["ansible.builtin.command"]
    assert "lp_db_root_password" not in str(task["ansible.builtin.command"]["argv"])
    assert any(t["name"] == restore_test.REPORT_TASK for t in tasks)


def test_checker_is_scheduled_with_the_probe():
    tasks = yaml.safe_load((ANSIBLE / "roles" / "monitoring" / "tasks" / "agent.yml").read_text(encoding="utf-8"))
    agent = next(t for t in tasks if t["name"] == "Launchpad monitoring agent")["block"]
    block = next(t for t in agent if t["name"] == "Backup checker (primary app server)")
    assert block["when"] == "lp_agent_frappe_probe | bool"
    cron = next(t for t in block["block"] if "ansible.builtin.cron" in t)["ansible.builtin.cron"]
    assert "flock -n" in cron["job"] and "lp_backup_check.py" in cron["job"] and cron["user"] == "{{ lp_agent_bench_user }}"
    assert cron["job"].startswith("LP_BENCH_PATH=")
