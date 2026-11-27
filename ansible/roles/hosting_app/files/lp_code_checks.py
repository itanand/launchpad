#!/usr/bin/env python3
"""Launchpad code checks: turn scanner reports into one compact list of findings (Phase 20D, D30/D32).

Runs on the hosting server after the scanners (pinned images, see ansible/versions.yml `shield.scanners`) wrote their
JSON reports into one folder, and on the Launchpad worker for custom Frappe apps and generated Terraform (the backend
imports this file). Python standard library only.

    python3 lp_code_checks.py <code|image|dast|frappe|iac> <report-folder> [--strip <path prefix>]

Prints {"findings": [...], "tools": {...}, "sbom": [...]} as JSON. A found secret is reported as file, line and rule
only: its value (gitleaks `Secret`/`Match`, trivy `Code`) is never copied into the output.
"""

import hashlib
import json
import os
import sys

MAX_FINDINGS = 500
MAX_COMPONENTS = 5000
RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
REPORTS = {
    "gitleaks": "gitleaks.json", "semgrep": "semgrep.json", "trivy_fs": "trivy-fs.json", "hadolint": "hadolint.json",
    "trivy_image": "trivy-image.json", "syft": "sbom.json", "zap": "zap.json", "trivy_config": "trivy-config.json",
    "bandit": "bandit.json",
}
MODES = {
    "code": ["gitleaks", "semgrep", "trivy_fs", "hadolint"],
    "image": ["trivy_image", "syft"],
    "dast": ["zap"],
    "frappe": ["gitleaks", "bandit", "trivy_fs"],
    "iac": ["trivy_config"],
}
SECRET_FIX = ("Remove the secret from the code and from the git history, rotate it (treat it as leaked), and load it "
              "from an environment variable instead (App hosting: Environment variables).")


def _fp(*parts) -> str:
    return hashlib.sha256("|".join(str(p or "") for p in parts).encode()).hexdigest()[:16]


def _path(p, strip):
    p = str(p or "")
    for prefix in [x for x in (strip, "/src/", "/src") if x]:
        if p.startswith(prefix):
            p = p[len(prefix):]
    return p.lstrip("/") or None


def _load(folder, tool):
    path = os.path.join(folder, REPORTS[tool])
    if not os.path.exists(path):
        return None, "not run"
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read().strip()
        return (json.loads(text) if text else []), "ok"
    except (OSError, ValueError) as exc:
        return None, f"error: unreadable report ({exc.__class__.__name__})"


def _sev(value, mapping, default="medium"):
    return mapping.get(str(value or "").upper(), default)


TRIVY_SEV = {"CRITICAL": "critical", "HIGH": "high", "MEDIUM": "medium", "LOW": "low", "UNKNOWN": "info"}


def gitleaks(data, strip):
    out = []
    for f in (data if isinstance(data, list) else []):
        file_, rule = _path(f.get("File"), strip), f.get("RuleID") or "secret"
        out.append({"tool": "gitleaks", "category": "secret", "rule": rule, "severity": "critical",
                    "title": f"Secret in code: {f.get('Description') or rule}", "file": file_, "line": f.get("StartLine"),
                    "fix": SECRET_FIX, "fingerprint": _fp("gitleaks", rule, file_, f.get("StartLine"))})
    return out


def semgrep(data, strip):
    out = []
    for r in (data or {}).get("results", []) if isinstance(data, dict) else []:
        extra = r.get("extra") or {}
        sev = _sev(extra.get("severity"), {"ERROR": "high", "WARNING": "medium", "INFO": "low"})
        meta = extra.get("metadata") or {}
        if str(meta.get("confidence", "")).upper() == "LOW" and sev == "high":
            sev = "medium"
        file_, rule = _path(r.get("path"), strip), r.get("check_id") or "semgrep"
        msg = " ".join(str(extra.get("message") or rule).split())
        out.append({"tool": "semgrep", "category": "sast", "rule": rule.split(".")[-1], "severity": sev,
                    "title": msg[:300], "file": file_, "line": (r.get("start") or {}).get("line"),
                    "fix": (f"Suggested change: {extra['fix']}" if extra.get("fix") else
                            "Review the flagged code; see the rule's references for the safe pattern."),
                    "reference": (meta.get("references") or [None])[0] if isinstance(meta.get("references"), list) else None,
                    "fingerprint": _fp("semgrep", rule, file_, msg[:120])})
    return out


