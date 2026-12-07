# Plaid: keys, plans and linking banks

[Plaid](https://plaid.com) is how the app reads your bank, card, Venmo/PayPal
and brokerage data. You sign up for your own free Plaid developer account; the
app talks to Plaid with your keys only, from your own machine. Nobody else's
account or server is involved.

Only the `sync` process ever sees your Plaid keys or the per-bank access
tokens. They live in your secret store (macOS Keychain, or an encrypted
file), never in `.env`, the database, logs or anything Claude sees.

## What the app asks Plaid for

| Product | Used for | When |
|---|---|---|
| Transactions | transactions and cached balances (`/transactions/sync`, `/accounts/get`) | every bank |
| Investments | holdings, trades, securities | `sync.cli link --investments` |

The app refuses to request anything that moves money (Transfer, Payment
Initiation and similar) or reveals full account and routing numbers (Auth,
Identity): see `ALLOWED_PRODUCTS` in `sync/plaid_client.py`. It never calls
`/accounts/balance/get` (real-time balances, billed per call); balances come
from the free cached ones, refreshed at every sync. Liabilities is allowed
but not used: card due dates are inferred from past payments instead.

## 1. Get keys

1. Create an account at dashboard.plaid.com. It starts with **Sandbox**
   (fake banks, free, unlimited) and the free **Trial** plan for real data.
2. Developers → **Keys**: copy your `client_id` and the **Sandbox** secret.
   The Production secret appears once Production access is approved.
3. For real banks, request **Production** access in the dashboard and fill in
   what it asks for (company/use-case profile, a security questionnaire).
   Banks that sign you in on their own site (OAuth, which includes most large
   US banks) have extra requirements listed in the dashboard,
   and approval can take a few days. Describe the use honestly: a personal
   tool for your own accounts.

Store the keys (input is hidden; never paste them into a chat or a file in
the repo):

```bash
uv run python -m sync.cli secrets set-plaid --env sandbox
uv run python -m sync.cli secrets set-plaid --env production   # once approved
uv run python -m sync.cli secrets verify
```

`uv run python -m sync.cli setup` asks for them too.

## 2. Try it in Sandbox first

```bash
PLAID_ENV=sandbox uv run python -m sync.cli link-sandbox   # a test bank, no browser
PLAID_ENV=sandbox uv run python -m sync.cli sync
```

Sandbox data goes to `sandbox.db`; real data goes to `finance.db`. The app
never lets the two share a file. To try the Link page itself in Sandbox,
use `sync.cli link` and sign in with Plaid's test user `user_good` /
`pass_good`.

## 3. Link your real banks

Set `PLAID_ENV=production` in `.env`, then for each institution:

```bash
uv run python -m sync.cli link                 # banks, cards, Venmo, PayPal
uv run python -m sync.cli link --investments   # a brokerage
uv run python -m sync.cli sync
```

`link` opens a page at `http://127.0.0.1:8611/` that loads Plaid Link. Each
run links one institution after showing how many plan slots are used. On
Docker, see [docs/docker.md §5](docker.md#5-link-a-bank-from-docker).

`uv run python -m sync.cli items` shows each connection's status, last sync
and consent expiry.

## The Trial plan and its 10-Item cap

- An **Item** is one login at one institution (it can hold several accounts).
- The Trial plan allows **10 Production Items, ever**. Removing an Item at
  Plaid does **not** free its slot. The app tracks this (`PLAID_ITEM_CAP`,
  default 10) and refuses to link past it.
- **Never link the same bank twice.** The app refuses duplicates it can
  detect. When a connection breaks, repair it instead (next section).
- Upgrading to **Pay-as-you-go** removes the cap but is **one-way** and
  billed per Item per month (and per call for some endpoints). The app never
  upgrades for you. If you upgrade, set `PLAID_ITEM_CAP=0`.

## When a connection breaks

Banks expire logins, ask you to re-consent, or change issuers. The dashboard's
Accounts screen, `sync.cli items` and Claude all say when an institution
**needs attention**, and show the command:

```bash
uv run python -m sync.cli relink ITEM_ID
```

This opens Link in **update mode**: you sign in again and the same Item keeps
working, with no new slot used. Never fix a broken connection by linking the
bank again as new.

"No longer exists at Plaid" (`ITEM_NOT_FOUND`) means the connection was
removed at Plaid or the bank and can't be repaired; linking again uses a new
slot.

Cards Plaid can't connect: the Apple Card CSV importer
(`sync.cli import-apple-card`) is the built-in fallback.

## Your data, Plaid's terms and Claude

When Claude answers a question, the tool results (summaries and filtered rows,
never account numbers or tokens) go to Anthropic. **You** are responsible for
checking that this fits Plaid's developer terms and policies for your account,
and for your Claude account's data settings (retention, training). This
project only gives you the tools; read the terms yourself.

## If something leaks

Rotate the Plaid secret in the dashboard and store the new one with
`secrets set-plaid`. If access tokens may be exposed, `sync.cli revoke-all`
disconnects every bank (permanent; the slots stay used). Full steps:
[docs/runbook.md, Incident procedure](runbook.md#incident-procedure).
