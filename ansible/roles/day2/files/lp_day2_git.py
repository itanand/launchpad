#!/usr/bin/python3
"""Launchpad day-2 git helper. Installed by Ansible (role: day2); do not edit here.

Runs as the bench user with the system Python. Settings are one JSON object on stdin; the result is one JSON line.

  status     for each app: remote (bench clones with "upstream"), branch, commit, local changes; with fetch=true it
             also fetches the branch and reports how many commits it is behind and their one-line log.
  ls_remote  the head commit of a branch in a repository (an app that isn't on the bench yet).
  commits    {app: commit} for every app on the bench (the rollback point).
  pull       fast-forward one app to the fetched head of its branch (never a merge, never a reset).
  reset      the rollback: move apps back to their recorded commits, and take apps that weren't on the bench before off
             it again (apps.txt, the app directory, the Python package).

Never prints credentials: repository URLs are reported without any user:password part.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

CRED = re.compile(r"(https?://)[^@/\s]+@")


def git(app_dir: str, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", app_dir, *args], capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def clean(text: str) -> str:
    return CRED.sub(r"\1", text or "").strip()[-400:]


def bench_apps(bench: str) -> list[str]:
    try:
        with open(os.path.join(bench, "sites", "apps.txt"), encoding="utf-8") as f:
            return [n.strip() for n in f if n.strip()]
    except OSError:
        return []


def remote_of(app_dir: str) -> str:
    names = git(app_dir, "remote").stdout.split()
    return "upstream" if "upstream" in names else (names[0] if names else "origin")


def status(cfg: dict) -> dict:
    bench = cfg["bench_path"]
    apps = cfg.get("apps") or bench_apps(bench)
    branches = cfg.get("branches") or {}
    out = {}
    for app in apps:
        d = os.path.join(bench, "apps", app)
        if not os.path.isdir(os.path.join(d, ".git")):
            out[app] = {"error": "not a git checkout"}
            continue
        remote = remote_of(d)
        branch = branches.get(app) or git(d, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        info = {"remote": remote, "branch": branch, "commit": git(d, "rev-parse", "HEAD").stdout.strip(),
                "dirty": bool(git(d, "status", "--porcelain", "--untracked-files=no").stdout.strip())}
        if cfg.get("fetch"):
            f = git(d, "fetch", "--quiet", remote, branch, timeout=600)
            if f.returncode != 0:
                info["error"] = clean(f.stderr) or f"git fetch exited {f.returncode}"
            else:
                info["behind"] = int(git(d, "rev-list", "--count", "HEAD..FETCH_HEAD").stdout.strip() or 0)
                info["head"] = git(d, "rev-parse", "FETCH_HEAD").stdout.strip()
                info["log"] = git(d, "log", "--oneline", "--no-decorate", "-n", "30", "HEAD..FETCH_HEAD").stdout.splitlines()
        out[app] = info
    return {"ok": True, "apps": out}


def ls_remote(cfg: dict) -> dict:
    r = subprocess.run(["git", "ls-remote", cfg["url"], f"refs/heads/{cfg['branch']}"], capture_output=True, text=True, timeout=120,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode != 0:
        return {"ok": False, "error": clean(r.stderr) or f"git ls-remote exited {r.returncode}"}
    head = r.stdout.split()[0] if r.stdout.split() else ""
    return {"ok": bool(head), "head": head, **({} if head else {"error": f"branch {cfg['branch']} not found"})}


def commits(cfg: dict) -> dict:
    bench = cfg["bench_path"]
    return {"ok": True, "commits": {a: git(os.path.join(bench, "apps", a), "rev-parse", "HEAD").stdout.strip() for a in bench_apps(bench)}}


def pull(cfg: dict) -> dict:
    d = os.path.join(cfg["bench_path"], "apps", cfg["app"])
    remote = remote_of(d)
    branch = cfg.get("branch") or git(d, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    f = git(d, "fetch", "--quiet", remote, branch, timeout=600)
    if f.returncode != 0:
        return {"ok": False, "error": clean(f.stderr)}
    m = git(d, "merge", "--ff-only", "FETCH_HEAD")
    if m.returncode != 0:
        return {"ok": False, "error": clean(m.stderr) or "not a fast-forward"}
    return {"ok": True, "commit": git(d, "rev-parse", "HEAD").stdout.strip()}


def reset(cfg: dict) -> dict:
    bench = cfg["bench_path"]
    before = cfg.get("commits") or {}
    done, problems = [], []
    for app in bench_apps(bench):
        d = os.path.join(bench, "apps", app)
        if app not in before:
            # Not on the bench before the change: take it off again.
            apps_txt = os.path.join(bench, "sites", "apps.txt")
            names = [n for n in bench_apps(bench) if n != app]
            with open(apps_txt, "w", encoding="utf-8") as f:
                f.write("\n".join(names) + "\n")
            try:
                subprocess.run([os.path.join(bench, "env", "bin", "pip"), "uninstall", "-y", app], capture_output=True, timeout=300)
            except (OSError, subprocess.SubprocessError):
                problems.append(f"{app}: couldn't uninstall the Python package")
            shutil.rmtree(d, ignore_errors=True)
            done.append(f"{app}: removed")
            continue
        head = git(d, "rev-parse", "HEAD").stdout.strip()
        if head and head != before[app]:
            r = git(d, "reset", "--hard", "--quiet", before[app])
            (done if r.returncode == 0 else problems).append(f"{app}: {'back to ' + before[app][:10] if r.returncode == 0 else clean(r.stderr)}")
    return {"ok": not problems, "done": done, "problems": problems, "code_changed": bool(done)}


ACTIONS = {"status": status, "ls_remote": ls_remote, "commits": commits, "pull": pull, "reset": reset}


def main() -> int:
    cfg = json.loads(sys.stdin.read() or "{}")
    action = ACTIONS.get(cfg.get("action"))
    if action is None:
        print(json.dumps({"ok": False, "error": f"unknown action {cfg.get('action')!r}"}))
        return 2
    try:
        out = action(cfg)
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "error": f"{exc.__class__.__name__}: {clean(str(exc))}"}
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
