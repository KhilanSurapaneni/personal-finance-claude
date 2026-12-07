# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- **Primary: the owner of one install.** One person checking their own finances,
  mostly on their phone (installed as a home-screen web app), sometimes on a
  laptop. They open it to see, in a few seconds: net worth, investments, and
  their recent individual transactions (money in and money out) in
  chronological order. Deeper digging (by month, by category, recurring
  charges, search) is occasional.
- **Self-hosters (open source).** The repository is public on GitHub so
  other people can customize it and run their own private copy on their own
  machine. Each copy stays single-user; nobody shares
  an instance. Setup, empty states and first-run screens matter for them.
- **Secondary: demo viewers.** Demo mode runs on invented data (with a
  visible `DEMO` badge) to show the project without a bank account.

## Product Purpose

A private view of one person's own money: bank, card, P2P (Venmo,
PayPal) and brokerage data synced through Plaid into a database the person
controls. The same data answers questions in Claude (through an MCP server);
the dashboard is the at-a-glance view of it. Success: the person trusts the
numbers enough to stop opening each bank's app.

## Positioning

The person owns the data and the instance: it runs on their own machine and is
reachable only on their private network (Tailscale), never on the public
internet. Every number on screen comes from the same shared queries Claude's
tools use, so the dashboard and Claude can never disagree. Ledger correctness
(transfers between your own accounts never counted as spending or income) is
the product.

## Operating Context

- Opened from a phone's home screen over the person's tailnet; the host (a
  laptop today, a small always-on server later) is often asleep, so the app
  must open with the last saved data and a clear "Offline: data as of …"
  banner.
- Data refreshes in the background every 30 minutes; every screen shows when
  the data is from (`as_of`) and any data-quality notes (a bank needing a
  relink, a CSV-imported card, drift between transactions and balances).
- Anything that changes data (approving facts, relinking a bank, syncing)
  happens in the CLI on the host or by asking Claude; the dashboard shows the
  exact command to run.
- Used in public places: a **hide amounts** control blurs every dollar figure
  (percentages and chart shapes stay).

## Capabilities and Constraints

- Mostly read-only. The only actions are the owner's decisions: approve or
  reject a fact Claude proposed, and decide a transfer the matcher isn't sure
  of. They go through a narrow writer, are audit-logged, are disabled offline
  and never queued. No editing of balances, transactions or bills here (bills
  are corrected by asking Claude or with the CLI).
- Screens today: Overview (with subscription-watch notes), Spending (Plaid
  categories by month, drill-down, search, recurring charges and what changed),
  Plan (cash forecast with "can I afford it", upcoming bills and income, transfer
  review), Investments, Accounts + sync health + backups, Profile (facts Claude
  remembers, approve/reject), Settings.
- Money arrives as integer cents with Plaid's sign (positive = money out); the
  UI formats it and shows direction as in/out.
- Text from third parties (merchant names, memos, payees, security names) is
  untrusted: shown as plain text only, never rendered as HTML, and truncated.
- Strict Content Security Policy (`default-src 'self'`): no CDNs, no external
  fonts, no inline scripts beyond the hashed boot script. Charts and assets are
  bundled.
- Installable PWA with an offline cache; "Clear cached data" in Settings.
- Stack is fixed: SvelteKit + TypeScript (`adapter-static`, pnpm), served by a
  small FastAPI app from the same origin.
- Undecided: what self-hosters need on first run (no data yet, no banks
  linked) and how a fresh install explains setup.

## Brand Commitments

- Name in the UI: "Finance".
- Light and dark themes follow the system setting.
- The visual direction is open: a previous "clean, modern banking-app style"
  is not binding.

## Evidence on Hand

- Real data exists only on the owner's machine and must never appear in
  committed files, screenshots or design artifacts. Use demo mode or hide
  amounts for anything shared.
- No testimonials, users, metrics or press exist; don't invent any.

## Product Principles

1. The numbers must be right and must match Claude's. Never show a figure the
   shared queries didn't produce.
2. Always say how fresh the data is; never show saved data as if it were live.
3. Glance first: net worth, investments and recent transactions are reachable
   in seconds on a phone.
4. Private by default: amounts can be hidden instantly, nothing leaves the
   person's devices, and third-party text is never trusted.
5. Easy for someone else to run: a fresh install should explain itself.
