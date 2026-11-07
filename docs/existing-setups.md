# Existing client setups (monitor only)

For clients whose sites already run. Launchpad watches them and changes nothing except adding its
monitoring agent. Design: docs/decisions.md D21.

## Add one

1. Client page: create a project (it gets Production, UAT, Staging, Development stages).
2. Add the client's Launchpad public key (client page) to `~/.ssh/authorized_keys` of the SSH user on each
   server. That user needs passwordless sudo to install the agent (the scan itself works without sudo,
   but then only sees benches that user can read).
3. **Existing setups -> Add existing setup**: pick client, project, stage; enter the servers and their
   roles (which one runs the bench, nginx, MariaDB). Leave the bench user/path blank to let the scan find it.
4. **Run scan** (read-only). It shows each bench, its sites, apps, versions and ports, and a free bench
   name and port set for another setup on that server.
5. **Plan the agent install**, review the plan (a dry run), and approve. Production stages need an admin.
6. The servers appear on **Monitoring**, with Frappe and backup health on the server page.

## What the agent install adds on the server

- system user `lp-agent`, `/usr/local/lib/launchpad/`, `/etc/launchpad/agent.json` (mode 0600)
- `/etc/sudoers.d/launchpad-agent` (checked with `visudo`): `supervisorctl status`, and on the primary app
  server the Frappe probe as the bench user
- systemd service `launchpad-agent`
- primary app server: `<bench parent>/.launchpad/` and an hourly low-priority `launchpad-backup-check`
  line in the bench user's crontab

## Remove the agent from a server

Revoke the agent on the Monitoring page first, then on the server:

```
sudo systemctl disable --now launchpad-agent
sudo rm -f /etc/systemd/system/launchpad-agent.service /etc/sudoers.d/launchpad-agent
sudo systemctl daemon-reload
sudo rm -rf /etc/launchpad /usr/local/lib/launchpad
sudo userdel lp-agent
# primary app server only (replace frappe and the path with the bench user and bench parent folder):
sudo crontab -u frappe -e          # delete the "#Ansible: launchpad-backup-check" line and the line after it
sudo rm -rf /home/frappe/.launchpad
```

## Not available for existing setups (yet)

- Post-install verification and restore tests: both need the MariaDB root / Administrator passwords,
  which Launchpad doesn't hold for setups it didn't build.
- Installing a second bench on the same server: the scan suggests the name and ports; the install is the
  next step to build.
