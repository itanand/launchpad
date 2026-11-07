"""Suggest a fix for a failed run from its (masked) error text and log excerpt.

Rules are ordered: the first match wins. Each hint ends with what to do next, usually
"resume from the failed step". Keep them specific: a wrong hint is worse than none.
"""

import re

_RULES: list[tuple[str, str]] = [
    (r"Permission denied \(publickey",
     "The server rejected Launchpad's SSH key. Add the client's public key to the SSH user's "
     "~/.ssh/authorized_keys, then resume."),
    (r"UNREACHABLE|Failed to connect to the host via ssh|Connection timed out during banner|No route to host",
     "Launchpad lost SSH access to the server. Check that it is running, that the IP hasn't changed, and that "
     "port 22 is open to Launchpad, then resume."),
    (r"Could not get lock|Unable to acquire the dpkg frontend lock|dpkg was interrupted",
     "Another apt/dpkg process held the package lock (often unattended-upgrades on a fresh server). Wait a few "
     "minutes, or run 'sudo dpkg --configure -a' if dpkg was interrupted, then resume."),
    (r"No space left on device",
     "The server ran out of disk space. Free space or grow the disk (df -h), then resume."),
    (r"JavaScript heap out of memory|Cannot allocate memory|MemoryError|\bKilled\b|oom-kill",
     "The server ran out of memory (usually during the asset build). Add swap or use a larger server, then resume."),
    (r"Temporary failure resolving|Could not resolve host|Name or service not known|Failed to establish a new connection",
     "The server couldn't reach the internet (DNS or outbound traffic). Check its DNS resolver and that outbound "
     "HTTPS is allowed, then resume."),
    (r"Access denied for user 'root'",
     "MariaDB refused the root password. The server probably had MariaDB already, with a different root password. "
     "Use a fresh server, or reset the MariaDB root password to the one Launchpad stored, then resume."),
    (r"too many certificates|rateLimited|rate limit",
     "Let's Encrypt rate-limited this domain. Wait for the limit to reset (see the error for the time), or turn "
     "SSL off for now, then resume."),
    (r"DNS problem|NXDOMAIN|Timeout during connect \(likely firewall problem\)|Challenge failed|acme:error:unauthorized",
     "Let's Encrypt couldn't validate the domain. Point the site's DNS A record at the web server's public IP and "
     "open port 80 to the internet, then resume."),
    (r"Repository not found|could not read Username|Authentication failed for",
     "Git couldn't access an app repository. A private custom app needs an access token in its URL or a deploy "
     "key on the server. Fix the repo URL, then plan again."),
    (r"Remote branch .* not found|couldn't find remote ref|did not match any file\(s\) known to git",
     "An app branch doesn't exist. Fix the branch in the deployment, then plan again."),
    (r"InvalidAccessKeyId|SignatureDoesNotMatch|NoSuchBucket|AccessDenied|NoCredentialsError",
     "The backup upload to S3 failed: check the bucket name, region and keys (they need s3:PutObject, "
     "s3:ListBucket and s3:DeleteObject on the prefix), then resume from the backups step."),
    (r"No module named 'pkg_resources'",
     "Supervisor can't start because the system Python has lost pkg_resources. Launchpad repairs this in the "
     "production services step: resume from that step."),
    (r"Redis (Queue|Cache) runs @|Error 111 connecting to 127\.0\.0\.1:1[13]000",
     "Bench's Redis isn't running, and supervisor is what starts it. Check 'sudo supervisorctl status' on the "
     "server, then resume from the production services step."),
    (r"a (terminal|password) is required|is not in the sudoers file",
     "The frappe user doesn't have passwordless sudo yet. Run the install again from the 'Base system' step, "
     "which adds it."),
    (r"not RUNNING",
     "Some bench processes didn't start. On the server, check 'sudo supervisorctl status' and the logs in "
     "/home/frappe/frappe-bench/logs/, then resume."),
    (r"Address already in use",
     "A port Launchpad needs is already in use by another service. Stop that service or use a clean server, "
     "then resume."),
    (r"Timeout \(\d+s\) waiting|timed out",
     "A step timed out, usually a slow network or package mirror. Resume to try it again."),
]
_COMPILED = [(re.compile(p, re.IGNORECASE), h) for p, h in _RULES]


def suggest(*texts: str | None) -> str | None:
    blob = "\n".join(t for t in texts if t)
    for pattern, hint in _COMPILED:
        if pattern.search(blob):
            return hint
    return None


def excerpt(log: str | None, lines: int = 40) -> str:
    """The last `lines` lines of a (masked) log."""
    return "\n".join((log or "").rstrip().splitlines()[-lines:])
