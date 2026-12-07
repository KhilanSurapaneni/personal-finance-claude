# Runbook

Day-to-day operation and the incident procedure (CLAUDE.md §7.5). All commands
run from the repo root. Text after `#` on a command line is a note, not part of
the command: don't paste it (zsh passes it to the command as extra arguments).

## What runs where

| Job | What it does | Log |
|---|---|---|
| `sync` | Pulls from Plaid every 30 minutes (catches up after sleep); backs up the database every night at 03:00 | `~/Library/Logs/personal-finance/sync.log` |
| `mcp` | Finance tools at `127.0.0.1:8765/mcp`, checks every sign-in | `~/Library/Logs/personal-finance/mcp.log` |
| `tunnel` | `cloudflared`: the only way in from outside, `/mcp` only | `~/Library/Logs/personal-finance/tunnel.log` |
| `web` | The dashboard at `127.0.0.1:8766`, published to your tailnet by `tailscale serve` | `~/Library/Logs/personal-finance/web.log` |

All four are macOS LaunchAgents: they start at login, restart if they exit,
and pause while the Mac sleeps. Claude Desktop doesn't use them (it starts
its own stdio server).

**Dashboard.** An API plus an installable web app (PWA) on
`127.0.0.1:8766`. It reads with the read-only connection; its only actions
(approve/reject a fact, decide a transfer) go through a separate narrow
writer, must come from the dashboard's own page, and are in `sync.cli audit`
as `dashboard:…`. Only devices signed in to your Tailscale network can reach
it (`tailscale serve`); it is never on the Cloudflare tunnel and never on
Tailscale Funnel. Setup is in [docs/tailscale.md](tailscale.md).

## Everyday

```bash
uv run python -m sync.cli launchd status          # is each job running? last log lines
uv run python -m sync.cli launchd status mcp --lines 50
uv run python -m sync.cli items                   # last sync and errors per bank
uv run python -m sync.cli audit                   # recent Claude tool calls
uv run python -m sync.cli audit --errors
uv run python -m sync.cli reconcile               # do transactions explain each balance?
```

- **Reconciliation** runs after every sync. For each account it compares the
  balance change between two daily snapshots (the newest one at least 2 days
  old, since banks update balances before transactions arrive) with the posted
  transactions in between. A gap over $1 opens an alert, Claude mentions it,
  and it closes by itself once the missing transaction shows up. A gap that
  lasts usually means Plaid dropped or duplicated a transaction: compare the
  dates shown by `reconcile` with the bank's own statement. Ledger invariant
  failures (broken transfer pairs) are reported the same way.

- **Transfers the matcher isn't sure of.** `transfers review` lists one-sided
  transfers, best-guess links and look-alike pairs (same amount out of one
  account and into another within 3 days, with nothing saying it's a
  transfer). Your decisions are stored rows the rules read after every sync,
  so they stick:
  ```bash
  uv run python -m sync.cli transfers review
  uv run python -m sync.cli transfers confirm 12          # keep link 12 as is
  uv run python -m sync.cli transfers not-transfer 345 346  # count as spend/income
  uv run python -m sync.cli transfers pair 345 346        # money out, then money in
  uv run python -m sync.cli transfers undo 345            # let the rules decide again
  ```
  The dashboard has the same queue under Plan → Review (the Plan tab shows how
  many are waiting). The CLI re-runs the rules at once. Decisions made from
  Claude or the dashboard leave the list right away and apply when the `sync` daemon's one-minute rules job runs (no
  Plaid call). Claude (`transfer_review_queue`, `decide_transfer`) decides
  only when you tell it to, its decisions show as `claude` in the audit log,
  and it can't change the ones you made here.

