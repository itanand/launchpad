"""Launchpad: the first user of a site launched from the client portal (Phase 21). Installed by Ansible (role: day2).

Run with the bench's own Python from the bench's sites directory, as the bench user, with a JSON request on stdin:

    cd <bench>/sites && ../env/bin/python /usr/local/lib/launchpad/lp_portal_user.py < request.json

    {"site", "email", "first_name", "last_name", "key", "time_zone", "country"}

Creates the user (System Manager, no welcome email), sets the site's time zone and country if given, and makes the
user's set-password link use `key`, a one-time key Launchpad generated and emails to the user. The key is never
printed. Prints one JSON line: {"ok": true, "user": email, "created": bool} or {"ok": false, "error": ...}.
Running it again is safe: the user is kept, roles are added once, and the key is replaced.
"""

from __future__ import annotations

import json
import sys


def set_reset_key(frappe, user, key: str) -> None:
    """Make Frappe's own reset-password flow use `key`, whatever the Frappe version stores (a hash in v15+, the key
    itself before): call User.reset_password with Frappe's key generators returning `key` for this one call."""
    import frappe.core.doctype.user.user as user_module  # noqa: PLC0415

    patched = []
    for mod, name in ((frappe, "generate_hash"), (user_module, "random_string"), (user_module, "generate_hash")):
        if hasattr(mod, name):
            patched.append((mod, name, getattr(mod, name)))
            setattr(mod, name, lambda *a, **k: key)
    try:
        link = user.reset_password(send_email=False)
    finally:
        for mod, name, original in patched:
            setattr(mod, name, original)
    if not isinstance(link, str) or key not in link:
        raise RuntimeError("Frappe didn't use the set-password key")


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    try:
        import frappe  # noqa: PLC0415 — only importable inside the bench's environment

        frappe.init(site=req["site"], sites_path=".")
        frappe.connect()
        try:
            email = str(req["email"]).strip().lower()
            created = False
            if not frappe.db.exists("User", email):
                doc = frappe.get_doc({
                    "doctype": "User", "email": email, "enabled": 1, "user_type": "System User",
                    "first_name": (req.get("first_name") or email.split("@")[0])[:140],
                    "last_name": (req.get("last_name") or "")[:140], "send_welcome_email": 0,
                })
                doc.flags.no_welcome_mail = True
                doc.insert(ignore_permissions=True)
                created = True
            user = frappe.get_doc("User", email)
            if "System Manager" not in {r.role for r in user.get("roles") or []}:
                user.flags.no_welcome_mail = True
                user.add_roles("System Manager")
            settings = {k: req[k] for k in ("time_zone", "country") if req.get(k)}
            if settings:
                ss = frappe.get_single("System Settings")
                for k, v in settings.items():
                    ss.set(k, v)
                ss.flags.ignore_mandatory = True
                ss.save(ignore_permissions=True)
            set_reset_key(frappe, user, str(req["key"]))
            frappe.db.commit()
        finally:
            frappe.destroy()
    except Exception as exc:  # noqa: BLE001 — report what failed instead of a traceback (never the key)
        msg = str(exc).replace(str(req.get("key") or "\0"), "***")
        print(json.dumps({"ok": False, "error": f"{exc.__class__.__name__}: {msg[:300]}"}))
        return 1
    print(json.dumps({"ok": True, "user": email, "created": created}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
