# Running with Docker

The same app as the macOS launchd jobs, on any host with Docker: a small VPS, a
mini PC, a Raspberry Pi, or a Mac. Images build for `linux/amd64` and
`linux/arm64`. Nothing here assumes a particular provider.

| Service | What it does | Reachable from |
|---|---|---|
| `sync` | Plaid sync every 30 minutes, ledger rules, nightly backups. Only service with the Plaid secrets. | nowhere (no network listener) |
| `mcp` | Claude's MCP server at `/mcp` (Cloudflare Access sign-in required) | `cloudflared` only |
| `cloudflared` | The tunnel: forwards `https://<your host>/mcp` and nothing else | outbound only |
| `tailscale` + `api` | Optional dashboard (`--profile dashboard`) | your tailnet only |

No container publishes a port on the host. `cloudflared` shares the `mcp`
container's network and `api` shares the `tailscale` container's network, so
both servers still listen on `127.0.0.1` only. Containers run as a non-root
user with a read-only filesystem and no Linux capabilities.

Everything that matters lives in **one folder** (`data/` next to the repo by
default): `finance.db`, `backups/`, `secrets.enc.json` and Tailscale's state.

## 1. Prerequisites

- Docker Engine 24+ with Compose v2.24+ (`docker compose version`).
- [sops](https://github.com/getsops/sops) and [age](https://github.com/FiloSottile/age)
  on the machine where you create the secrets file (the image has its own sops).
- Plaid keys (see the README), a Cloudflare Tunnel + Access application
  (`docs/cloudflare.md`) and, for the dashboard, a Tailscale account.

## 2. Settings and the data folder

From the repo root:

```bash
cp .env.example .env            # then fill in PLAID_ENV, TZ, the CF_ACCESS_* / MCP_* values
mkdir -m 700 data
age-keygen -o ~/.config/sops/age/keys.txt   # once per host; prints your public key (age1...)
```

Add to `.env`:

```bash
FINANCE_UID=1000                 # output of: id -u   (owner of data/)
FINANCE_GID=1000                 # output of: id -g
SECRETS_AGE_RECIPIENTS=age1...   # your public key from age-keygen
```

Compose overrides the database, secrets and rules paths for the containers, so
`.env` can stay the same file you use on macOS.

## 3. Plaid secrets

**Moving from a Mac install** (keeps every bank, nothing is relinked): on the
Mac, `uv run python -m sync.cli secrets export --to secrets.enc.json --age age1...`,
then copy `secrets.enc.json` and `finance.db` into `data/` on the Docker host
(`scp`), and delete the copy on the Mac.

**Starting fresh**: store your Plaid keys straight into the encrypted file:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml run --rm sync \
  python -m sync.cli secrets set-plaid --env production
```

## 4. Start

```bash
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
docker compose --env-file .env -f deploy/docker-compose.yml ps
docker compose --env-file .env -f deploy/docker-compose.yml logs -f sync
```

`sync` migrates the database on start; `mcp` waits until it is healthy. The
tunnel reads `~/.cloudflared/config.yml` on the host (mounted read-only); start
from `deploy/cloudflared/config.docker.example.yml`, whose paths are the ones
inside the container. Your Claude connector keeps working as long as the tunnel
hostname is the same.

## 5. Link a bank from Docker

The Link page runs inside the `sync` image. Publish it to the host's
`127.0.0.1` only:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml run --rm \
  -p 127.0.0.1:8611:8611 sync python -m sync.cli link --no-open --container
```

Open `http://127.0.0.1:8611/` in a browser on that machine. On a headless
server, forward the port over SSH first (`ssh -L 8611:127.0.0.1:8611 you@host`)
and open the same address on your laptop. `relink ID` works the same way.
`--container` only works inside the image; the page still accepts only
requests addressed to `127.0.0.1`/`localhost`.

Every other `sync.cli` command runs the same way:
`docker compose --env-file .env -f deploy/docker-compose.yml run --rm sync python -m sync.cli items`.

## 6. Dashboard over Tailscale (optional)

1. In the Tailscale admin console, create an auth key (reusable off, tagged if
   you use tags) and turn on MagicDNS and HTTPS certificates.
2. Add `TS_AUTHKEY=tskey-...` and `TS_HOSTNAME=finance` to `.env`, and add the
   dashboard's name to `DASHBOARD_HOSTS`, e.g. `finance.<tailnet>.ts.net`.
3. Start with the profile:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml --profile dashboard up -d
```

Open `https://finance.<tailnet>.ts.net` on your phone. `deploy/tailscale/serve.json`
serves the dashboard on the tailnet only and turns Funnel off.

## 7. Moving to another host

1. Stop the old host: `docker compose ... down` (or stop the launchd jobs on a Mac).
2. Copy the `data/` folder (or `finance.db` + an exported secrets file) and your
   age key to the new host.
3. Clone the repo there, copy `.env`, then `docker compose ... up -d --build`.

Same tunnel hostname, same Claude connector, same Plaid Items. Never run two
hosts at once against copies of the same data: both would sync and diverge.

## Updating

```bash
git pull
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
```

The image ships no secrets, `.env` or databases (`.dockerignore` is an
allow-list of source folders).