def bandit(data, strip):
    out = []
    for r in (data or {}).get("results", []) if isinstance(data, dict) else []:
        sev = _sev(r.get("issue_severity"), {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"})
        if r.get("issue_confidence") == "LOW" and sev != "low":
            sev = "low"
        file_, rule = _path(r.get("filename"), strip), r.get("test_id") or "bandit"
        out.append({"tool": "bandit", "category": "sast", "rule": f"{rule} {r.get('test_name') or ''}".strip(),
                    "severity": sev, "title": str(r.get("issue_text") or rule)[:300], "file": file_,
                    "line": r.get("line_number"), "fix": "Review the flagged code; " + (r.get("more_info") or "see the bandit docs."),
                    "fingerprint": _fp("bandit", rule, file_, r.get("issue_text"))})
    return out


def _trivy_vulns(data, strip, tool, category):
    out = []
    for res in (data or {}).get("Results", []) if isinstance(data, dict) else []:
        target = _path(res.get("Target"), strip)
        for v in res.get("Vulnerabilities") or []:
            pkg, fixed = v.get("PkgName"), v.get("FixedVersion")
            vid = v.get("VulnerabilityID") or "vuln"
            out.append({"tool": tool, "category": category, "rule": vid, "severity": _sev(v.get("Severity"), TRIVY_SEV),
                        "title": f"{vid} in {pkg} {v.get('InstalledVersion') or ''}: {str(v.get('Title') or '')[:160]}".strip(),
                        "file": target, "line": None, "package": pkg, "installed": v.get("InstalledVersion"), "fixed": fixed,
                        "fix": (f"Upgrade {pkg} to {fixed} or later." if fixed else
                                f"No fixed version of {pkg} yet: check whether the code path is used, or replace the package."),
                        "reference": v.get("PrimaryURL"), "fingerprint": _fp(tool, vid, target, pkg)})
        for s in res.get("Secrets") or []:  # trivy's own secret scanner: never copy `Code`/`Match`
            rule = s.get("RuleID") or "secret"
            out.append({"tool": tool, "category": "secret", "rule": rule, "severity": "critical",
                        "title": f"Secret: {s.get('Title') or rule}", "file": target, "line": s.get("StartLine"),
                        "fix": SECRET_FIX, "fingerprint": _fp(tool, rule, target, s.get("StartLine"))})
    return out


def trivy_config(data, strip):
    out = []
    for res in (data or {}).get("Results", []) if isinstance(data, dict) else []:
        target = _path(res.get("Target"), strip)
        for m in res.get("Misconfigurations") or []:
            if m.get("Status") == "PASS":
                continue
            rid = m.get("AVDID") or m.get("ID") or "misconfig"
            cause = m.get("CauseMetadata") or {}
            out.append({"tool": "trivy", "category": "iac", "rule": rid, "severity": _sev(m.get("Severity"), TRIVY_SEV),
                        "title": f"{m.get('Title') or rid}: {str(m.get('Message') or '')[:200]}".strip(": "),
                        "file": target, "line": cause.get("StartLine"), "fix": m.get("Resolution") or "See the reference.",
                        "reference": m.get("PrimaryURL"), "fingerprint": _fp("trivy-config", rid, target, cause.get("Resource"))})
    return out


def hadolint(data, strip):
    out = []
    for h in (data if isinstance(data, list) else []):
        sev = {"error": "medium", "warning": "low"}.get(h.get("level"), "info")
        file_, rule = _path(h.get("file"), strip), h.get("code") or "hadolint"
        out.append({"tool": "hadolint", "category": "dockerfile", "rule": rule, "severity": sev,
                    "title": str(h.get("message") or rule)[:300], "file": file_, "line": h.get("line"),
                    "fix": f"See https://github.com/hadolint/hadolint/wiki/{rule}" if rule.startswith(("DL", "SC")) else "",
                    "fingerprint": _fp("hadolint", rule, file_, h.get("message"))})
    return out


def zap(data, strip):
    out = []
    for site in (data or {}).get("site", []) if isinstance(data, dict) else []:
        for a in site.get("alerts") or []:
            sev = {"3": "high", "2": "medium", "1": "low"}.get(str(a.get("riskcode")), "info")
            inst = (a.get("instances") or [{}])[0]
            fix = " ".join(str(a.get("solution") or "").replace("<p>", " ").replace("</p>", " ").split())
            out.append({"tool": "zap", "category": "dast", "rule": str(a.get("pluginid") or a.get("alertRef") or "zap"),
                        "severity": sev, "title": str(a.get("alert") or a.get("name") or "ZAP alert")[:300],
                        "file": inst.get("uri"), "line": None, "fix": fix[:600] or "See the reference.",
                        "reference": (str(a.get("reference") or "").replace("<p>", " ").split() or [None])[0],
                        "fingerprint": _fp("zap", a.get("pluginid"), site.get("@name"))})
    return out


def sbom(data):
    comps = []
    for c in (data or {}).get("components", []) if isinstance(data, dict) else []:
        comps.append({"name": c.get("name"), "version": c.get("version"), "type": c.get("type"), "purl": c.get("purl")})
        if len(comps) >= MAX_COMPONENTS:
            break
    return comps


PARSERS = {"gitleaks": gitleaks, "semgrep": semgrep, "bandit": bandit, "hadolint": hadolint, "zap": zap,
           "trivy_config": trivy_config,
           "trivy_fs": lambda d, s: _trivy_vulns(d, s, "trivy", "dependency"),
           "trivy_image": lambda d, s: _trivy_vulns(d, s, "trivy", "image")}


def normalise(mode, folder, strip=None):
    findings, tools, components = [], {}, None
    for tool in MODES[mode]:
        data, state = _load(folder, tool)
        tools[tool] = state
        if data is None:
            continue
        try:
            if tool == "syft":
                components = sbom(data)
            else:
                findings += PARSERS[tool](data, strip)
        except Exception as exc:  # noqa: BLE001 - one odd report must not lose the others
            tools[tool] = f"error: {exc.__class__.__name__}"
    seen, unique = set(), []
    for f in sorted(findings, key=lambda f: (RANK.get(f["severity"], 9), f.get("file") or "", f.get("line") or 0)):
        if f["fingerprint"] not in seen:
            seen.add(f["fingerprint"])
            unique.append({k: v for k, v in f.items() if v is not None})
    out = {"findings": unique[:MAX_FINDINGS], "total": len(unique), "tools": tools}
    if components is not None:
        out["sbom"] = components
    return out


def main(argv):
    if len(argv) < 3 or argv[1] not in MODES:
        print(json.dumps({"error": "usage: lp_code_checks.py <" + "|".join(MODES) + "> <folder> [--strip prefix]"}))
        return 2
    strip = argv[argv.index("--strip") + 1] if "--strip" in argv else None
    print(json.dumps(normalise(argv[1], argv[2], strip)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
