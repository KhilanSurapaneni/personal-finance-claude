# Dashboard on your phone: Tailscale

The dashboard is a private web app (PWA) for net worth, spending, the cash
forecast and the review queues. It is served only on your
[Tailscale](https://tailscale.com) network ("tailnet"), never on the public
internet:

```
Phone (Tailscale on) ──WireGuard──▶ tailscale serve (HTTPS, tailnet only) ──▶ 127.0.0.1:8766  api + web
```

Tailscale is the sign-in: anyone signed in to your tailnet can open the
dashboard, so keep the tailnet to your own devices (don't share the machine
with other people's tailnets). The dashboard adds its own checks on top: a
hostname allow-list (`DASHBOARD_HOSTS`), a strict content security policy, and
same-origin plus a custom header on its few actions (approve/reject a fact,
decide a transfer). It never moves money and never calls Plaid.

Never use **Tailscale Funnel** or the Cloudflare tunnel for the dashboard:
either would make it public.

You can skip the dashboard entirely; Claude works without it.

## On a Mac (launchd)

1. **Install Tailscale** on the Mac (tailscale.com/download or the Mac App
   Store) and on the phone, signed in to the same account. In the admin
   console (login.tailscale.com → DNS) turn on **MagicDNS** and **HTTPS
   Certificates**.
2. **Find the Mac's tailnet name.** The CLI ships inside the app:
   ```bash
   alias tailscale=/Applications/Tailscale.app/Contents/MacOS/Tailscale
   tailscale status --json --peers=false | grep -m1 DNSName
   ```
   It prints e.g. `"DNSName": "my-mac.tail1234.ts.net.",` (also under
   Machines in the admin console). Put it in `.env` without the trailing dot;
   the dashboard refuses any other hostname:
   ```bash
   DASHBOARD_HOSTS=my-mac.tail1234.ts.net
   ```
   `uv run python -m sync.cli setup` finds this name and offers to save it for
   you.
3. **Build and start the dashboard job** (rebuild after pulling frontend
   changes; the setup wizard does both):
   ```bash
   brew install pnpm                          # once
   (cd web && pnpm install && pnpm build)
   uv run python -m sync.cli launchd install web
   curl -s http://127.0.0.1:8766/api/health   # {"status":"ok",...}
   ```
4. **Publish it to your tailnet only** (Tailscale remembers this across
   restarts):
   ```bash
   tailscale serve --bg http://127.0.0.1:8766
   tailscale serve status                     # https://my-mac.tail1234.ts.net -> 127.0.0.1:8766
   ```
5. **On the phone**, with Tailscale connected, open
   `https://my-mac.tail1234.ts.net`, then add it to the home screen (iPhone:
   Safari → Share → **Add to Home Screen**; Android: Chrome menu → **Install
   app**).

## With Docker

The Compose file has a `tailscale` container that the `api` container shares,
so nothing is published on the host. Steps are in
[docs/docker.md §6](docker.md#6-dashboard-over-tailscale-optional): create an
auth key, set `TS_AUTHKEY`, `TS_HOSTNAME` and `DASHBOARD_HOSTS`, then start
with `--profile dashboard`. `deploy/tailscale/serve.json` keeps Funnel off.

## Everyday

- When the host is asleep or Tailscale is off, the app opens with the last data
  it saw, under a red **Offline** banner with the time of that data. Actions
  are disabled offline. Pull down (or tap ↻) to refresh; it also refreshes when
  you come back to it after a minute.
- Settings (gear) → **Clear cached data** removes the saved copies from the
  phone. A lost phone exposes only what was saved there, behind its lock
  screen: remove it from the tailnet (admin console → Machines).
- The eye button in the header (**Hide amounts**) blurs every dollar figure.
- Until a bank has synced, the data screens show the setup steps with the
  command for the next one instead of zeros.
- After changing the frontend: `(cd web && pnpm build)`; the phone picks up the
  new version the next time it opens online. After changing Python or `.env`:
  `uv run python -m sync.cli launchd install web`.
- While working on the frontend, `pnpm dev` in `web/` serves it with live
  reload and forwards `/api` to the API on 8766.

## Turning it off

- Stop publishing: `tailscale serve reset`.
- Stop the job: `uv run python -m sync.cli launchd uninstall web`
  (Docker: `docker compose ... stop api tailscale`).
- Lost phone: remove it under Machines in the Tailscale admin console.
