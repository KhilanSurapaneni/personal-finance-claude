# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives
in `pyproject.toml` and `web/package.json` (a test keeps them and this file in
step).

Before 1.0, a minor version (0.x.0) may change the database schema or
settings: read its notes, then run `uv run python -m sync.cli db upgrade`.

## [Unreleased]

### Fixed
- The background sync could freeze for good if the network dropped in the
  middle of a Plaid request (for example when the laptop went to sleep). That
  also stopped the ledger-rules and backup jobs, which wait for the sync. Every
  Plaid request now times out (10 s to connect, 120 s to read); the bank shows
  a `TIMEOUT` or `CONNECTION` error, stays `ok`, and is retried on the next run.

## [0.1.0] - 2026-12-06

First public release: an **alpha MVP**. It works end to end and is used
daily on one real install, but expect rough edges, breaking changes to
settings and the database schema between 0.x versions, and setup steps that
assume some comfort with the terminal. Back up `finance.db` before upgrading.

### Sync and ledger
- Plaid sync (`/transactions/sync` with a cursor per bank, cached balances,
  daily balance snapshots) every 30 minutes and on demand. Read-only Plaid
  products only; nothing can move money.
- Local Link page for connecting banks, and repair in Link update mode
  (`sync.cli relink`) so a broken connection never uses a new Plaid slot.
- Transfer matching between your own accounts (card payments, P2P
  cash-in/out and funding, brokerage contributions, internal transfers),
  with near-miss protection and a review queue whose decisions survive
  re-matching.
- Big-bucket categories with owner rules; Plaid categories for spending.
- Investments: holdings, trades and securities.
- Obligations (card payments, rent, bills, income) from recurring detection
  and owner edits, and a day-by-day cash forecast with a safety floor.
- Subscription watch: new recurring charges, price changes, ones that stopped.
- Nightly reconciliation of transactions against balance changes.
- Apple Card CSV importer for cards Plaid can't connect.
- Bank-specific wording in one ledger rules config with US defaults,
  overridable per install (`LEDGER_RULES_FILE`).

### Claude (MCP)
- One server, two transports: stdio for Claude Desktop and Streamable HTTP
  at `/mcp` for claude.ai and the phone app.
- Tools for overview, accounts, transaction search, cash flow, spending by
  category, recurring charges, net worth history, holdings, upcoming
  obligations and the cash forecast, all pre-computed in shared queries.
- Profile memory: Claude proposes facts, which stay pending until approved;
  Claude can approve, reword, edit obligations or decide transfers only when
  the owner asks, marked `approved_by: claude` and audit-logged.
- Third-party text isolated in `untrusted_text`; every call audit-logged.
- On a fresh install, data tools return the next setup step instead of
  zeros.

### Dashboard
- Installable PWA over Tailscale: Home, Spending, Plan (forecast, upcoming
  bills, transfer review), Invest, Accounts, Profile.
- Offline view of the last data with a clear banner; hide-amounts toggle;
  light and dark themes.
- Owner actions: approve or reject facts and decide transfers (same-origin,
  custom header, narrow DB writer, audit-logged).
- First-run setup guide on every data screen.

### Security
- `/mcp` behind Cloudflare Tunnel and Access, with the server verifying
  Access's signed JWT on every request, plus rate limits, a request size
  limit and a Host allow-list.
- Plaid keys and tokens only in the secret store (macOS Keychain, or a
  sops + age encrypted file), read only by `sync`; `secrets export/import`
  to move hosts.
- Database guards for the MCP server and the dashboard; boundary tests;
  detect-secrets and gitleaks in pre-commit and CI; a personal-data scanner
  for maintainers.

### Running it
- `sync.cli setup`: a re-runnable first-run wizard (`--check` changes
  nothing).
- macOS launchd jobs; Docker Compose with multi-arch images (amd64 + arm64),
  non-root and read-only.
- Nightly local backups with a restore check (30 daily + 12 monthly).
- Demo mode on invented data: `uv run python -m demo`.
- Docs: README, Plaid, Cloudflare, Tailscale, Docker, runbook and threat
  model.

[Unreleased]: ../../compare/v0.1.0...HEAD
[0.1.0]: ../../releases/tag/v0.1.0
