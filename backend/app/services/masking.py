"""Mask secrets in every log line that is streamed or stored."""

import re

MASK = "********"

# Defense in depth: anything that looks like a private key block or a password assignment.
_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)\b([a-z0-9_]*(?:password|passwd|secret|token|access_key|secret_key)[a-z0-9_]*)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
]


class Masker:
    def __init__(self, secrets: list[str] | None = None):
        # Longest first, so a secret containing another is masked whole.
        self._secrets = sorted({s for s in (secrets or []) if s and len(s) >= 4}, key=len, reverse=True)

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 4 and secret not in self._secrets:
            self._secrets.append(secret)
            self._secrets.sort(key=len, reverse=True)

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for s in self._secrets:
            text = text.replace(s, MASK)
        text = _PATTERNS[0].sub(MASK, text)
        text = _PATTERNS[1].sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
        return text