- **What's coming up (obligations).** After every sync the app looks for
  repeating bills and rent paid from bank accounts, regular income
  (paychecks, monthly transfers in) and each card's usual payment day; Claude
  sees them through `upcoming_obligations`. Amounts are cautious estimates:
  bills at the highest recent amount, income at the lowest, a card at the full
  balance owed now.
  ```bash
  uv run python -m sync.cli obligations upcoming          # next 45 days, with totals
  uv run python -m sync.cli obligations list [--all]      # ids, amounts, schedules
  uv run python -m sync.cli obligations card-due 3 15     # card 3 is paid on the 15th
  uv run python -m sync.cli obligations set 4 --amount 1200 --label "Rent"
  uv run python -m sync.cli obligations off 2             # wrong, or it ended
  uv run python -m sync.cli obligations add tuition "Spring tuition" 4200 --on 2027-01-10
  uv run python -m sync.cli obligations add income "Bonus" 3000 --on 2027-03-15
  ```
  Your changes stick: detection never overwrites an amount, day or "off" you
  set (`set ID --auto` hands it back). A card with no payments yet (new card)
  shows as "payment date unknown" until you run `card-due`.

  You can also just tell Claude ("rent is $1,850 now", "my new card is due on
  the 12th", "Spotify ended", "I start a job paying $4,000 every two weeks
  from Jan 9"). It makes the same changes (`set_obligation`,
  `set_card_due_day`, `pause_obligation`, `add_obligation`), only when you ask
  in your own message, and each one is in `sync.cli audit` with your words.
  The dashboard's Plan tab shows the result (Upcoming).

- **Can I afford it?** `forecast_cash` (Claude) and the same numbers locally:
  ```bash
  uv run python -m sync.cli forecast                         # next 60 days
  uv run python -m sync.cli forecast --buy 1200 --on 2027-03-15
  ```
  Cash in bank-type accounts (checking, savings, Venmo, PayPal), minus
  everyday spending (90-day daily average, cards included, without bills
  already listed), plus/minus the obligations above, approved planned
  expenses, and the purchase. "Yes" means the lowest point stays at or above
  your safety floor (`facts add preferences safety_floor "Keep at least $2,000."`).
  Cautious on purpose: late income isn't counted, a card with no known due
  date counts as due today.

- **Investments.** Link a brokerage once with the Investments
  product (in the Trial plan; uses one Item slot), then sync as usual:
  ```bash
  uv run python -m sync.cli link --investments     # Investments + Transactions where supported
  uv run python -m sync.cli sync
  uv run python -m sync.cli holdings               # what get_holdings shows Claude
  ```
  Each sync stores the day's positions and the last 30 days of investment
  activity (the full 2 years the first time). Right after linking Plaid may
  say it's still loading investments; the next sync fills them in. Transactions
  are only fetched for Items linked with that product, so syncing never adds a
  product to an Item.

