# Security policy

This project handles real financial data and exposes one endpoint (`/mcp`)
to the internet, so security reports are taken seriously.

## Reporting a vulnerability

**Please don't open a public issue.** Report privately through GitHub:
the repository's **Security** tab → **Report a vulnerability**. Include
what's affected, how to reproduce it and what an attacker could do.

Never put your own financial data, Plaid keys, access tokens, Cloudflare
tokens or `.env` contents in a report. Reproduce with the demo
(`uv run python -m demo`) or Plaid Sandbox instead.

You should get an acknowledgement within a week. This is a volunteer-run
project with no bug bounty; fixes are credited in the changelog unless you'd
rather not be named.

## Supported versions

Only the latest release and the `main` branch get security fixes. Each
install is run by its owner, so after a fix: `git pull`, then restart the
jobs you use (e.g. `uv run python -m sync.cli launchd install sync mcp web`,
or `docker compose ... up -d --build`).

## Scope

In scope, for example:

- getting past the `/mcp` sign-in (Cloudflare Access JWT checks, Host
  allow-list, rate limits);
- Plaid keys or access tokens reaching the database, logs, tool results,
  error messages or backups;
- the MCP server or dashboard writing anything outside what their DB guards
  allow (`db/session.py`), or either importing `sync`;
- prompt injection through merchant names or memos that gets past the
  `untrusted_text` isolation and causes a write without the owner asking;
- dashboard actions triggered cross-site, or third-party text rendered as
  HTML;
- anything that lets the app move money (it should be impossible).

Out of scope: weaknesses in Plaid, Cloudflare, Tailscale or Claude
themselves (report those to them), attacks that need the owner's unlocked
host or unlocked phone, and the risks listed as accepted in
[docs/threat-model.md](docs/threat-model.md).

## If you run an install and think it's compromised

Follow the incident procedure in
[docs/runbook.md](docs/runbook.md#incident-procedure): it takes `/mcp` and
the dashboard offline in a minute.
