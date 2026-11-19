# Launch for testing (Phase 14 plan)

Goal: put the current build in front of the team at https://launchpad.8848digital.com and run every
"Done when" check on real, throwaway servers. Nothing here touches a client's real servers.

Testers follow [user-guide.md](user-guide.md). Results go into [test-plan.md](test-plan.md) with a date.

## Stage 0: Ready the Launchpad host (owner: Claude, with approval)

| # | Task | Status |
|---|---|---|
| 0.1 | Deploy the latest commit (Users page; no database migration). Back up the database first, keep the old code in `~/frappe-launchpad.prev`. | done 2026-11-19 (fb56fd2; backup `launchpad-20261119-050145-before-fb56fd2.sql.gz`) |
| 0.2 | Smoke test: login, Users page, Dashboard, Monitoring, a public Azure price refresh. | partly done 2026-11-19: pages load, API healthy, no migration needed. Signed-in check of Users page by an admin still to do. |
| 0.3 | Confirm the SSL certificate renews (`certbot renew --dry-run`; it failed on 2026-11-04 because of a Let's Encrypt-side issue). | done 2026-11-19: dry run succeeded; cert valid until 2027-02-02 |
| 0.4 | Set alert notifications in **Settings**: SMTP for email and a Slack webhook for a test channel. | to do (needs SMTP details + webhook from you) |
| 0.5 | Old test data (client "Launchpad Test (throwaway)"; the stale agent on ec2-15-206-174-172, silent since 2026-11-07) stays as is; testers ignore it. | decided 2026-11-19 |

The host has 1 vCPU and 1.9 GB RAM. It runs Launchpad only, never a Frappe install.

## Stage 1: People (owner: admin)

1. Pick 2–4 testers: at least one **engineer** and a second **admin** (needed to test production approvals).
2. Create their accounts on **Users**; share passwords in person or over chat.
3. Send them the user guide and this plan.

## Stage 2: Test servers (owner: admin, with a throwaway cloud account)

Use Launchpad's own Terraform to create the test servers. That tests Phase 13 at the same time.

1. A throwaway AWS account (or a separate, empty one), with a budget alert (for example $30).
2. State bucket + limited credential per [cloud-accounts.md](cloud-accounts.md); add it under
   **Infrastructure → Cloud accounts** for a test client (for example "LP Field Test").
3. Instance sizes: `t3.medium` (2 vCPU, 4 GB) for app/single servers, `t3.small` for DB in Tier 2.
   About $0.05/hour each; destroy stacks at the end of each day.

Azure and GCP: one Tier 1 stack each, after AWS passes.

## Stage 3: Test rounds (owner: testers)

Run in order. Each round ends with results written into test-plan.md and any fixes committed.

| Round | What | Guide sections | Servers |
|---|---|---|---|
| 1 | Accounts and roles: users, engineer limits, audit log | 1, 14 | none |
| 2 | Terraform: Tier 1 stack plan → apply → no-change plan | 13 | 1 |
| 3 | Tier 1 install from the stack: preflight, plan, approve, install, verify, report; second run is a no-op | 4–7, 9 | same 1 |
| 4 | Tier 1 three times in a row on fresh servers (destroy and re-apply the stack) | 6 | 1 at a time |
| 5 | Broken install fixed and resumed | 8 | 1 fresh |
| 6 | Backups to an S3 test bucket + restore test | 11 | Tier 1 server |
| 7 | Monitoring and alerts on three servers; real email and Slack | 10 | 3 |
| 8 | Tier 2 stack + install (private DB, firewall) | 4–7, 13 | 2 |
| 9 | Tier 3 with two app servers (shared files, sticky sessions) | 4–7 | 4 |
| 10 | Existing setup: scan + agent on a server not built by Launchpad | 12 | 1 (manual Frappe install) |
| 11 | Destroy every stack; check the cloud console is empty | 13 | — |
| 12 | Azure and GCP Tier 1 stacks + install | 13, 4–7 | 1 each |

## Rules for testers

- Throwaway servers only. Never enter a client's real server or credentials.
- Don't mark any test server or project stage **Production** except when testing the admin-only approval.
- Report problems with: guide section, expected vs actual, the run ID, and the downloaded run log. No passwords.
- One problem per report. Fixes go in as small commits, then the round is re-run.

## Exit criteria (Phase 14 done)

Every Phase 14 item in CLAUDE.md is checked, with dates in test-plan.md, and no open problem blocks
a Tier 1 or Tier 2 install. Then the team can start Phase 15 (site migration) or Phase 11.