- **What Claude remembers about you.** Claude *proposes* facts
  (`remember_fact`); nothing is used until it's approved. Three ways to approve:
  - **In chat:** Claude shows you the wording and asks. Say "yes, save that"
    (or "save it as …" to change the wording) and it calls `approve_fact`; "change
    my rent fact to $1,900" calls `reword_fact`. Claude only does this when you
    ask in your own message, quotes your words in the audit log, and marks each
    one **approved by Claude** (in `facts list`, the dashboard's Profile screen,
    and the forecast's inputs).
  - **In the dashboard:** Profile shows Approve and Reject on each proposal and
    Reject on approved facts (approved there = approved by you). The buttons
    are off while you're offline; nothing is ever queued for later.
  - **On the Mac:**
  ```bash
  uv run python -m sync.cli facts review        # approve / reword / reject proposals
  uv run python -m sync.cli facts list [--all]  # what Claude uses now (APPROVED BY CLAUDE marked)
  uv run python -m sync.cli facts add preferences safety_floor "Keep at least $2,000 in checking."
  uv run python -m sync.cli facts add planned_expenses japan_trip "Japan trip, about $1,200" --on 2027-03-15
  uv run python -m sync.cli facts reject 12     # stop using one (undoes a Claude approval too)
  uv run python -m sync.cli facts renew 7       # keep one 180 more days
  uv run python -m sync.cli audit --limit 50    # approve_fact / reword_fact calls with your words
  ```
  A newer approved fact with the same topic and subject replaces the old one
  (history kept). Planned expenses stop counting 7 days after their date; other
  facts after 180 days unless renewed (rewording never extends that). Claude's
  connection to the database can only add proposals, approve them as Claude,
  replace the older version and reject facts, nothing else. Now and then, look
  over the facts marked approved by Claude: memos and merchant names are
  written by other people and could try to talk Claude into saving something.

- **Install / reinstall** (after changing `.env` or pulling new code):
  `uv run python -m sync.cli launchd install` (or name jobs: `install mcp`).
- **Stop everything:** `uv run python -m sync.cli launchd uninstall`.
- **Backups.** The `sync` job copies the database every night at 03:00 (or
  as soon as it starts, if the last copy is over a day old) into `backups/`
  next to `finance.db`, checks that the copy opens and has every row, and
  keeps the 30 newest days plus the last copy of each of the 12 newest
  months. They stay on this Mac (offsite copies come with the always-on host).
  ```bash
  uv run python -m sync.cli backup          # make one now
  uv run python -m sync.cli backup list     # what's kept
  ```
  **Restore** a backup (this replaces everything since that night):
  ```bash
  uv run python -m sync.cli launchd uninstall mcp web sync   # stop everything using the DB
  mv finance.db finance-broken.db; rm -f finance.db-wal finance.db-shm
  cp backups/finance-YYYY-MM-DD.db finance.db && chmod 600 finance.db
  uv run python -m sync.cli db upgrade
  uv run python -m sync.cli launchd install mcp web sync     # the next sync fills in since then
  ```
- **Start the data over** (keeps every bank connection):
  ```bash
  uv run python -m sync.cli reset-data                 # dry run: rows it would delete
  uv run python -m sync.cli launchd uninstall sync     # it refuses while the sync job runs
  uv run python -m sync.cli reset-data --yes-really    # asks you to type "reset data"
  uv run python -m sync.cli sync                       # downloads everything again
  uv run python -m sync.cli launchd install sync
  ```
  Deletes transactions, balances, investments, sync history, alerts,
  obligations, profile facts and category rules, and clears each bank's sync
  cursor so the next sync re-downloads everything Plaid has (about 2 years).
  Banks, accounts, stored access tokens and the audit log stay; nothing changes at
  Plaid and no Trial slot is used. Gone for good: daily balance history (the
  net worth chart restarts) and CSV imports (re-import Apple Card). A copy is
  saved to `backups/finance-before-reset-<time>.db` first; to undo, stop the
  jobs and copy it over `finance.db`.
- **Apple Card** (Plaid can't reach it): export transactions from Wallet as CSV,
  then `uv run python -m sync.cli import-apple-card <file.csv> [--balance 123.45]`
  (`--dry-run` first if you like). Re-importing overlapping files is safe. It uses
  no Plaid slot and isn't part of the scheduled sync, so newer activity is missing
  until the next import (Claude is told how far the data goes).
- **A bank needs you to sign in again** (`needs_attention` in `items`, which
  also prints the fix; Claude mentions it too):
  `uv run python -m sync.cli relink <id>`. It opens Plaid Link in update mode
  for that same connection: no new plan slot, all history kept, and it syncs
  the bank right after. Add `--accounts` to add or remove accounts at that bank.
  Never fix a broken bank with `sync.cli link` (that creates a new Item and uses
  a slot).
- **Consent expiring** (`items` shows `bank consent expires …` within 30 days;
  Claude warns within 14): run the same `relink <id>` before the date.
- **"Last sync attempt failed (INSTITUTION_DOWN)"** or similar: temporary on the
  bank's or Plaid's side. Nothing to do; the next scheduled sync (within 30 minutes) retries.
- **"No longer exists at Plaid"** (`ITEM_NOT_FOUND`): the connection was removed
  at Plaid or the bank and can't be repaired. Linking it again uses a new slot.
- **Phone says the connector isn't working:** host asleep? `launchd status`
  — are `mcp` and `tunnel` running? See the troubleshooting table in
  `docs/cloudflare.md`.

## Dashboard on your phone (Tailscale)

Setup, everyday use and how to stop publishing it: [docs/tailscale.md](tailscale.md).

## Incident procedure

Use this if anything suggests someone else could be reading your data: a call
in `sync.cli audit` you didn't make, a lost or compromised phone, a
compromised Claude or email account, a leaked `.env` or `~/.cloudflared`
file, or an unexpected sign-in email from Cloudflare Access.

Work top to bottom. Steps 1–3 take a minute and fully cut off outside access;
nothing about your bank connections changes until step 5.

1. **Take `/mcp` and the dashboard offline.**
   ```bash
   uv run python -m sync.cli launchd uninstall tunnel mcp web
   /Applications/Tailscale.app/Contents/MacOS/Tailscale serve reset
   ```
   Nothing from outside or on the tailnet can reach the host now. Claude
   Desktop still works. If the phone is lost, also remove it from the tailnet
   (Tailscale admin console → Machines).
2. **Sign Claude out at Cloudflare.** Zero Trust → Access → Applications →
   your `/mcp` application: revoke existing sessions/tokens (or temporarily delete the
   application's policy). In Claude: Settings → Connectors → remove
   this app's connector.
3. **Secure the accounts that can sign in.** Change the password of the email
   account Access sends sign-in codes to and check its 2-step verification; review
   Claude account sessions and sign out other devices.
4. **Look at what happened.**
   ```bash
   uv run python -m sync.cli audit --limit 200
   ```
   Every tool call shows the time, caller (`http:<email>` or `stdio`) and the
   arguments. Results are never stored, so this tells you *what was asked*,
   not a copy of the answers.
5. **If Plaid credentials may be exposed** (the host or its secret store, not just
   the phone): rotate the Plaid secret in the Plaid dashboard, then store the
   new one with `uv run python -m sync.cli secrets set-plaid`.
6. **Last resort — disconnect every bank from Plaid.** Only if access tokens
   may be compromised. This is permanent: each bank must be linked again from
   scratch, and on the Trial plan revoked Items still count against the
   10-Item cap. Synced history stays in the database.
   ```bash
   uv run python -m sync.cli revoke-all               # dry run: lists what it would do
   uv run python -m sync.cli revoke-all --yes-really  # asks you to type "revoke all"
   ```
7. **Coming back online** once the cause is fixed: re-add the Access policy,
   reinstall the jobs (`launchd install`), add the connector again in Claude
   and sign in.

## Where secrets live, and moving them

Plaid keys and access tokens are only ever read by `sync`. Where they are kept
is the `SECRETS_BACKEND` setting:

- `keyring` (default): the OS secret store, i.e. the macOS Keychain.
- `file`: `SECRETS_FILE`, a JSON file. Use it on Linux, in Docker and on a
  server. Encrypt it with [sops](https://github.com/getsops/sops) + age (set
  `SECRETS_AGE_RECIPIENTS` to your age public key, and keep the private key in
  `~/.config/sops/age/keys.txt` or `SOPS_AGE_KEY_FILE`). A plain file is
  allowed only if it is `chmod 600` (e.g. a Docker secret mounted read-only);
  `sync` refuses one that other users can read.

`uv run python -m sync.cli secrets status` shows which one is in use.

**Moving to a new host or backend** (same Items, nothing relinked, no plan slot
used). On the old machine, from the repo root:

```bash
age-keygen -o ~/.config/sops/age/keys.txt        # once, on the NEW host; copy its public key
uv run python -m sync.cli secrets export --to secrets.enc.json --age age1...
```

Copy `secrets.enc.json` and the database to the new host over SSH, then there:

```bash
# Either use the file directly...
echo 'SECRETS_BACKEND=file' >> .env
echo 'SECRETS_FILE=secrets.enc.json' >> .env
echo 'SECRETS_AGE_RECIPIENTS=age1...' >> .env
# ...or load it into that machine's own store (then delete the file):
uv run python -m sync.cli secrets import --from secrets.enc.json
uv run python -m sync.cli secrets status
```

Export only copies the tokens of Items in the current database. Without
`--age` the export is plain JSON (`chmod 600`): keep it on an encrypted disk
and delete it after importing. Import keeps values already in the store
unless you pass `--replace`. Neither command ever prints a value.

## Rebuilding on a new machine

On another host (VPS, mini PC, Pi), use the Docker path: `docs/docker.md`.
See `docs/cloudflare.md` for the tunnel and Access setup, `docs/tailscale.md`
for the dashboard, and "Where secrets live, and moving them" above for the
Plaid keys and tokens. The tunnel name and hostname stay the same, so the
Claude connector doesn't change.
