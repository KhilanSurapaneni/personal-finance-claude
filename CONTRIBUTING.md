# Contributing

Thanks for helping. This project is a **single-user** personal finance system
that each person runs privately on their own machine (see the
[README](README.md)). Contributions that keep it correct, safe and easy to
self-host are very welcome. [CLAUDE.md](CLAUDE.md) is the build spec: read
the parts you touch, especially §6 (ledger logic) and §7 (security rules).

- **Security problems:** don't open a public issue; see [SECURITY.md](SECURITY.md).
- **Bugs and ideas:** open an issue with the templates. For bigger changes
  (a new tool, a schema change, anything touching security), open an issue
  first so we can agree on the design.

## Dev setup

You need [uv](https://docs.astral.sh/uv/) and, for the dashboard,
Node.js 24+ with pnpm (`corepack enable`, or `npx pnpm@<version>` with the
version in `web/package.json`).

```bash
uv sync
uv run pre-commit install
brew install gitleaks        # or your OS's package; the hook warns if missing
(cd web && pnpm install)
uv run python -m demo        # the app on invented data, at 127.0.0.1:8767
```

You never need real bank data or Plaid keys to work on this project: the demo
and the test fixtures cover the app end to end. Plaid Sandbox keys (free) are
needed only for the integration tests.

## Checks

Run these before opening a pull request; CI runs the same ones.

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
uv run python -m evals.run_evals          # golden questions on the eval fixture
uv run python -m evals.run_evals --demo   # golden questions on the demo data
cd web && pnpm lint && pnpm check && pnpm test && pnpm build
```

Integration tests against Plaid Sandbox are skipped unless keys are present:

```bash
PLAID_SANDBOX_CLIENT_ID=... PLAID_SANDBOX_SECRET=... uv run pytest -m integration
```

In CI they run only when the repository has the `PLAID_SANDBOX_CLIENT_ID` and
`PLAID_SANDBOX_SECRET` secrets; on forks they're skipped and CI stays green.

## Rules that matter here

- **Invented data only.** Tests, fixtures, evals, docs and screenshots use
  made-up names, merchants and amounts, never your own. The pre-commit hooks
  run detect-secrets and gitleaks; never commit `.env`, `*.db`, backups or
  secrets files.
- **Money is integer cents** with Plaid's sign (positive = money out). Never
  floats.
- **Boundaries.** Only `sync` talks to Plaid and reads secrets. `mcp_server`
  and `api` must not import `sync`; `api` must not import `mcp_server`
  (`tests/unit/test_boundaries.py` enforces it). New writes from `mcp_server`
  or `api` must go through their DB guards, with tests that other writes fail.
- **Arithmetic lives in `db/queries/`**, shared by the Claude tools and the
  dashboard. If you add a number to one, add it to the other from the same
  function, and add a golden eval.
- **Third-party text** (merchant names, memos, counterparties) goes in
  `untrusted_text` in tool results and is shown as plain text in the
  dashboard (never `{@html}`).
- **Never** add a Plaid product that moves money, a raw SQL tool on the HTTP
  transport, a call to `/accounts/balance/get`, or a new public endpoint.
- Type hints everywhere, docstrings on public functions, no bare `except`.
  Clock reads go through `common.config` (`now_local`), never the system zone.

## Adding a ledger rule for your bank

Banks describe card payments, wallet transfers and brokerage contributions in
their own words. The transfer rules (CLAUDE.md §6.1) are generic; the words
live in [`common/ledger_rules.py`](common/ledger_rules.py).

- **Only for your install:** copy `ledger_rules.example.toml`, edit it, set
  `LEDGER_RULES_FILE` in `.env`, and run `sync.cli sync`. No code change.
- **For everyone** (a common US issuer, wallet or brokerage that's missing):
  1. Add the pattern to the right list in `LedgerRules` (`card_issuers`,
     `card_payment_phrases`, `p2p_wallets`, `p2p_bank_transfers`,
     `p2p_cashouts` or `brokerages`) **and** the same entry to
     `ledger_rules.example.toml`; a test checks the two match.
  2. Add tests in `tests/unit/test_transfers.py` (or `test_ledger_rules.py`)
     with realistic, invented description strings: one that must match, and
     near-misses that must **not** (a merchant refund on the card, a purchase
     at a store whose name contains the word, the same amount without a
     transfer signal).
  3. Run the golden evals; they must still pass unchanged.

Never hard-code a bank's name in the rules themselves, and never match on
amount alone without a date window and a transfer signal.

## Pull requests

- Small, focused commits with clear messages; one topic per pull request.
- Say what you changed, why, and how you tested it (including manual checks
  in the dashboard or with Claude, if any).
- Update the docs and `CHANGELOG.md` (under **Unreleased**) when behavior or
  setup changes.
- Changes to ledger logic need unit tests for each case and must keep the
  golden evals green.

By contributing you agree that your contributions are licensed under the
[MIT License](LICENSE).
