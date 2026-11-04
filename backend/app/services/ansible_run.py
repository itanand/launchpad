"""Run Ansible playbooks with ansible-runner. The only place ansible is invoked."""

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import get_settings


@dataclass
class PlaybookOutcome:
    reports: dict[str, dict] = field(default_factory=dict)  # host -> preflight report facts
    unreachable: dict[str, str] = field(default_factory=dict)  # host -> message
    failed: dict[str, str] = field(default_factory=dict)  # host -> first failure message
    stdout: str = ""
    rc: int = 0
    status: str = "successful"


def event_msg(res: dict) -> str:
    return str(res.get("msg") or res.get("stderr") or res.get("module_stderr") or "")[:2000]


def run(
    playbook: str,
    inventory: dict,
    private_key: str,
    *,
    extravars: dict | None = None,
    check: bool = False,
    tags: list[str] | None = None,
    on_event: Callable[[dict], None] | None = None,
    timeout: int = 900,
) -> PlaybookOutcome:
    """Run `playbook`. `on_event` receives every ansible-runner event (with masked-later stdout).

    Secrets in `extravars` and the private key exist only in a temporary directory that is
    deleted when the run ends. Imported lazily: ansible doesn't run on Windows.
    """
    import ansible_runner  # noqa: PLC0415

    settings = get_settings()
    known_hosts = settings.ssh_known_hosts_file
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    outcome = PlaybookOutcome()

    cmdline = []
    if check:
        cmdline += ["--check", "--diff"]
    if tags:
        cmdline += ["--tags", ",".join(tags)]

    def handle(event: dict) -> bool:
        data = event.get("event_data", {})
        host = data.get("host")
        res = data.get("res", {}) or {}
        name = event.get("event")
        if name == "runner_on_unreachable":
            outcome.unreachable[host] = event_msg(res)
        elif name == "runner_on_failed" and not data.get("ignore_errors"):
            outcome.failed.setdefault(host, event_msg(res))
        if on_event:
            on_event(event)
        return True

    with tempfile.TemporaryDirectory(prefix="lp-run-") as tmp:
        r = ansible_runner.run(
            private_data_dir=tmp,
            playbook=str(Path(playbook).resolve()),
            inventory=inventory,
            extravars=extravars or {},
            ssh_key=private_key,
            cmdline=" ".join(cmdline) or None,
            envvars={
                "ANSIBLE_ROLES_PATH": str(settings.ansible_dir / "roles"),
                "ANSIBLE_HOST_KEY_CHECKING": "True",
                "ANSIBLE_SSH_ARGS": f"-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known_hosts} "
                "-o ControlMaster=auto -o ControlPersist=60s -o ConnectTimeout=15 -o ServerAliveInterval=30",
                "ANSIBLE_PIPELINING": "True",
                "ANSIBLE_TIMEOUT": "30",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "False",
                "ANSIBLE_PYTHON_INTERPRETER": "/usr/bin/python3",
                "ANSIBLE_DEPRECATION_WARNINGS": "False",
                "ANSIBLE_DISPLAY_SKIPPED_HOSTS": "False",
            },
            event_handler=handle,
            quiet=True,
            timeout=timeout,
        )
        outcome.rc = r.rc
        outcome.status = r.status
        try:
            outcome.stdout = r.stdout.read()
        except Exception:  # noqa: BLE001
            outcome.stdout = ""
    return outcome
