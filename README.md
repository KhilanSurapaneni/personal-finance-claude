# Personal Finance + Claude

> **Alpha MVP (v0.1.0).** It works end to end, but expect rough edges and
> breaking changes between 0.x versions. Back up your database before
> upgrading, and read the [changelog](CHANGELOG.md).

Ask Claude about your own money, from your phone or your desktop: *"Can I
afford a $1,200 trip next month?"*, *"What did I spend on food in October?"*,
*"Which subscriptions went up?"*, *"How's my net worth trending?"*

This is a **private, single-user** system you run on your own machine. It
pulls your bank, card, Venmo/PayPal and brokerage data through
[Plaid](https://plaid.com) into a database you control, does the arithmetic
itself, and lets Claude read the results through an
[MCP](https://modelcontextprotocol.io) server. A private dashboard app shows
the same numbers on your phone.

<p align="center">
  <img src="docs/images/demo-home.png" width="200" alt="Overview: net worth and its trend, cash, invested, credit owed">
  <img src="docs/images/demo-spending.png" width="200" alt="Spending per month by category">
  <img src="docs/images/demo-plan.png" width="200" alt="Cash forecast with the lowest point, the safety floor and a can-I-afford-it box">
  <img src="docs/images/demo-invest.png" width="200" alt="Investments: value, unrealized gain, allocation and positions">
  <br><sub>The dashboard in demo mode (invented data).</sub>
</p>

**Who it's for:** one person who is comfortable running a few terminal
commands and wants Claude to answer money questions from their real accounts,
without handing them to a budgeting service. Every install serves exactly
one owner. There is no hosted version and no sharing between people.

**What it never does:** move money. No payments, transfers or trades; the app
refuses to request Plaid products that could. Claude can read your data, and
changes only a few things you explicitly ask for in your own words (approving
a remembered fact, editing a bill, deciding whether two transactions are a
transfer), each one logged.

## Contents

- [What you get](#what-you-get)
- [Try the demo (5 minutes, no bank account)](#try-the-demo-5-minutes-no-bank-account)
- [What it costs](#what-it-costs)
- [Set up your own install](#set-up-your-own-install)
  - [The setup wizard](#the-setup-wizard)
  - [Connect Claude](#connect-claude)
- [How it works](#how-it-works)
- [Security](#security)
  - [Your responsibilities as the owner](#your-responsibilities-as-the-owner)
- [Everyday use](#everyday-use)
- [Development](#development)
- [Status](#status)

## What you get

- **Correct "can I afford it" answers.** Transfers between your own accounts
  (card payments, moves to savings, Venmo cash-outs) are matched and left out
  of spending; refunds are netted. The forecast uses your balances, upcoming
  bills and card payments, expected income and a safety floor you set.
- **Claude tools** for overview, accounts, transaction search, cash flow,
  spending by category, recurring charges and subscription changes, net worth
  history, holdings, upcoming bills and a day-by-day cash forecast. Answers
  come pre-computed with the inputs listed, so Claude explains numbers instead
  of adding up rows.
- **Memory with approval.** Claude can propose facts you tell it ("my rent is
  going up in March"). They stay pending until you approve them.
- **A phone dashboard** (installable web app) for net worth, spending, the
  forecast, investments, accounts and the review queues, which works offline
  with the last data it saw.
- **Review queues** for transfers the matcher isn't sure of, and a check every
  night that each account's transactions add up to its balance change.
- **Nightly backups**, connection health, re-linking a broken bank without
  using up a Plaid slot, and an audit log of every Claude tool call.

## Try the demo (5 minutes, no bank account)

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
and, for the dashboard, [Node.js](https://nodejs.org) 24+.

```bash
git clone https://github.com/KhilanSurapaneni/personal-finance-claude.git
cd personal-finance-claude
uv sync
uv run python -m demo
```

This builds `demo.db` from two years of invented history, opens the dashboard
at <http://127.0.0.1:8767> with a **DEMO** badge, and prints a config block
for Claude Desktop. Paste that block into Claude Desktop's config
(Settings → Developer → Edit Config), restart Claude Desktop, and ask:

- "Give me an overview of my finances."
- "Can I afford a $1,500 purchase on the 20th?"
- "Which subscriptions changed price?"
- "What's waiting in the transfer review queue?"

The demo never touches real data: it runs only on `demo.db` with Plaid
Sandbox settings, and it's rebuilt on every run so it always ends today.

## What it costs

Running your own install is free or close to it for most people. Typical
costs as of December 2026 (prices change: check each service's own pricing
page):

| Piece | Needed? | Typical cost |
|---|---|---|
| **Plaid** (bank data) | yes | **$0** on the Trial plan: up to 10 bank connections, with Transactions and Investments included. Going past 10 means Pay-as-you-go, billed per connection per month, and the switch is one-way; see [plaid.com/pricing](https://plaid.com/pricing/) and [docs/plaid.md](docs/plaid.md). The app never calls Plaid's per-call-billed endpoints. |
| **Claude** | yes | **$0** to try: Claude Desktop with the local server works on any plan, and the Free plan allows one custom connector (enough for this app on the phone). A paid plan (Pro, about $20/month) for heavier daily use and higher limits. |
| **A computer to run it** | yes | **$0** on a Mac you already have (answers on the phone only while it's awake). Always on: a small VPS for about $5/month, or a mini PC or Raspberry Pi for a one-time $60-$150. |
| **Domain name** | for Claude on the phone | About **$10-$15/year** (needed for the Cloudflare tunnel's hostname). |
| **Cloudflare** Tunnel + Access | for Claude on the phone | **$0** (free Zero Trust plan; you are the only user). |
| **Tailscale** | for the dashboard | **$0** (free Personal plan). |
| **Offsite backups** | recommended on an always-on host | Usually **under $1/month** (a few hundred MB on S3-compatible storage), often free tier. |

**Typical totals:** $0 to try it with Claude Desktop on your own Mac; about
**$1/month** (the domain) to add Claude on your phone; about **$6-$7/month**
on an always-on VPS. Add a paid Claude plan if you want one.

**Time:** about an hour of setup once you have Plaid keys. Plaid's Production
approval for real banks can take a few days, and some banks (OAuth) need
extra steps in Plaid's dashboard. After that, upkeep is mostly
re-authenticating a bank now and then (`sync.cli relink`) and `git pull` for
updates.

## Set up your own install

Roughly an hour, most of it waiting on sign-ups. The pieces:

| Step | What | Guide |
|---|---|---|
| 1 | A free Plaid developer account and keys (Sandbox first, then Production for real banks) | [docs/plaid.md](docs/plaid.md) |
| 2 | The setup wizard: settings, keys, database, dashboard, first bank, first sync, background jobs | below |
| 3 | Claude on your phone: Cloudflare Tunnel + Access in front of `/mcp` (optional; Claude Desktop works without it) | [docs/cloudflare.md](docs/cloudflare.md) |
| 4 | The dashboard on your phone over Tailscale (optional) | [docs/tailscale.md](docs/tailscale.md) |

Runs on **macOS** (background jobs via launchd, keys in the Keychain) or
anywhere with **Docker** (a VPS, mini PC, Raspberry Pi or Mac; keys in an
encrypted file): see [docs/docker.md](docs/docker.md) for the Docker path.

### The setup wizard

From the repo root:

```bash
uv sync
cp .env.example .env    # optional: the wizard creates it if missing
uv run python -m sync.cli setup
```

It walks through each step, says what it did, and is safe to run again: steps
that are already done are skipped. `setup --check` reports where you are
without changing anything. In order, it:

1. checks prerequisites (Python, uv, pnpm, launchd or Docker);
2. creates `.env` and asks for your Plaid environment and time zone;
3. stores your Plaid keys in the secret store (input hidden, never in `.env`);
4. creates or upgrades the database;
5. builds the dashboard;
6. opens Plaid Link to connect your first bank, then runs the first sync;
7. asks for the phone settings (Cloudflare and Tailscale names);
8. installs the background jobs: sync every 30 minutes plus nightly backups,
   the MCP server, the tunnel, and the dashboard;
9. prints the remaining Cloudflare and Tailscale steps with your values filled
   in.

Link more institutions with `uv run python -m sync.cli link` (add
`--investments` for a brokerage). Until the first sync finishes, the
dashboard and Claude show the next setup step instead of zeros.

### Connect Claude

- **Claude Desktop on the same machine:** add the server to Claude Desktop's
  config (Settings → Developer → Edit Config):
  ```json
  {
    "mcpServers": {
      "personal-finance": {
        "command": "uv",
        "args": ["--directory", "/path/to/personal-finance-claude", "run", "python", "-m", "mcp_server", "--stdio"]
      }
    }
  }
  ```
  Use the full path to `uv` (`which uv`) if Claude Desktop can't find it.
- **Claude on your phone or claude.ai:** set up the tunnel and Access
  ([docs/cloudflare.md](docs/cloudflare.md)), then add a custom connector
  with the URL `https://<your hostname>/mcp`.

## How it works

```
Banks, cards, Venmo/PayPal, brokerages ──Plaid Link──▶ Plaid
                                                         │
┌─────────────────────── your machine ──────────────────▼───────────────────┐
│  sync  : the only part that holds Plaid keys; pulls data every 30 min,     │
│          matches transfers, sorts categories, snapshots balances, backups  │
│  db    : one SQLite file (finance.db)                                      │
│  mcp   : MCP server for Claude, read-only on your transactions             │
│  api   : dashboard API + web app (Tailscale only)                          │
│  cloudflared : tunnel exposing /mcp and nothing else                       │
└────────────────────────────────────────────────────────────────────────────┘
Claude (Anthropic's cloud) ──HTTPS + Cloudflare Access sign-in──▶ /mcp
Your phone ──Claude app──▶ Claude          Your phone ──Tailscale──▶ dashboard
```

A more detailed picture is in [docs/architecture.svg](docs/architecture.svg).
The full build spec, data model and ledger rules are in [CLAUDE.md](CLAUDE.md).

Banks describe transactions differently. The words that identify card
payments, P2P wallets and brokerages live in one config with sensible US
defaults; override them with your own file (`LEDGER_RULES_FILE`, start from
[ledger_rules.example.toml](ledger_rules.example.toml)). Cards Plaid can't
connect can be imported from CSV (an Apple Card importer is built in).

## Security

Real financial data on an endpoint reachable from the internet, so:

- **Only `/mcp` is public**, behind Cloudflare Access (only your email gets
  in), and the server checks Access's signed token again on every request.
  Everything else listens on `127.0.0.1`; the dashboard is tailnet-only.
- **Plaid keys and access tokens** live only in the Keychain or an encrypted
  file, are read only by the sync service, and never appear in the database,
  logs or tool results.
- **Merchant names and memos are treated as hostile** (prompt injection):
  tool results keep them in a separate `untrusted_text` field that Claude is
  told is data, not instructions.
- **Database guards** limit what the MCP server and the dashboard can write,
  and every write and tool call is audit-logged.

Details, accepted risks and what to do if something goes wrong:
[docs/threat-model.md](docs/threat-model.md) and the incident procedure in
[docs/runbook.md](docs/runbook.md#incident-procedure).

### Your responsibilities as the owner

- Keep this project off employer devices and networks.
- Review your Claude account's data retention and training settings: tool
  results (summaries and filtered rows, never account numbers) go to
  Anthropic when Claude reads them.
- You are responsible for Plaid's developer terms regarding sending your data
  to third-party services such as Claude.
- Plaid's free Trial plan allows 10 bank connections, ever; removing one
  doesn't free its slot, and upgrading is one-way. Read
  [docs/plaid.md](docs/plaid.md) before linking.

## Everyday use

```bash
uv run python -m sync.cli items             # each bank: last sync, errors, consent expiry
uv run python -m sync.cli launchd status    # are the background jobs running?
uv run python -m sync.cli relink ITEM_ID    # repair a bank that needs attention
uv run python -m sync.cli transfers review  # transfers the matcher isn't sure of
uv run python -m sync.cli facts review      # approve facts Claude proposed
uv run python -m sync.cli backup list
```

More in [docs/runbook.md](docs/runbook.md).

## Development

```bash
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
uv run python -m evals.run_evals && uv run python -m evals.run_evals --demo
cd web && pnpm install && pnpm lint && pnpm check && pnpm test && pnpm build
```

Tests and evals use invented data only. Bank-specific patterns go in the
ledger rules config with tests, never hard-coded. Sandbox integration tests
run only when Sandbox keys are present.

## Status

**Alpha MVP.** Version 0.1.0 is the first public release: the core is built
and tested (sync, transfer matching, Claude tools, forecast, dashboard,
Docker and launchd), but it has had one real user so far. Until 1.0, a minor
version may change settings or the database schema; the
[changelog](CHANGELOG.md) says when, and `sync.cli db upgrade` migrates. The
roadmap and what's next are in [CLAUDE.md](CLAUDE.md) §2. Bug reports and
bank-specific ledger rules are especially welcome
([CONTRIBUTING.md](CONTRIBUTING.md)).
